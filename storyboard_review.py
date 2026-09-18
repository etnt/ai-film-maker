"""Local HTTP review loop for storyboard audio mixing."""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping

from foley_approval import (
    FoleyApprovalError,
    approve_candidate,
    candidate_duration,
)
from reference_library import (
    REFERENCE_ASPECT_RATIOS,
    ReferenceLibraryError,
    add_reference,
    add_reference_image,
    remove_reference,
)
from image_library import (
    ImageLibraryError,
    decode_image_data as decode_reference_image,
)
from studio.shared import (
    atomic_write_bytes,
    atomic_write_storyboard,
    atomic_write_text,
)
from studio_actions.images import (
    IMAGE_ACTIONS, execute_image_action, validate_image_action,
)
from studio_actions.assets import (
    ASSET_ACTIONS, AssetLibraryError, execute_asset_action,
    validate_asset_action,
)
from studio_actions.settings import (
    SETTINGS_ACTIONS, execute_settings_action, validate_settings_action,
)

from reference_motion import (
    ReferenceMotionError,
    extract_reference_frame,
    list_reference_versions,
    new_generated_version_candidate,
    new_motion_output,
    reference_motion_command,
    reference_version_image_command,
    resolve_reference_source,
    save_generated_reference_version,
    sha256_file,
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

MAX_REFERENCE_IMAGE_BYTES = 16 * 1024 * 1024
MAX_REQUEST_BYTES = 23 * 1024 * 1024
MAX_ACTION_OUTPUT = 64 * 1024
MAX_LOGGED_OUTPUT = 8 * 1024
MAX_VIDEO_PROMPT_CHARS = 50_000
MAX_REFERENCE_PROMPT_CHARS = 20_000
DEFAULT_REFERENCE_IMAGE_MODEL = "openai/gpt-image-2"
from studio_actions.registry import (
    KNOWN_REFERENCE_ONLY_ACTIONS,
    STUDIO_ACTION_FLAGS,
)

VIDEO_RENDER_PROFILES = {
    "minimax/hailuo-3": {"resolution": "2K", "durations": range(5, 16)},
    "kwaivgi/kling-v3.0-std": {"resolution": "720p", "durations": range(3, 16)},
    "google/veo-3.1-fast": {"resolution": "720p", "durations": (4, 6, 8)},
}


def reference_image_allowlist(storyboard: Mapping[str, Any], base: Path,
                              project_dir: Path) -> dict[str, Path]:
    """Every registered image path that identity locking may use as input."""
    base = base.resolve()
    allowed: dict[str, Path] = {}
    project = storyboard.get("project", {}) if isinstance(storyboard, Mapping) else {}
    references = project.get("reference_images", {}) \
        if isinstance(project, Mapping) else {}
    if isinstance(references, dict):
        for reference_id, reference in references.items():
            if not isinstance(reference, dict):
                continue
            output_file = reference.get("output_file")
            if isinstance(output_file, str) and output_file:
                path = (base / output_file).resolve()
                if path.is_file():
                    allowed[path.relative_to(base).as_posix()] = path
            for version in list_reference_versions(project_dir, str(reference_id)):
                allowed[version.relative_to(base).as_posix()] = version
    assets = project.get("assets", {}) if isinstance(project, Mapping) else {}
    if isinstance(assets, dict):
        for asset in assets.values():
            if not isinstance(asset, dict) or not isinstance(asset.get("references"), list):
                continue
            for spec in asset["references"]:
                if not isinstance(spec, dict):
                    continue
                value = None
                if isinstance(spec.get("ref"), str) and isinstance(references, dict):
                    reference = references.get(spec["ref"])
                    if isinstance(reference, dict) \
                            and isinstance(reference.get("output_file"), str):
                        value = reference["output_file"]
                elif isinstance(spec.get("image"), str):
                    value = spec["image"]
                if value:
                    path = (base / value).resolve()
                    if path.is_file():
                        allowed[path.relative_to(base).as_posix()] = path
    return allowed


def validated_reference_images(value: object,
                               allowed: Mapping[str, Path]) -> list[Path]:
    if value is None:
        return []
    if not isinstance(value, list) \
            or not all(isinstance(item, str) for item in value):
        raise ReviewRequestError("reference_images must be a list of image paths")
    resolved: list[Path] = []
    seen: set[Path] = set()
    for item in value:
        path = allowed.get(item)
        if path is None:
            raise ReviewRequestError(f"reference image is not registered: {item}")
        if path not in seen:
            seen.add(path)
            resolved.append(path)
    return resolved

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


def _safe_log_value(value: object, field: str = "") -> object:
    if any(secret in field.lower() for secret in (
            "api_key", "authorization", "password", "secret", "token")):
        return "[REDACTED]"
    if isinstance(value, Mapping):
        return {
            str(key): _safe_log_value(item, str(key))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_safe_log_value(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return repr(value)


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


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def extract_previous_final_frame(storyboard: Mapping[str, Any], shot_id: str,
                                 base: Path,
                                 frame_timestamp: float | None = None
                                 ) -> tuple[Path, Path]:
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
    if frame_timestamp is not None:
        frame_timestamp = _number(
            frame_timestamp, "frame_timestamp", 0.0, 86_400.0
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(
        f".{target.stem}.{secrets.token_hex(6)}{target.suffix}"
    )
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if frame_timestamp is None:
        command.extend(("-sseof", "-1", "-i", str(source)))
    else:
        command.extend(("-ss", f"{frame_timestamp:.6f}", "-i", str(source)))
    command.extend(("-map", "0:v:0"))
    if frame_timestamp is None:
        command.extend(("-vf", "reverse"))
    command.extend(("-frames:v", "1", str(temporary)))
    try:
        result = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, check=False,
        )
        if result.returncode != 0 or not temporary.is_file():
            detail = result.stdout.strip() or "FFmpeg produced no image"
            raise ReviewRequestError(f"could not extract final frame: {detail}")
        os.replace(temporary, target)
        try:
            source_value = source.relative_to(base.resolve()).as_posix()
            target_value = target.relative_to(base.resolve()).as_posix()
        except ValueError as exc:
            raise ReviewRequestError("continuity asset path is outside the project") from exc
        atomic_write_storyboard(target.with_suffix(target.suffix + ".json"), {
            "schema_version": 1,
            "asset": target_value,
            "asset_sha256": _sha256(target),
            "source_video": source_value,
            "source_video_sha256": _sha256(source),
            "source_frame_timestamp_seconds": frame_timestamp,
            "selection": "selected_timestamp" if frame_timestamp is not None else "final_frame",
            "usage": "AI-video continuity frame; not camera-calibrated geometric ground truth.",
        })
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
                 api_key: str | None = None, quiet: bool = False):
        self.storyboard_path = storyboard_path
        self.base = base
        self.deck_dir = deck_dir
        self.selected = selected
        self.render_deck = render_deck
        self.review_token = token
        self.api_key = api_key
        self.quiet = quiet
        self.render_lock = threading.Lock()
        self.action_lock = threading.Lock()
        self.operation_log_lock = threading.Lock()
        self.operation_log_path = storyboard_path.parent / "studio-operations.jsonl"
        self.action_started_at: float | None = None
        self.action_job: dict[str, Any] | None = None
        handler = lambda *args, **kwargs: ReviewRequestHandler(  # noqa: E731
            *args, directory=str(base), **kwargs
        )
        super().__init__(address, handler)

    def log_operation(self, event: str, operation_id: str, operation: str,
                      status: str, **details: object) -> None:
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "operation_id": operation_id,
            "operation": operation,
            "status": status,
            **{
                key: _safe_log_value(value, key)
                for key, value in details.items() if value is not None
            },
        }
        self.operation_log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.operation_log_lock:
            with self.operation_log_path.open("a", encoding="utf-8") as stream:
                json.dump(record, stream, ensure_ascii=False, separators=(",", ":"))
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())

    def finish_action(self, job_id: str, action: str, status: str,
                      output: str) -> None:
        with self.action_lock:
            if not self.action_job or self.action_job.get("id") != job_id:
                return
            started_at = self.action_started_at
            duration = time.monotonic() - started_at \
                if started_at is not None else None
            self.log_operation(
                "finished", job_id, action, status,
                duration_seconds=round(duration, 3)
                if duration is not None else None,
                output=output[-MAX_LOGGED_OUTPUT:] if output else "",
            )
            self.action_job.update({
                "action": action, "status": status, "output": output,
            })
            self.action_started_at = None

    def run_action_command(self, job_id: str, action: str,
                           command: list[str], environment: dict[str, str]) \
            -> tuple[int, str]:
        process = subprocess.Popen(
            command, cwd=self.base, env=environment,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1,
        )
        output = ""
        assert process.stdout is not None
        with process.stdout:
            for line in process.stdout:
                output = (output + line)[-MAX_ACTION_OUTPUT:]
                with self.action_lock:
                    if self.action_job and self.action_job.get("id") == job_id:
                        self.action_job["output"] = output
                self.log_operation(
                    "progress", job_id, action, "running", output=line.rstrip(),
                )
        return process.wait(), output

    def action_status(self) -> dict[str, Any]:
        with self.action_lock:
            job = dict(self.action_job or {"status": "idle"})
            if job.get("status") == "running" \
                    and self.action_started_at is not None:
                job["elapsed_seconds"] = round(
                    time.monotonic() - self.action_started_at
                )
            return job

    def start_action(self, action: str, *, shot_id: str | None = None,
                     sound_id: str | None = None,
                     asset_id: str | None = None,
                     reference_id: str | None = None,
                     asset_patch: object = None,
                     candidate_file: str | None = None,
                     trim_start: object = None, trim_end: object = None,
                     reviewer: str | None = None,
                     video_model: str | None = None,
                     video_input_mode: str | None = None,
                     frame_timestamp: object = None,
                     source_image: str | None = None,
                     motion_prompt: str | None = None,
                     motion_file: str | None = None,
                     reference_prompt: str | None = None,
                     reference_image_data: str | None = None,
                     aspect_ratio: str | None = None,
                     start_image: str | None = None,
                     end_image: str | None = None,
                     video_prompt: str | None = None,
                     image_prompt: str | None = None,
                     reference_images: object = None,
                     image_id: str | None = None,
                     caption: str | None = None,
                     image_data: str | None = None,
                     model: str | None = None,
                     settings: object = None,
                     kind: str | None = None,
                     description: str | None = None,
                     file: str | None = None,
                     voice_audio_data: str | None = None,
                     voice_text: str | None = None) -> dict[str, Any]:
        flag = STUDIO_ACTION_FLAGS.get(action)
        if flag is None and action not in {
            "approve-sound-candidate", "approve-visual-asset-candidate",
            "update-visual-asset", "update-video-prompt",
            "update-video-start-image", "update-video-end-image",
            "use-previous-final-frame", "generate-reference-motion",
            "generate-reference-version",
            "save-reference-frame", "create-reference-image",
            "add-reference-image", "remove-reference-image",
            *IMAGE_ACTIONS, *SETTINGS_ACTIONS, *ASSET_ACTIONS}:
            raise ReviewRequestError(f"unknown studio action: {action}")
        if video_model is not None:
            if action not in {"render-clips", "dry-run-clips"}:
                raise ReviewRequestError(
                    "video_model is only valid for render-clips or dry-run-clips"
                )
            if video_model not in VIDEO_RENDER_PROFILES:
                raise ReviewRequestError(f"unsupported video model: {video_model}")
        if video_input_mode is not None:
            if action not in {"render-clips", "dry-run-clips"}:
                raise ReviewRequestError(
                    "video_input_mode is only valid for render-clips or dry-run-clips"
                )
            if video_input_mode not in {
                "first_frame", "references", "reverse_frame_pair"
            }:
                raise ReviewRequestError(
                    f"unsupported video input mode: {video_input_mode}"
                )
        storyboard = None
        selected_shot = None
        approval: tuple[Path, Path, float, float, str] | None = None
        visual_approval: tuple[str, str, str, Path, str] | None = None
        visual_update: dict | None = None
        reference_motion: dict[str, Any] | None = None
        action_plan: dict[str, Any] | None = None
        reference_update: dict[str, Any] | None = None
        video_prompt_update: tuple[Path, str] | None = None
        video_start_image_update: str | None = None
        video_end_image_update: str | None = None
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
        if video_input_mode == "reverse_frame_pair":
            end_image = selected_shot.get("video", {}).get("end_image") \
                if selected_shot is not None else None
            if not isinstance(end_image, str) or not end_image:
                raise ReviewRequestError(
                    "reverse_frame_pair requires a configured video.end_image"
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
        if action in {
            "use-previous-final-frame", "update-video-prompt",
            "update-video-start-image", "update-video-end-image",
        } \
                and shot_id is None:
            raise ReviewRequestError(
                f"{action} requires shot_id"
            )
        if frame_timestamp is not None:
            if action not in {"use-previous-final-frame", "save-reference-frame"}:
                raise ReviewRequestError(
                    "frame_timestamp is invalid for this action"
                )
            frame_timestamp = _number(
                frame_timestamp, "frame_timestamp", 0.0, 86_400.0
            )
        if action == "update-video-prompt":
            if not isinstance(video_prompt, str) or not video_prompt.strip():
                raise ReviewRequestError("video_prompt must be non-empty")
            if len(video_prompt) > MAX_VIDEO_PROMPT_CHARS:
                raise ReviewRequestError(
                    f"video_prompt must be at most {MAX_VIDEO_PROMPT_CHARS} characters"
                )
            prompt_value = selected_shot.get("video", {}).get("prompt_file") \
                if selected_shot is not None else None
            if not isinstance(prompt_value, str) or not prompt_value:
                raise ReviewRequestError(f"{shot_id} has no configured video prompt")
            prompt_path = (self.base / prompt_value).resolve()
            if not prompt_path.is_relative_to(self.base.resolve()):
                raise ReviewRequestError(f"unsafe video prompt path for {shot_id}")
            video_prompt_update = (prompt_path, video_prompt.strip() + "\n")
        elif action == "update-video-start-image":
            if not isinstance(start_image, str) or not start_image:
                raise ReviewRequestError("start_image must be a non-empty string")
            image_path = (self.base / start_image).resolve()
            if not image_path.is_relative_to(self.base.resolve()):
                raise ReviewRequestError("unsafe video start image path")
            if image_path.suffix.lower() not in {
                ".avif", ".gif", ".jpeg", ".jpg", ".png", ".webp"
            } or not image_path.is_file():
                raise ReviewRequestError("video start image must be an existing image")
            video_start_image_update = image_path.relative_to(
                self.base.resolve()
            ).as_posix()
        elif action == "update-video-end-image":
            if not isinstance(end_image, str):
                raise ReviewRequestError("end_image must be a string")
            if end_image:
                image_path = (self.base / end_image).resolve()
                if not image_path.is_relative_to(self.base.resolve()):
                    raise ReviewRequestError("unsafe video end image path")
                if image_path.suffix.lower() not in {
                    ".avif", ".gif", ".jpeg", ".jpg", ".png", ".webp"
                } or not image_path.is_file():
                    raise ReviewRequestError("video end image must be an existing image")
                video_end_image_update = image_path.relative_to(
                    self.base.resolve()
                ).as_posix()
            else:
                video_end_image_update = ""
        elif action in {"create-reference-image", "add-reference-image",
                "remove-reference-image"}:
            if not isinstance(reference_id, str) or not reference_id:
                raise ReviewRequestError(f"{action} requires reference_id")
            try:
                storyboard = json.loads(
                    self.storyboard_path.read_text(encoding="utf-8")
                )
                if action == "create-reference-image":
                    if not self.api_key:
                        raise ReviewRequestError(
                            "reference image generation requires an OpenRouter API key"
                        )
                    updated, prompt_path = add_reference(
                        storyboard, reference_id=reference_id,
                        prompt=reference_prompt, aspect_ratio=aspect_ratio,
                        base=self.base, project_dir=self.storyboard_path.parent,
                    )
                    reference_update = {
                        "storyboard": updated,
                        "prompt_path": prompt_path,
                        "prompt": reference_prompt.strip(),
                    }
                elif action == "add-reference-image":
                    image_bytes, image_suffix = decode_reference_image(
                        reference_image_data
                    )
                    updated, output_path = add_reference_image(
                        storyboard, reference_id=reference_id,
                        aspect_ratio=aspect_ratio, image_suffix=image_suffix,
                        base=self.base, project_dir=self.storyboard_path.parent,
                    )
                    reference_update = {
                        "storyboard": updated,
                        "output_path": output_path,
                        "image_bytes": image_bytes,
                    }
                else:
                    if reference_prompt is not None or reference_image_data is not None \
                            or aspect_ratio is not None:
                        raise ReviewRequestError(
                            "reference creation fields require create-reference-image"
                        )
                    reference_update = {
                        "storyboard": remove_reference(storyboard, reference_id),
                    }
            except (OSError, json.JSONDecodeError, ReferenceLibraryError) as exc:
                raise ReviewRequestError(str(exc)) from exc
        elif action in {"generate-reference-motion", "generate-reference-version",
                        "save-reference-frame"}:
            if not isinstance(reference_id, str) or not reference_id:
                raise ReviewRequestError(f"{action} requires reference_id")
            try:
                storyboard = storyboard or json.loads(
                    self.storyboard_path.read_text(encoding="utf-8")
                )
                if action == "generate-reference-motion":
                    if not self.api_key:
                        raise ReviewRequestError(
                            "reference motion generation requires an OpenRouter API key"
                        )
                    source = resolve_reference_source(
                        storyboard, reference_id, source_image,
                        self.base, self.storyboard_path.parent,
                    )
                    output = new_motion_output(
                        self.storyboard_path.parent, reference_id
                    )
                    command = reference_motion_command(
                        python=sys.executable,
                        generator=Path(__file__).resolve().with_name("generate_video.py"),
                        source=source, prompt=motion_prompt or "", output=output,
                    )
                    reference_motion = {
                        "command": command, "output": output,
                    }
                elif action == "generate-reference-version":
                    if not self.api_key:
                        raise ReviewRequestError(
                            "reference image generation requires an OpenRouter API key"
                        )
                    if not isinstance(image_prompt, str) or not image_prompt.strip() \
                            or len(image_prompt) > MAX_REFERENCE_PROMPT_CHARS:
                        raise ReviewRequestError(
                            "image_prompt must contain 1 to "
                            f"{MAX_REFERENCE_PROMPT_CHARS} characters"
                        )
                    if aspect_ratio is not None and aspect_ratio \
                            not in REFERENCE_ASPECT_RATIOS:
                        raise ReviewRequestError(
                            "aspect_ratio is not a supported reference aspect ratio"
                        )
                    source = resolve_reference_source(
                        storyboard, reference_id, source_image,
                        self.base, self.storyboard_path.parent,
                    )
                    extra_images = validated_reference_images(
                        reference_images,
                        reference_image_allowlist(
                            storyboard, self.base, self.storyboard_path.parent
                        ),
                    )
                    if source in extra_images:
                        raise ReviewRequestError(
                            "source_image must differ from the identity references"
                        )
                    references_config = storyboard.get("project", {}).get(
                        "reference_images", {}
                    )
                    reference_config = references_config.get(reference_id, {}) \
                        if isinstance(references_config, dict) else {}
                    model = reference_config.get("model", DEFAULT_REFERENCE_IMAGE_MODEL)
                    if not isinstance(model, str) or not model:
                        model = DEFAULT_REFERENCE_IMAGE_MODEL
                    resolved_aspect = aspect_ratio if aspect_ratio is not None else \
                        reference_config.get("aspect_ratio", "16:9")
                    if resolved_aspect not in REFERENCE_ASPECT_RATIOS:
                        resolved_aspect = "16:9"
                    candidate = new_generated_version_candidate(
                        self.storyboard_path.parent, reference_id
                    )
                    command = reference_version_image_command(
                        python=sys.executable,
                        generator=Path(__file__).resolve().with_name("generate_image.py"),
                        source=source, references=extra_images,
                        prompt=image_prompt, output=candidate,
                        model=model, aspect_ratio=resolved_aspect,
                    )
                    reference_motion = {
                        "command": command, "output": candidate,
                        "source": source, "source_sha256": sha256_file(source),
                        "references": extra_images,
                        "prompt": image_prompt.strip(), "model": model,
                        "aspect_ratio": resolved_aspect,
                    }
                else:
                    if frame_timestamp is None or not isinstance(motion_file, str):
                        raise ReviewRequestError(
                            "save-reference-frame requires motion_file and frame_timestamp"
                        )
                    reference_motion = {
                        "motion_file": motion_file,
                        "frame_timestamp": frame_timestamp,
                    }
            except (OSError, json.JSONDecodeError, ReferenceMotionError) as exc:
                raise ReviewRequestError(str(exc)) from exc
        elif action == "update-visual-asset":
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
        elif action in IMAGE_ACTIONS:
            try:
                action_plan = validate_image_action(
                    self, action, image_id=image_id,
                    image_prompt=image_prompt, source_image=source_image,
                    reference_images=reference_images,
                    aspect_ratio=aspect_ratio, model=model, caption=caption,
                    image_data=image_data, motion_file=motion_file,
                    frame_timestamp=frame_timestamp,
                    motion_prompt=motion_prompt)
            except (ImageLibraryError, OSError) as exc:
                raise ReviewRequestError(str(exc)) from exc
        elif action in SETTINGS_ACTIONS:
            try:
                action_plan = validate_settings_action(
                    self, action, settings=settings)
            except ValueError as exc:
                raise ReviewRequestError(str(exc)) from exc
        elif action in ASSET_ACTIONS:
            try:
                action_plan = validate_asset_action(
                    self, action, asset_id=asset_id, kind=kind,
                    description=description, file=file,
                    image_prompt=image_prompt, aspect_ratio=aspect_ratio,
                    model=model, caption=caption, image_data=image_data,
                    voice_audio_data=voice_audio_data,
                    voice_text=voice_text)
            except (AssetLibraryError, OSError) as exc:
                raise ReviewRequestError(str(exc)) from exc
        elif any(value is not None for value in (
            sound_id, asset_id, reference_id, candidate_file,
            trim_start, trim_end, reviewer, asset_patch,
            source_image, motion_prompt, motion_file,
            reference_prompt, reference_image_data, aspect_ratio, video_prompt,
            image_prompt, reference_images,
            image_id, caption, image_data, model, settings,
            kind, description, voice_audio_data, voice_text)):
            raise ReviewRequestError(
                "action fields require a matching action"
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
                "motion_file": motion_file,
                "candidate_file": candidate_file,
                "video_model": video_model,
                "status": "running",
                "elapsed_seconds": 0,
                "output": "",
            }
            job = dict(self.action_job)
            self.action_started_at = time.monotonic()
        parameters = {
            "shot_id": shot_id, "sound_id": sound_id, "asset_id": asset_id,
            "reference_id": reference_id, "candidate_file": candidate_file,
            "reviewer": reviewer, "video_model": video_model,
            "frame_timestamp": frame_timestamp, "source_image": source_image,
            "motion_prompt": motion_prompt, "motion_file": motion_file,
            "reference_prompt": reference_prompt, "aspect_ratio": aspect_ratio,
            "reference_image_data": (
                f"[{len(reference_image_data)} characters]"
                if reference_image_data is not None else None
            ),
            "asset_patch": asset_patch,
            "video_input_mode": video_input_mode,
            "start_image": start_image,
            "end_image": end_image,
            "video_prompt": (
                f"[{len(video_prompt)} characters]"
                if video_prompt is not None else None
            ),
            "image_prompt": image_prompt,
            "reference_images": reference_images,
            "image_id": image_id,
            "caption": caption,
            "model": model,
            "settings": settings,
            "kind": kind,
            "description": description,
            "voice_audio_data": (
                f"[{len(voice_audio_data)} characters]"
                if voice_audio_data is not None else None
            ),
            "voice_text": voice_text,
        }
        self.log_operation(
            "started", job["id"], action, "running", parameters=parameters,
        )
        threading.Thread(
            target=self._run_action,
            args=(
                job["id"], action, flag, shot_id, sound_id, approval,
                video_model, video_input_mode, asset_id, reference_id, visual_approval,
                visual_update, frame_timestamp, reference_motion,
                reference_update, video_prompt_update, video_start_image_update,
                video_end_image_update, action_plan,
            ),
            daemon=True,
        ).start()
        return job

    def _run_action(self, job_id: str, action: str, flag: str | None,
                    shot_id: str | None, sound_id: str | None,
                    approval: tuple[Path, Path, float, float, str] | None,
                    video_model: str | None, video_input_mode: str | None,
                    asset_id: str | None,
                    reference_id: str | None,
                    visual_approval: tuple[str, str, str, Path, str] | None,
                    visual_update: dict | None,
                    frame_timestamp: float | None,
                    reference_motion: dict[str, Any] | None,
                    reference_update: dict[str, Any] | None,
                    video_prompt_update: tuple[Path, str] | None,
                    video_start_image_update: str | None,
                    video_end_image_update: str | None,
                    action_plan: dict[str, Any] | None = None) -> None:
        if action in IMAGE_ACTIONS or action in SETTINGS_ACTIONS \
                or action in ASSET_ACTIONS:
            assert action_plan is not None
            try:
                if action in IMAGE_ACTIONS:
                    status, output = execute_image_action(
                        self, job_id, action, action_plan)
                elif action in ASSET_ACTIONS:
                    status, output = execute_asset_action(
                        self, job_id, action, action_plan)
                else:
                    status, output = execute_settings_action(
                        self, job_id, action, action_plan)
                if status == "succeeded":
                    with self.render_lock:
                        storyboard = json.loads(
                            self.storyboard_path.read_text(encoding="utf-8")
                        )
                        self.render_deck(
                            storyboard, self.base, self.deck_dir,
                            self.selected, review_token=self.review_token,
                        )
            except Exception as exc:
                output = str(exc)
                status = "failed"
            self.finish_action(job_id, action, status, output)
            return
        if action == "update-video-prompt":
            assert shot_id is not None and video_prompt_update is not None
            try:
                with self.render_lock:
                    prompt_path, prompt = video_prompt_update
                    atomic_write_text(prompt_path, prompt)
                    storyboard = json.loads(
                        self.storyboard_path.read_text(encoding="utf-8")
                    )
                    self.render_deck(
                        storyboard, self.base, self.deck_dir, self.selected,
                        review_token=self.review_token,
                    )
                output = f"Video description saved: {prompt_path}"
                status = "succeeded"
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                output = str(exc)
                status = "failed"
            self.finish_action(job_id, action, status, output)
            return
        if action in {"create-reference-image", "add-reference-image",
                  "remove-reference-image"}:
            assert reference_id is not None and reference_update is not None
            try:
                with self.render_lock:
                    updated = reference_update["storyboard"]
                    if action == "create-reference-image":
                        atomic_write_text(
                            reference_update["prompt_path"],
                            reference_update["prompt"] + "\n",
                        )
                    elif action == "add-reference-image":
                        atomic_write_bytes(
                            reference_update["output_path"],
                            reference_update["image_bytes"],
                        )
                    atomic_write_storyboard(self.storyboard_path, updated)
                if action == "create-reference-image":
                    environment = dict(os.environ)
                    assert self.api_key is not None
                    environment["OPENROUTER_API_KEY"] = self.api_key
                    command = [
                        sys.executable,
                        str(Path(__file__).resolve().with_name("run_storyboard.py")),
                        "--storyboard", str(self.storyboard_path),
                        "--base-dir", str(self.base), "--refs-only",
                        "--reference-id", reference_id,
                    ]
                    result = subprocess.run(
                        command, cwd=self.base, env=environment,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        text=True, check=False,
                    )
                    output = result.stdout[-MAX_ACTION_OUTPUT:]
                    status = "succeeded" if result.returncode == 0 else "failed"
                elif action == "add-reference-image":
                    output = f"Reference image added: {reference_id}"
                    status = "succeeded"
                else:
                    output = (
                        f"Reference removed from library: {reference_id}. "
                        "Canonical image, prompt, versions, and motion candidates were retained."
                    )
                    status = "succeeded"
                with self.render_lock:
                    current = json.loads(
                        self.storyboard_path.read_text(encoding="utf-8")
                    )
                    self.render_deck(
                        current, self.base, self.deck_dir, self.selected,
                        review_token=self.review_token,
                    )
            except Exception as exc:
                output = str(exc)
                status = "failed"
            self.finish_action(job_id, action, status, output)
            return
        if action in {"generate-reference-motion", "generate-reference-version",
                      "save-reference-frame"}:
            assert reference_id is not None and reference_motion is not None
            try:
                if action == "generate-reference-motion":
                    environment = dict(os.environ)
                    assert self.api_key is not None
                    environment["OPENROUTER_API_KEY"] = self.api_key
                    returncode, output = self.run_action_command(
                        job_id, action, reference_motion["command"], environment,
                    )
                    status = "succeeded" if returncode == 0 else "failed"
                elif action == "generate-reference-version":
                    environment = dict(os.environ)
                    assert self.api_key is not None
                    environment["OPENROUTER_API_KEY"] = self.api_key
                    returncode, output = self.run_action_command(
                        job_id, action, reference_motion["command"], environment,
                    )
                    if returncode == 0:
                        frame, sidecar = save_generated_reference_version(
                            project_dir=self.storyboard_path.parent,
                            reference_id=reference_id,
                            candidate=reference_motion["output"],
                            source=reference_motion["source"],
                            references=reference_motion["references"],
                            prompt=reference_motion["prompt"],
                            model=reference_motion["model"],
                            aspect_ratio=reference_motion["aspect_ratio"],
                        )
                        output = (
                            f"Reference image version saved: {frame}\n"
                            f"Provenance: {sidecar}\n{output}"
                        )
                        status = "succeeded"
                    else:
                        reference_motion["output"].unlink(missing_ok=True)
                        status = "failed"
                else:
                    frame, sidecar = extract_reference_frame(
                        project_dir=self.storyboard_path.parent,
                        reference_id=reference_id,
                        motion_file=reference_motion["motion_file"],
                        timestamp=reference_motion["frame_timestamp"],
                    )
                    output = f"Reference frame version saved: {frame}\nProvenance: {sidecar}"
                    status = "succeeded"
                if status == "succeeded":
                    with self.render_lock:
                        storyboard = json.loads(
                            self.storyboard_path.read_text(encoding="utf-8")
                        )
                        self.render_deck(
                            storyboard, self.base, self.deck_dir, self.selected,
                            review_token=self.review_token,
                        )
            except Exception as exc:
                output = str(exc)
                status = "failed"
            self.finish_action(job_id, action, status, output)
            return
        if action == "update-video-start-image":
            assert shot_id is not None and video_start_image_update is not None
            try:
                with self.render_lock:
                    storyboard = json.loads(
                        self.storyboard_path.read_text(encoding="utf-8")
                    )
                    shot = next(
                        item for item in storyboard["shots"]
                        if item.get("id") == shot_id
                    )
                    shot.setdefault("video", {})["start_image"] = video_start_image_update
                    atomic_write_storyboard(self.storyboard_path, storyboard)
                    self.render_deck(
                        storyboard, self.base, self.deck_dir, self.selected,
                        review_token=self.review_token,
                    )
                output = f"Video start image saved: {video_start_image_update}"
                status = "succeeded"
            except Exception as exc:
                output = str(exc)
                status = "failed"
            self.finish_action(job_id, action, status, output)
            return
        if action == "update-video-end-image":
            assert shot_id is not None and video_end_image_update is not None
            try:
                with self.render_lock:
                    storyboard = json.loads(
                        self.storyboard_path.read_text(encoding="utf-8")
                    )
                    shot = next(
                        item for item in storyboard["shots"]
                        if item.get("id") == shot_id
                    )
                    video = shot.setdefault("video", {})
                    if video_end_image_update:
                        video["end_image"] = video_end_image_update
                        video["input_mode"] = "reverse_frame_pair"
                        output = f"Video end image saved: {video_end_image_update}"
                    else:
                        video.pop("end_image", None)
                        if video.get("input_mode") == "reverse_frame_pair":
                            video["input_mode"] = "first_frame"
                        output = "Video end image cleared"
                    atomic_write_storyboard(self.storyboard_path, storyboard)
                    self.render_deck(
                        storyboard, self.base, self.deck_dir, self.selected,
                        review_token=self.review_token,
                    )
                status = "succeeded"
            except Exception as exc:
                output = str(exc)
                status = "failed"
            self.finish_action(job_id, action, status, output)
            return
        if action == "use-previous-final-frame":
            assert shot_id is not None
            try:
                with self.render_lock:
                    storyboard = json.loads(
                        self.storyboard_path.read_text(encoding="utf-8")
                    )
                    source, target = extract_previous_final_frame(
                        storyboard, shot_id, self.base, frame_timestamp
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
            self.finish_action(job_id, action, status, output)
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
            self.finish_action(job_id, action, status, output)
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
            self.finish_action(job_id, action, status, output)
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
            self.finish_action(job_id, action, status, output)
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
        if video_input_mode is not None:
            command.extend(("--video-input-mode", video_input_mode))
        if action == "dry-run-clips":
            command.append("--dry-run")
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
            if result.returncode == 0 and action != "dry-run-clips":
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
        self.finish_action(job_id, action, status, output)


class ReviewRequestHandler(SimpleHTTPRequestHandler):
    server: StoryboardReviewServer

    def log_message(self, format: str, *args: object) -> None:
        if not self.server.quiet:
            super().log_message(format, *args)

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
            payload: object = None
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
                            "video_input_mode",
                            "asset_id", "reference_id", "asset_patch",
                            "frame_timestamp", "source_image",
                            "motion_prompt", "motion_file", "reference_prompt",
                            "reference_image_data", "aspect_ratio",
                            "start_image", "end_image",
                            "video_prompt", "image_prompt", "reference_images",
                            "image_id", "caption", "image_data", "model",
                            "settings", "kind", "description",
                            "voice_audio_data", "voice_text"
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
                            and not isinstance(payload["video_model"], str)) \
                        or ("video_input_mode" in payload
                            and not isinstance(payload["video_input_mode"], str)) \
                        or ("source_image" in payload
                            and not isinstance(payload["source_image"], str)) \
                        or ("motion_prompt" in payload
                            and not isinstance(payload["motion_prompt"], str)) \
                        or ("motion_file" in payload
                            and not isinstance(payload["motion_file"], str)) \
                        or ("reference_prompt" in payload
                            and not isinstance(payload["reference_prompt"], str)) \
                        or ("reference_image_data" in payload
                            and not isinstance(payload["reference_image_data"], str)) \
                        or ("aspect_ratio" in payload
                            and not isinstance(payload["aspect_ratio"], str)) \
                        or ("start_image" in payload
                            and not isinstance(payload["start_image"], str)) \
                        or ("end_image" in payload
                            and not isinstance(payload["end_image"], str)) \
                        or ("video_prompt" in payload
                            and not isinstance(payload["video_prompt"], str)) \
                        or ("image_prompt" in payload
                            and not isinstance(payload["image_prompt"], str)) \
                        or ("reference_images" in payload
                            and not isinstance(payload["reference_images"], list)) \
                        or ("image_id" in payload
                            and not isinstance(payload["image_id"], str)) \
                        or ("caption" in payload
                            and not isinstance(payload["caption"], str)) \
                        or ("image_data" in payload
                            and not isinstance(payload["image_data"], str)) \
                        or ("model" in payload
                            and not isinstance(payload["model"], str)) \
                        or ("settings" in payload
                            and not isinstance(payload["settings"], dict)) \
                        or ("kind" in payload
                            and not isinstance(payload["kind"], str)) \
                        or ("description" in payload
                            and not isinstance(payload["description"], str)) \
                        or ("voice_audio_data" in payload
                            and not isinstance(payload["voice_audio_data"], str)) \
                        or ("voice_text" in payload
                            and not isinstance(payload["voice_text"], str)):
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
                    video_input_mode=payload.get("video_input_mode"),
                    frame_timestamp=payload.get("frame_timestamp"),
                    source_image=payload.get("source_image"),
                    motion_prompt=payload.get("motion_prompt"),
                    motion_file=payload.get("motion_file"),
                    reference_prompt=payload.get("reference_prompt"),
                    reference_image_data=payload.get("reference_image_data"),
                    aspect_ratio=payload.get("aspect_ratio"),
                    start_image=payload.get("start_image"),
                    end_image=payload.get("end_image"),
                    video_prompt=payload.get("video_prompt"),
                    image_prompt=payload.get("image_prompt"),
                    reference_images=payload.get("reference_images"),
                    image_id=payload.get("image_id"),
                    caption=payload.get("caption"),
                    image_data=payload.get("image_data"),
                    model=payload.get("model"),
                    settings=payload.get("settings"),
                    kind=payload.get("kind"),
                    description=payload.get("description"),
                    voice_audio_data=payload.get("voice_audio_data"),
                    voice_text=payload.get("voice_text"),
                )
                self._json(HTTPStatus.ACCEPTED, job)
            except (ReviewRequestError, json.JSONDecodeError) as exc:
                operation = payload.get("action", "unknown-action") \
                    if isinstance(payload, Mapping) else "unknown-action"
                self.server.log_operation(
                    "rejected", secrets.token_urlsafe(8), str(operation),
                    "failed", parameters=payload, output=str(exc),
                )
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
        operation_id: str | None = None
        started_at: float | None = None
        try:
            payload = json.loads(self.rfile.read(length))
            operation_id = secrets.token_urlsafe(8)
            started_at = time.monotonic()
            self.server.log_operation(
                "started", operation_id, "remix-shot", "running",
                parameters={"shot_id": shot_id, "patch": payload},
            )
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
            duration = time.monotonic() - started_at
            self.server.log_operation(
                "finished", operation_id, "remix-shot", "succeeded",
                duration_seconds=round(duration, 3),
                result={
                    "shot_id": shot_id,
                    "mix": mix.output_path.relative_to(self.server.base).as_posix(),
                    "final": relative_final,
                },
            )
            self._json(HTTPStatus.OK, {
                "status": "rendered",
                "mix": mix.output_path.relative_to(self.server.base).as_posix(),
                "final_url": "/" + urllib.parse.quote(relative_final, safe="/"),
            })
        except (ReviewRequestError, StoryboardAudioError, OSError, ValueError,
                json.JSONDecodeError) as exc:
            if operation_id is not None:
                duration = time.monotonic() - started_at \
                    if started_at is not None else None
                self.server.log_operation(
                    "finished", operation_id, "remix-shot", "failed",
                    duration_seconds=round(duration, 3)
                    if duration is not None else None,
                    output=str(exc)[-MAX_LOGGED_OUTPUT:],
                )
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            if operation_id is not None:
                duration = time.monotonic() - started_at \
                    if started_at is not None else None
                self.server.log_operation(
                    "finished", operation_id, "remix-shot", "failed",
                    duration_seconds=round(duration, 3)
                    if duration is not None else None,
                    output=str(exc)[-MAX_LOGGED_OUTPUT:],
                )
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})


def serve_review_deck(*, storyboard_path: Path, base: Path, deck_dir: Path,
                      selected: set[str] | None, render_deck: Callable[..., None],
                      port: int, open_browser: bool = True,
                      api_key: str | None = None,
                      quiet: bool = False) -> None:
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
        quiet=quiet,
    )
    url = f"http://127.0.0.1:{server.server_port}/{urllib.parse.quote(relative_page, safe='/')}"
    print(f"Review deck: {url}", flush=True,
          file=sys.stderr if quiet else sys.stdout)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
