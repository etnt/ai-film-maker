"""Local HTTP review loop for storyboard audio mixing."""

from __future__ import annotations

import copy
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping

from foley_approval import (
    FoleyApprovalError,
    approve_candidate,
    candidate_duration,
)
from storyboard_audio import (
    ACOUSTIC_CONTROL_RANGES,
    MAX_MIX_GAIN_DB,
    MIN_MIX_GAIN_DB,
    StoryboardAudioError,
    validate_storyboard_audio,
)
from storyboard_media import build_shot_mix, mux_shot_video
from storyboard_sound import (
    SUPPORTED_CANDIDATE_PROVIDER,
    SoundRequestError,
    sound_requests_for_shot,
)
from visual_asset_manager import (
    CANDIDATE_FILE_PATTERN,
    VisualAssetManagerError,
    approve_visual_asset_candidate,
)

MAX_REQUEST_BYTES = 64 * 1024
MAX_ACTION_OUTPUT = 64 * 1024
STUDIO_ACTION_FLAGS = {
    "validate-audio": "--validate-audio",
    "generate-images": "--images-only",
    "generate-dialogue": "--voices-only",
    "render-clips": "--clips-only",
    "build-mixes": "--audio-only",
    "build-finals": "--mix-audio",
    "generate-sound-candidates": "--generate-sound-candidates",
    "generate-visual-asset-candidate": "--generate-asset-candidate",
}
VIDEO_RENDER_PROFILES = {
    "minimax/hailuo-3": {"resolution": "2K", "durations": range(5, 16)},
    "kwaivgi/kling-v3.0-std": {"resolution": "720p", "durations": range(3, 16)},
    "google/veo-3.1-fast": {"resolution": "720p", "durations": (4, 6, 8)},
}
PATCH_FIELDS = frozenset({
    "start_seconds",
    "end_seconds",
    "gain_db",
    *ACOUSTIC_CONTROL_RANGES,
})
VISUAL_ASSET_EDIT_FIELDS = frozenset({
    "type", "name", "description", "constraints", "motion_constraints",
    "bindings",
})


class ReviewRequestError(ValueError):
    pass


def apply_visual_asset_patch(storyboard: dict, asset_id: str,
                             patch: object, base: Path) -> dict:
    if not isinstance(asset_id, str) or not asset_id:
        raise ReviewRequestError("asset_id must be a non-empty string")
    if not isinstance(patch, dict) or not patch:
        raise ReviewRequestError("asset_patch must be a non-empty object")
    unknown = set(patch) - VISUAL_ASSET_EDIT_FIELDS
    if unknown:
        raise ReviewRequestError(
            "asset patch has unknown fields: " + ", ".join(sorted(unknown))
        )
    updated = copy.deepcopy(storyboard)
    assets = updated.get("project", {}).get("assets", {})
    asset = assets.get(asset_id) if isinstance(assets, dict) else None
    if not isinstance(asset, dict):
        raise ReviewRequestError(f"unknown visual asset: {asset_id}")
    for field in ("type", "name", "description"):
        if field in patch:
            value = patch[field]
            if not isinstance(value, str) or not value.strip():
                raise ReviewRequestError(f"{field} must be a non-empty string")
            asset[field] = value.strip()
    for field in ("constraints", "motion_constraints"):
        if field in patch:
            values = patch[field]
            if not isinstance(values, list) or any(
                    not isinstance(value, str) or not value.strip()
                    for value in values):
                raise ReviewRequestError(f"{field} must contain non-empty strings")
            asset[field] = [value.strip() for value in values]
    bindings = patch.get("bindings", [])
    if not isinstance(bindings, list):
        raise ReviewRequestError("bindings must be an array")
    shots = {
        shot.get("id"): shot for shot in updated.get("shots", [])
        if isinstance(shot, dict)
    }
    for binding_patch in bindings:
        if not isinstance(binding_patch, dict) or not {
                "shot_id", "visibility"} <= set(binding_patch) \
                or set(binding_patch) - {"shot_id", "visibility", "shot_notes"}:
            raise ReviewRequestError("binding patch fields are invalid")
        shot = shots.get(binding_patch["shot_id"])
        shot_bindings = shot.get("start_image", {}).get("assets", []) \
            if isinstance(shot, dict) else []
        binding = next((item for item in shot_bindings
                        if isinstance(item, dict) and item.get("asset") == asset_id), None)
        if binding is None:
            raise ReviewRequestError(
                f"no existing binding for asset '{asset_id}' in "
                f"{binding_patch.get('shot_id')}"
            )
        binding["visibility"] = binding_patch["visibility"]
        notes = binding_patch.get("shot_notes")
        if notes is None or notes == "":
            binding.pop("shot_notes", None)
        elif not isinstance(notes, str):
            raise ReviewRequestError("shot_notes must be a string")
        else:
            binding["shot_notes"] = notes.strip()
    try:
        from run_storyboard import VisualAssetError, validate_visual_assets
        validate_visual_assets(updated, base)
    except VisualAssetError as exc:
        raise ReviewRequestError(str(exc)) from exc
    return updated


def _number(value: object, field: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or not minimum <= float(value) <= maximum:
        raise ReviewRequestError(
            f"{field} must be a finite number between {minimum:g} and {maximum:g}"
        )
    return float(value)


def _update_layer(target: dict[str, Any], patch: object, duration: float,
                  location: str) -> None:
    if not isinstance(patch, dict):
        raise ReviewRequestError(f"{location} must be an object")
    unknown = sorted(set(patch) - PATCH_FIELDS - {"id"})
    if unknown:
        raise ReviewRequestError(f"{location} has unknown fields: {', '.join(unknown)}")
    if "start_seconds" in patch:
        target["start_seconds"] = _number(
            patch["start_seconds"], f"{location}.start_seconds", 0.0, duration
        )
    if "gain_db" in patch:
        gain = _number(
            patch["gain_db"], f"{location}.gain_db", MIN_MIX_GAIN_DB, MAX_MIX_GAIN_DB
        )
        if gain == 0.0:
            target.pop("gain_db", None)
        else:
            target["gain_db"] = gain
    if "end_seconds" in patch:
        end = patch["end_seconds"]
        if end is None:
            target.pop("end_seconds", None)
        else:
            target["end_seconds"] = _number(
                end, f"{location}.end_seconds", 0.0, duration
            )
    for field, (minimum, maximum) in ACOUSTIC_CONTROL_RANGES.items():
        if field not in patch:
            continue
        value = _number(patch[field], f"{location}.{field}", minimum, maximum)
        if value == 0.0:
            target.pop(field, None)
        else:
            target[field] = value


def _update_identified_layers(targets: object, patches: object, duration: float,
                              location: str) -> None:
    if not isinstance(targets, list) or not isinstance(patches, list):
        raise ReviewRequestError(f"{location} must be an array")
    by_id = {
        entry.get("id"): entry for entry in targets
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    }
    seen: set[str] = set()
    for index, patch in enumerate(patches):
        item_location = f"{location}[{index}]"
        if not isinstance(patch, dict) or not isinstance(patch.get("id"), str):
            raise ReviewRequestError(f"{item_location}.id must identify an existing layer")
        layer_id = patch["id"]
        if layer_id in seen:
            raise ReviewRequestError(f"{item_location}.id is duplicated")
        seen.add(layer_id)
        target = by_id.get(layer_id)
        if target is None:
            raise ReviewRequestError(f"{item_location}.id is unknown: {layer_id}")
        _update_layer(target, patch, duration, item_location)


def apply_review_patch(storyboard: Mapping[str, Any], shot_id: str,
                       payload: object) -> dict[str, Any]:
    """Return a copied storyboard with a constrained audio-review patch applied."""
    if not isinstance(payload, dict):
        raise ReviewRequestError("request body must be an object")
    unknown = sorted(set(payload) - {"dialogue", "ambience", "sfx"})
    if unknown:
        raise ReviewRequestError(f"request has unknown fields: {', '.join(unknown)}")

    updated = copy.deepcopy(storyboard)
    shot = next(
        (item for item in updated.get("shots", []) if item.get("id") == shot_id),
        None,
    )
    if shot is None:
        raise ReviewRequestError(f"unknown shot id: {shot_id}")
    duration_value = shot.get("video", {}).get("duration")
    duration = _number(duration_value, f"shots.{shot_id}.video.duration", 0.001, 86_400.0)

    if "dialogue" in payload:
        _update_identified_layers(
            shot.get("dialogue", []), payload["dialogue"], duration, "dialogue"
        )
    if "sfx" in payload:
        _update_identified_layers(
            shot.get("audio", {}).get("sfx", []), payload["sfx"], duration, "sfx"
        )
    if "ambience" in payload:
        ambience = payload["ambience"]
        if not isinstance(ambience, dict):
            raise ReviewRequestError("ambience must be an object")
        unknown_ambience = sorted(set(ambience) - PATCH_FIELDS)
        if unknown_ambience:
            raise ReviewRequestError(
                f"ambience has unknown fields: {', '.join(unknown_ambience)}"
            )
        audio = shot.setdefault("audio", {})
        mapping = {
            "start_seconds": "ambience_start_seconds",
            "end_seconds": "ambience_end_seconds",
            "gain_db": "ambience_gain_db",
            **{
                field: f"ambience_{field}"
                for field in ACOUSTIC_CONTROL_RANGES
            },
        }
        for source, destination in mapping.items():
            if source not in ambience:
                continue
            value = ambience[source]
            if source == "end_seconds" and value is None:
                audio.pop(destination, None)
                continue
            if source == "gain_db":
                minimum, maximum = MIN_MIX_GAIN_DB, MAX_MIX_GAIN_DB
            elif source in ACOUSTIC_CONTROL_RANGES:
                minimum, maximum = ACOUSTIC_CONTROL_RANGES[source]
            else:
                minimum, maximum = 0.0, duration
            parsed = _number(value, f"ambience.{source}", minimum, maximum)
            if (source == "gain_db" or source in ACOUSTIC_CONTROL_RANGES) \
                    and parsed == 0.0:
                audio.pop(destination, None)
            else:
                audio[destination] = parsed
    return updated


def atomic_write_storyboard(path: Path, storyboard: Mapping[str, Any]) -> None:
    temporary = path.with_name(path.name + ".part")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(storyboard, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def extract_previous_final_frame(storyboard: Mapping[str, Any], shot_id: str,
                                 base: Path) -> tuple[Path, Path]:
    shots = storyboard.get("shots", [])
    shot_index = next(
        (index for index, shot in enumerate(shots) if shot.get("id") == shot_id),
        None,
    )
    if shot_index is None:
        raise ReviewRequestError(f"unknown shot id: {shot_id}")
    if shot_index == 0:
        raise ReviewRequestError("the first shot has no previous shot")
    shot = shots[shot_index]
    previous = shots[shot_index - 1]
    source_values = (
        previous.get("video", {}).get("output_file"),
        previous.get("audio", {}).get("output_file"),
    )
    sources = [
        (base / value).resolve()
        for value in source_values
        if isinstance(value, str) and value
    ]
    source = next(
        (path for path in sources
         if path.is_relative_to(base.resolve()) and path.is_file()),
        None,
    )
    target_value = shot.get("start_image", {}).get("output_file")
    if not isinstance(target_value, str) or not target_value:
        raise ReviewRequestError(f"{shot_id} has no declared start image")
    target = (base / target_value).resolve()
    if not target.is_relative_to(base.resolve()):
        raise ReviewRequestError(f"unsafe start image path for {shot_id}")
    if source is None:
        raise ReviewRequestError(
            f"the previous shot {previous.get('id')} has no rendered clip"
        )
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise ReviewRequestError("ffmpeg is required to extract a continuity frame")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(
        f".{target.stem}.{secrets.token_hex(6)}{target.suffix}"
    )
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-sseof", "-1", "-i", str(source),
        "-map", "0:v:0", "-vf", "reverse", "-frames:v", "1",
        str(temporary),
    ]
    try:
        result = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, check=False,
        )
        if result.returncode != 0 or not temporary.is_file():
            detail = result.stdout.strip() or "FFmpeg produced no image"
            raise ReviewRequestError(f"could not extract final frame: {detail}")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return source, target


def visual_asset_reference(storyboard: dict, asset_id: str, reference_id: str,
                           base: Path, project_dir: Path) -> Path:
    project = storyboard.get("project", {})
    assets = project.get("assets", {})
    references = project.get("reference_images", {})
    asset = assets.get(asset_id) if isinstance(assets, dict) else None
    if not isinstance(asset, dict):
        raise ReviewRequestError(f"unknown visual asset: {asset_id}")
    bound = {
        item.get("ref") for item in asset.get("references", [])
        if isinstance(item, dict) and isinstance(item.get("ref"), str)
    }
    if reference_id not in bound:
        raise ReviewRequestError(
            f"reference '{reference_id}' is not bound to asset '{asset_id}'"
        )
    reference = references.get(reference_id) if isinstance(references, dict) else None
    output_file = reference.get("output_file") if isinstance(reference, dict) else None
    if not isinstance(output_file, str) or not output_file.strip():
        raise ReviewRequestError(f"reference '{reference_id}' has no output file")
    canonical = (base / output_file).resolve()
    try:
        canonical.relative_to(project_dir.resolve())
    except ValueError as exc:
        raise ReviewRequestError("visual asset output is outside the project") from exc
    return canonical


def promote_sound_request(storyboard: dict[str, Any], shot_id: str,
                          sound_id: str) -> bool:
    shot = next(
        (item for item in storyboard.get("shots", []) if item.get("id") == shot_id),
        None,
    )
    if shot is None:
        raise ReviewRequestError(f"unknown shot id: {shot_id}")
    request = next(
        (item for item in shot.get("sound_requests", [])
         if item.get("id") == sound_id),
        None,
    )
    if request is None or not isinstance(request.get("target_file"), str):
        raise ReviewRequestError(f"unknown sound request id for {shot_id}: {sound_id}")
    layers = shot.setdefault("audio", {}).setdefault("sfx", [])
    if any(item.get("id") == sound_id for item in layers):
        return False
    layers.append({
        "id": sound_id,
        "file": request["target_file"],
        "start_seconds": 0.0,
    })
    return True


class StoryboardReviewServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], *, storyboard_path: Path,
                 base: Path, deck_dir: Path, selected: set[str] | None,
                 render_deck: Callable[..., None], token: str,
                 api_key: str | None = None):
        self.storyboard_path = storyboard_path
        self.base = base
        self.deck_dir = deck_dir
        self.selected = selected
        self.render_deck = render_deck
        self.review_token = token
        self.api_key = api_key
        self.render_lock = threading.Lock()
        self.action_lock = threading.Lock()
        self.action_job: dict[str, Any] | None = None
        handler = lambda *args, **kwargs: ReviewRequestHandler(  # noqa: E731
            *args, directory=str(base), **kwargs
        )
        super().__init__(address, handler)

    def action_status(self) -> dict[str, Any]:
        with self.action_lock:
            return dict(self.action_job or {"status": "idle"})

    def start_action(self, action: str, *, shot_id: str | None = None,
                     sound_id: str | None = None,
                     asset_id: str | None = None,
                     reference_id: str | None = None,
                     asset_patch: object = None,
                     candidate_file: str | None = None,
                     trim_start: object = None, trim_end: object = None,
                     reviewer: str | None = None,
                     video_model: str | None = None) -> dict[str, Any]:
        flag = STUDIO_ACTION_FLAGS.get(action)
        if flag is None and action not in {
            "approve-sound-candidate", "approve-visual-asset-candidate",
            "update-visual-asset",
            "use-previous-final-frame"}:
            raise ReviewRequestError(f"unknown studio action: {action}")
        if video_model is not None:
            if action != "render-clips":
                raise ReviewRequestError(
                    "video_model is only valid for render-clips"
                )
            if video_model not in VIDEO_RENDER_PROFILES:
                raise ReviewRequestError(f"unsupported video model: {video_model}")
        storyboard = None
        selected_shot = None
        approval: tuple[Path, Path, float, float, str] | None = None
        visual_approval: tuple[str, str, str, Path, str] | None = None
        visual_update: dict | None = None
        if shot_id is not None:
            if not isinstance(shot_id, str) or not shot_id:
                raise ReviewRequestError("shot_id must be a non-empty string")
            try:
                storyboard = json.loads(self.storyboard_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ReviewRequestError(f"could not read storyboard: {exc}") from exc
            valid_shots = {
                shot.get("id") for shot in storyboard.get("shots", [])
                if isinstance(shot, dict)
            }
            if shot_id not in valid_shots or (
                self.selected is not None and shot_id not in self.selected
            ):
                raise ReviewRequestError(f"unknown shot id: {shot_id}")
            selected_shot = next(
                shot for shot in storyboard["shots"] if shot.get("id") == shot_id
            )
        if video_model is not None:
            duration = selected_shot.get("video", {}).get("duration") \
                if selected_shot is not None else None
            supported = VIDEO_RENDER_PROFILES[video_model]["durations"]
            if duration not in supported:
                values = ", ".join(str(value) for value in supported)
                raise ReviewRequestError(
                    f"{video_model} does not support {duration}s; "
                    f"supported durations: {values}s"
                )
        if action == "use-previous-final-frame" and shot_id is None:
            raise ReviewRequestError(
                "use-previous-final-frame requires shot_id"
            )
        if action == "update-visual-asset":
            if not isinstance(asset_id, str) or not asset_id:
                raise ReviewRequestError("update-visual-asset requires asset_id")
            try:
                storyboard = json.loads(
                    self.storyboard_path.read_text(encoding="utf-8")
                )
            except (OSError, json.JSONDecodeError) as exc:
                raise ReviewRequestError(f"could not read storyboard: {exc}") from exc
            visual_update = apply_visual_asset_patch(
                storyboard, asset_id, asset_patch, self.base
            )
        elif action in {
                "generate-visual-asset-candidate",
                "approve-visual-asset-candidate"}:
            if not isinstance(asset_id, str) or not asset_id \
                    or not isinstance(reference_id, str) or not reference_id:
                raise ReviewRequestError(
                    f"{action} requires asset_id and reference_id"
                )
            if storyboard is None:
                try:
                    storyboard = json.loads(
                        self.storyboard_path.read_text(encoding="utf-8")
                    )
                except (OSError, json.JSONDecodeError) as exc:
                    raise ReviewRequestError(
                        f"could not read storyboard: {exc}"
                    ) from exc
            canonical = visual_asset_reference(
                storyboard, asset_id, reference_id,
                self.base, self.storyboard_path.parent,
            )
            if action == "generate-visual-asset-candidate":
                if not self.api_key:
                    raise ReviewRequestError(
                        "visual asset generation requires an OpenRouter API key"
                    )
                if candidate_file is not None or reviewer is not None:
                    raise ReviewRequestError(
                        "candidate approval fields require approval action"
                    )
            else:
                if not isinstance(candidate_file, str) \
                        or not CANDIDATE_FILE_PATTERN.fullmatch(candidate_file):
                    raise ReviewRequestError("candidate filename is invalid")
                if not isinstance(reviewer, str) or not reviewer.strip() \
                        or "\n" in reviewer or len(reviewer.strip()) > 100:
                    raise ReviewRequestError(
                        "reviewer must be one non-empty line of at most 100 characters"
                    )
                visual_approval = (
                    asset_id, reference_id, candidate_file,
                    canonical, reviewer.strip(),
                )
        elif action in {"generate-sound-candidates", "approve-sound-candidate"}:
            if shot_id is None or not isinstance(sound_id, str) or not sound_id:
                raise ReviewRequestError(
                    f"{action} requires shot_id and sound_id"
                )
            try:
                requests = sound_requests_for_shot(
                    storyboard,
                    shot_id,
                    base=self.base,
                    project_dir=self.storyboard_path.parent,
                )
            except SoundRequestError as exc:
                raise ReviewRequestError(str(exc)) from exc
            request = next(
                (item for item in requests if item.request_id == sound_id), None
            )
            if request is None:
                raise ReviewRequestError(
                    f"unknown sound request id for {shot_id}: {sound_id}"
                )
            if request.provider != SUPPORTED_CANDIDATE_PROVIDER:
                raise ReviewRequestError(
                    f"{sound_id} has no automatic candidate generator configured"
                )
            if action == "generate-sound-candidates" and any(
                    value is not None for value in (
                        candidate_file, trim_start, trim_end, reviewer
                    )):
                raise ReviewRequestError(
                    "candidate approval fields require approve-sound-candidate"
                )
            if action == "approve-sound-candidate":
                if not isinstance(candidate_file, str) \
                        or Path(candidate_file).name != candidate_file \
                        or not re.fullmatch(r"candidate-[0-9]{2}\.wav", candidate_file):
                    raise ReviewRequestError("candidate filename is invalid")
                if request.output_dir is None:
                    raise ReviewRequestError(f"{sound_id} has no candidate directory")
                candidate = (request.output_dir / candidate_file).resolve()
                try:
                    duration = candidate_duration(candidate)
                except FoleyApprovalError as exc:
                    raise ReviewRequestError(str(exc)) from exc
                start = _number(trim_start, "trim_start", 0.0, duration)
                end = _number(trim_end, "trim_end", 0.0, duration)
                if end <= start:
                    raise ReviewRequestError("trim_end must be greater than trim_start")
                if not isinstance(reviewer, str) or not reviewer.strip() \
                        or "\n" in reviewer or len(reviewer.strip()) > 100:
                    raise ReviewRequestError(
                        "reviewer must be one non-empty line of at most 100 characters"
                    )
                approval = (candidate, request.target_file, start, end, reviewer.strip())
        elif any(value is not None for value in (
            sound_id, asset_id, reference_id, candidate_file,
            trim_start, trim_end, reviewer, asset_patch)):
            raise ReviewRequestError(
                "sound candidate fields require a sound candidate action"
            )
        with self.action_lock:
            if self.action_job and self.action_job.get("status") == "running":
                raise ReviewRequestError("another studio action is already running")
            self.action_job = {
                "id": secrets.token_urlsafe(8),
                "action": action,
                "shot_id": shot_id,
                "sound_id": sound_id,
                "asset_id": asset_id,
                "reference_id": reference_id,
                "candidate_file": candidate_file,
                "video_model": video_model,
                "status": "running",
                "output": "",
            }
            job = dict(self.action_job)
        threading.Thread(
            target=self._run_action,
            args=(
                job["id"], action, flag, shot_id, sound_id, approval,
                video_model, asset_id, reference_id, visual_approval,
                visual_update,
            ),
            daemon=True,
        ).start()
        return job

    def _run_action(self, job_id: str, action: str, flag: str | None,
                    shot_id: str | None, sound_id: str | None,
                    approval: tuple[Path, Path, float, float, str] | None,
                    video_model: str | None, asset_id: str | None,
                    reference_id: str | None,
                    visual_approval: tuple[str, str, str, Path, str] | None,
                    visual_update: dict | None) -> None:
        if action == "use-previous-final-frame":
            assert shot_id is not None
            try:
                with self.render_lock:
                    storyboard = json.loads(
                        self.storyboard_path.read_text(encoding="utf-8")
                    )
                    source, target = extract_previous_final_frame(
                        storyboard, shot_id, self.base
                    )
                    self.render_deck(
                        storyboard, self.base, self.deck_dir, self.selected,
                        review_token=self.review_token,
                    )
                output = f"Start image replaced from {source}: {target}"
                status = "succeeded"
            except Exception as exc:
                output = str(exc)
                status = "failed"
            with self.action_lock:
                if self.action_job and self.action_job.get("id") == job_id:
                    self.action_job.update({
                        "action": action, "status": status, "output": output,
                    })
            return
        if action == "approve-sound-candidate":
            assert approval is not None
            candidate, output_path, trim_start, trim_end, reviewer = approval
            try:
                sidecar = approve_candidate(
                    candidate=candidate,
                    output=output_path,
                    trim_start=trim_start,
                    trim_end=trim_end,
                    reviewer=reviewer,
                )
                output = f"Approved sound published: {output_path}\nProvenance: {sidecar}"
                status = "succeeded"
                with self.render_lock:
                    storyboard = json.loads(
                        self.storyboard_path.read_text(encoding="utf-8")
                    )
                    if promote_sound_request(storyboard, shot_id, sound_id):
                        atomic_write_storyboard(self.storyboard_path, storyboard)
                    self.render_deck(
                        storyboard, self.base, self.deck_dir, self.selected,
                        review_token=self.review_token,
                    )
            except Exception as exc:
                output = str(exc)
                status = "failed"
            with self.action_lock:
                if self.action_job and self.action_job.get("id") == job_id:
                    self.action_job.update({
                        "action": action, "status": status, "output": output,
                    })
            return
        if action == "approve-visual-asset-candidate":
            assert visual_approval is not None
            target_asset, target_reference, candidate_file, canonical, reviewer = \
                visual_approval
            try:
                sidecar = approve_visual_asset_candidate(
                    project_dir=self.storyboard_path.parent,
                    asset_id=target_asset,
                    reference_id=target_reference,
                    candidate_file=candidate_file,
                    canonical=canonical,
                    reviewer=reviewer,
                )
                output = f"Approved visual asset published: {canonical}\nProvenance: {sidecar}"
                status = "succeeded"
                with self.render_lock:
                    storyboard = json.loads(
                        self.storyboard_path.read_text(encoding="utf-8")
                    )
                    self.render_deck(
                        storyboard, self.base, self.deck_dir, self.selected,
                        review_token=self.review_token,
                    )
            except (VisualAssetManagerError, OSError, ValueError) as exc:
                output = str(exc)
                status = "failed"
            with self.action_lock:
                if self.action_job and self.action_job.get("id") == job_id:
                    self.action_job.update({
                        "action": action, "status": status, "output": output,
                    })
            return
        if action == "update-visual-asset":
            assert visual_update is not None
            try:
                with self.render_lock:
                    atomic_write_storyboard(self.storyboard_path, visual_update)
                    self.render_deck(
                        visual_update, self.base, self.deck_dir, self.selected,
                        review_token=self.review_token,
                    )
                output = f"Visual asset updated: {asset_id}"
                status = "succeeded"
            except (OSError, ValueError) as exc:
                output = str(exc)
                status = "failed"
            with self.action_lock:
                if self.action_job and self.action_job.get("id") == job_id:
                    self.action_job.update({
                        "action": action, "status": status, "output": output,
                    })
            return
        assert flag is not None
        command = [
            sys.executable,
            str(Path(__file__).resolve().with_name("run_storyboard.py")),
            "--storyboard", str(self.storyboard_path),
            "--base-dir", str(self.base),
            flag,
        ]
        if sound_id is not None:
            command.append(sound_id)
        if action == "generate-visual-asset-candidate":
            assert asset_id is not None and reference_id is not None
            command.extend((asset_id, "--asset-reference", reference_id))
        if video_model is not None:
            command.extend((
                "--video-model", video_model,
                "--video-resolution",
                str(VIDEO_RENDER_PROFILES[video_model]["resolution"]),
            ))
        if shot_id is not None:
            command.extend(("--shots", shot_id))
        elif self.selected:
            command.extend(("--shots", ",".join(sorted(self.selected))))
        try:
            environment = None
            if self.api_key:
                environment = dict(os.environ)
                environment["OPENROUTER_API_KEY"] = self.api_key
            result = subprocess.run(
                command,
                cwd=self.base,
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
            output = result.stdout[-MAX_ACTION_OUTPUT:]
            status = "succeeded" if result.returncode == 0 else "failed"
            if result.returncode == 0:
                with self.render_lock:
                    storyboard = json.loads(
                        self.storyboard_path.read_text(encoding="utf-8")
                    )
                    self.render_deck(
                        storyboard,
                        self.base,
                        self.deck_dir,
                        self.selected,
                        review_token=self.review_token,
                    )
        except Exception as exc:
            output = str(exc)
            status = "failed"
        with self.action_lock:
            if self.action_job and self.action_job.get("id") == job_id:
                self.action_job.update({
                    "action": action,
                    "status": status,
                    "output": output,
                })


class ReviewRequestHandler(SimpleHTTPRequestHandler):
    server: StoryboardReviewServer

    def end_headers(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path.endswith(".html") or path.endswith("/"):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def copyfile(self, source: Any, outputfile: Any) -> None:
        try:
            super().copyfile(source, outputfile)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status: HTTPStatus, payload: Mapping[str, Any]) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def _authorized(self) -> bool:
        if self.headers.get("X-Review-Token") == self.server.review_token:
            return True
        self._json(HTTPStatus.FORBIDDEN, {"error": "invalid review token"})
        return False

    def do_GET(self) -> None:
        if urllib.parse.urlparse(self.path).path == "/api/actions/current":
            if self._authorized():
                self._json(HTTPStatus.OK, self.server.action_status())
            return
        super().do_GET()

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/actions":
            if not self._authorized():
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if length <= 0 or length > MAX_REQUEST_BYTES:
                self._json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    {"error": "invalid request size"},
                )
                return
            try:
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict) \
                        or not {"action"} <= set(payload) <= {
                            "action", "shot_id", "sound_id", "candidate_file",
                            "trim_start", "trim_end", "reviewer", "video_model",
                            "asset_id", "reference_id"
                            , "asset_patch"
                        } \
                        or not isinstance(payload["action"], str) \
                        or ("shot_id" in payload
                            and not isinstance(payload["shot_id"], str)) \
                        or ("sound_id" in payload
                            and not isinstance(payload["sound_id"], str)) \
                        or ("asset_id" in payload
                            and not isinstance(payload["asset_id"], str)) \
                        or ("reference_id" in payload
                            and not isinstance(payload["reference_id"], str)) \
                        or ("asset_patch" in payload
                            and not isinstance(payload["asset_patch"], dict)) \
                        or ("candidate_file" in payload
                            and not isinstance(payload["candidate_file"], str)) \
                        or ("reviewer" in payload
                            and not isinstance(payload["reviewer"], str)) \
                        or ("video_model" in payload
                            and not isinstance(payload["video_model"], str)):
                    raise ReviewRequestError(
                        "request must contain a string action and optional "
                        "shot_id and sound_id"
                    )
                job = self.server.start_action(
                    payload["action"],
                    shot_id=payload.get("shot_id"),
                    sound_id=payload.get("sound_id"),
                    asset_id=payload.get("asset_id"),
                    reference_id=payload.get("reference_id"),
                    asset_patch=payload.get("asset_patch"),
                    candidate_file=payload.get("candidate_file"),
                    trim_start=payload.get("trim_start"),
                    trim_end=payload.get("trim_end"),
                    reviewer=payload.get("reviewer"),
                    video_model=payload.get("video_model"),
                )
                self._json(HTTPStatus.ACCEPTED, job)
            except (ReviewRequestError, json.JSONDecodeError) as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        prefix = "/api/shots/"
        if not parsed.path.startswith(prefix) or not parsed.path.endswith("/remix"):
            self._json(HTTPStatus.NOT_FOUND, {"error": "unknown endpoint"})
            return
        if not self._authorized():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_REQUEST_BYTES:
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "invalid request size"})
            return
        shot_id = urllib.parse.unquote(parsed.path[len(prefix):-len("/remix")]).strip("/")
        try:
            payload = json.loads(self.rfile.read(length))
            with self.server.render_lock:
                storyboard = json.loads(
                    self.server.storyboard_path.read_text(encoding="utf-8")
                )
                updated = apply_review_patch(storyboard, shot_id, payload)
                validate_storyboard_audio(
                    updated,
                    self.server.base,
                    selected={shot_id},
                    project_dir=self.server.storyboard_path.parent,
                )
                shot = next(item for item in updated["shots"] if item["id"] == shot_id)
                mix = build_shot_mix(shot, self.server.base, force=True)
                final = mux_shot_video(shot, self.server.base, mix.output_path, force=True)
                atomic_write_storyboard(self.server.storyboard_path, updated)
                self.server.render_deck(
                    updated,
                    self.server.base,
                    self.server.deck_dir,
                    self.server.selected,
                    review_token=self.server.review_token,
                )
            relative_final = final.output_path.relative_to(self.server.base).as_posix()
            self._json(HTTPStatus.OK, {
                "status": "rendered",
                "mix": mix.output_path.relative_to(self.server.base).as_posix(),
                "final_url": "/" + urllib.parse.quote(relative_final, safe="/"),
            })
        except (ReviewRequestError, StoryboardAudioError, OSError, ValueError,
                json.JSONDecodeError) as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})


def serve_review_deck(*, storyboard_path: Path, base: Path, deck_dir: Path,
                      selected: set[str] | None, render_deck: Callable[..., None],
                      port: int, open_browser: bool = True,
                      api_key: str | None = None) -> None:
    token = secrets.token_urlsafe(24)
    storyboard = json.loads(storyboard_path.read_text(encoding="utf-8"))
    render_deck(
        storyboard, base, deck_dir, selected, review_token=token
    )
    relative_page = (deck_dir / "index.html").relative_to(base).as_posix()
    server = StoryboardReviewServer(
        ("127.0.0.1", port),
        storyboard_path=storyboard_path,
        base=base,
        deck_dir=deck_dir,
        selected=selected,
        render_deck=render_deck,
        token=token,
        api_key=api_key,
    )
    url = f"http://127.0.0.1:{server.server_port}/{urllib.parse.quote(relative_page, safe='/')}"
    print(f"Review deck: {url}", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
