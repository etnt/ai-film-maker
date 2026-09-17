#!/usr/bin/env python3
"""
run_storyboard.py — Automate a film storyboard defined in storyboard.json.

For every shot it:
  1. Ensures the reference anchor images exist (character/set sheets); if
     missing, generates them via the OpenRouter Image API from their prompts.
  2. Ensures the shot's start image exists; if missing, generates it with the
     shot's image prompt plus any configured reference images (identity
     locking) passed as input_references.
  3. Invokes generate_video.py (image-to-video) with the shot's video prompt
     and parameters, producing the shot's clip.

Authentication:
  Set the OPENROUTER_API_KEY environment variable, or pass --api-key.

Examples:
  python3 run_storyboard.py --dry-run            # preview, zero cost
  python3 run_storyboard.py --play               # table read-through: print
                                                 #   the storyboard shot by shot
    python3 run_storyboard.py --create-deck        # browsable HTML shot deck
    python3 run_storyboard.py --validate-audio     # offline audio/schema checks
  python3 run_storyboard.py --refs-only          # only reference anchors
  python3 run_storyboard.py --images-only        # anchors + shot stills
  python3 run_storyboard.py                      # anchors + stills + clips
  python3 run_storyboard.py --shots shot-04,shot-05
  python3 run_storyboard.py --force-images
  python3 run_storyboard.py --video-model minimax/hailuo-3 --video-resolution 2K
    python3 run_storyboard.py --image-model openai/gpt-image-2

Requires only the Python standard library (no external packages).
Paths in storyboard.json are relative to the base directory, which defaults
to the parent of the storyboard's project directory (i.e. the grandparent of
storyboard.json — the repository root in the standard layout). Override with
--base-dir. The script itself can live anywhere.
"""

import argparse
import base64
import html
import json
import mimetypes
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from reference_library import REFERENCE_ASPECT_RATIOS, reference_usages
from reference_motion import list_motion_candidates, list_reference_versions
from storyboard_audio import (
    StoryboardAudioError,
    generate_dialogue_audio,
    raven_profile_for_storyboard,
    speech_delivery,
    speech_speaker,
    validate_storyboard_audio,
)
from storyboard_media import build_shot_mix, mux_shot_video
from storyboard_review import serve_review_deck
from storyboard_sound import (
    SoundRequestError,
    generate_sound_request,
    validate_sound_requests,
)
from voice_providers.pocket_tts_raven import (
    PocketTtsRavenProvider,
    load_raven_installation,
)
from visual_asset_manager import (
    CANDIDATE_REPORT_SCHEMA_VERSION,
    list_visual_asset_candidates,
    sha256_file,
)
from studio.pages.bom import create_studio_bom_page
from studio.pages.front import create_studio_index
from studio.pages.panels import (
    _asset_reference_states, _deck_video_references, _deck_visual_assets,
    _studio_visual_asset_panel, deck_audio_section, deck_review_script,
    deck_shot_actions, deck_timing_controls,
)
from studio.pages.references import (
    _studio_reference_gallery, _studio_reference_summary,
    create_reference_library_page,
)
from studio.render import create_deck, render_deck
from studio.shared import (
    ASSET_FIELDS, ASSET_TYPES, ASSET_VISIBILITIES, BINDING_FIELDS,
    DEFAULT_IMAGE_MODEL, DEFAULT_IMAGE_QUALITY, QUIET,
    REFERENCE_MOTION_CLIENT_SCRIPT, REFERENCE_MOTION_PRESETS,
    VisualAssetError, _asset_path, _deck_file_ready, _studio_navigation,
    _studio_shot_state, deck_asset_url, die, log, read_prompt_file,
)

IMAGES_API_URL = "https://openrouter.ai/api/v1/images"

DEFAULT_VIDEO_MODEL = "minimax/hailuo-3"
VIDEO_INPUT_REFERENCE_MODELS = frozenset({"minimax/hailuo-3"})


@dataclass(frozen=True)
class ResolvedAssetBindings:
    references: list[dict]
    still_block: str
    motion_block: str


def load_storyboard(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        die(f"cannot read storyboard {path}: {exc}")


def play_storyboard(storyboard: dict, base: Path,
                    selected: set[str] | None) -> None:
    """Table read-through: print the storyboard shot by shot — synopsis,
    dialogue (`Says:` lines) and audio cues pulled from each shot's video
    prompt file — so the film can be read through and reviewed. Nothing is
    generated; no API key is needed. Honors --shots for partial playbacks."""
    shots = [shot for shot in storyboard["shots"]
             if not selected or shot["id"] in selected]
    if not shots:
        die("no shots matched --shots for --play")

    project = storyboard.get("project", {})
    total_duration = sum((shot["video"].get("duration") or 0)
                         for shot in shots)
    rule = "=" * 72
    print(rule)
    print(f"  {project.get('title', 'Untitled storyboard')}")
    print(f"  read-through: {len(shots)} shot(s), {total_duration} s total")
    print(rule)

    for index, shot in enumerate(shots, 1):
        video_cfg = shot["video"]
        duration = video_cfg.get("duration")
        prompt = read_prompt_file(base / video_cfg["prompt_file"])
        says = [line.strip() for line in prompt.splitlines()
                if line.strip().startswith("Says:")]
        audio = [line.strip() for line in prompt.splitlines()
                 if line.strip().startswith(("Audio:", "SFX:"))]
        ends = [line.strip() for line in prompt.splitlines()
                if line.strip().startswith("Ends on")]

        print()
        label = f"{index:02d}/{len(shots)}  {shot['id']} · {shot['title']}"
        if duration:
            label += f"  ({duration} s)"
        print(label)
        if shot.get("synopsis"):
            print(textwrap.fill(shot["synopsis"], width=72,
                                initial_indent="  ",
                                subsequent_indent="  "))
        print()
        if says:
            for line in says:
                print(textwrap.fill(line, width=72,
                                    initial_indent="  >> ",
                                    subsequent_indent="     "))
        else:
            print("  >> (no dialogue — action / ambience only)")
        for line in audio:
            print(textwrap.fill(line, width=72,
                                initial_indent="  ~~ ",
                                subsequent_indent="     "))
        if ends:
            print(textwrap.fill(ends[0], width=72,
                                initial_indent="  -> ",
                                subsequent_indent="     "))

    print()
    print(rule)
    print("  End of read-through.")
    print(rule)


def sniff_image_mime(raw: bytes) -> str | None:
    """Detect the real image MIME from magic bytes (extensions can lie —
    e.g. seedream returns JPEG bytes even when the filename says .png)."""
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"GIF87a") or raw.startswith(b"GIF89a"):
        return "image/gif"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def load_image_data_url(path: Path) -> str:
    """Encode a local image file as a base64 data URL."""
    raw = path.read_bytes()
    mime = sniff_image_mime(raw) \
        or mimetypes.guess_type(str(path))[0] \
        or "image/png"
    return f"data:{mime};base64,{base64.b64encode(raw).decode()}"


def _non_empty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_visual_assets(storyboard: dict, base: Path,
                           selected: set[str] | None = None) -> None:
    """Validate visual asset definitions and selected shot bindings locally."""
    project = storyboard.get("project", {})
    assets = project.get("assets", {})
    reference_images = project.get("reference_images", {})
    errors = []
    if not isinstance(assets, dict):
        raise VisualAssetError("project.assets must be an object")

    selected_asset_ids = set(assets) if selected is None else set()
    selected_shots = [
        shot for shot in storyboard.get("shots", [])
        if selected is None or shot.get("id") in selected
    ]
    for shot in selected_shots:
        bindings = shot.get("start_image", {}).get("assets", [])
        if not isinstance(bindings, list):
            errors.append(f"{shot.get('id', '<unknown>')}: start_image.assets must be an array")
            continue
        seen = set()
        for binding in bindings:
            if not isinstance(binding, dict):
                errors.append(f"{shot.get('id', '<unknown>')}: asset binding must be an object")
                continue
            unknown = sorted(set(binding) - BINDING_FIELDS)
            if unknown:
                errors.append(
                    f"{shot.get('id', '<unknown>')}: unknown asset binding fields: "
                    + ", ".join(unknown)
                )
            asset_id = binding.get("asset")
            if not _non_empty_string(asset_id):
                errors.append(f"{shot.get('id', '<unknown>')}: asset binding requires asset")
                continue
            if asset_id in seen:
                errors.append(
                    f"{shot.get('id', '<unknown>')}: duplicate asset binding '{asset_id}'"
                )
                continue
            seen.add(asset_id)
            selected_asset_ids.add(asset_id)
            if asset_id not in assets:
                errors.append(f"{shot.get('id', '<unknown>')}: unknown asset '{asset_id}'")
            visibility = binding.get("visibility", "visible")
            if visibility not in ASSET_VISIBILITIES:
                errors.append(
                    f"{shot.get('id', '<unknown>')}: unsupported visibility '{visibility}'"
                )
            if "shot_notes" in binding and not _non_empty_string(binding["shot_notes"]):
                errors.append(f"{shot.get('id', '<unknown>')}: shot_notes must not be empty")

    for asset_id in selected_asset_ids:
        asset = assets.get(asset_id)
        if asset is None:
            continue
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", asset_id):
            errors.append(f"invalid asset ID '{asset_id}'")
        if not isinstance(asset, dict):
            errors.append(f"asset '{asset_id}' must be an object")
            continue
        unknown = sorted(set(asset) - ASSET_FIELDS)
        if unknown:
            errors.append(f"asset '{asset_id}' has unknown fields: {', '.join(unknown)}")
        if asset.get("type") not in ASSET_TYPES:
            errors.append(f"asset '{asset_id}' has unsupported type '{asset.get('type')}'")
        for field in ("name", "description"):
            if not _non_empty_string(asset.get(field)):
                errors.append(f"asset '{asset_id}' requires non-empty {field}")
        for field in ("references", "constraints", "motion_constraints"):
            values = asset.get(field, [])
            if not isinstance(values, list):
                errors.append(f"asset '{asset_id}' {field} must be an array")
                continue
            if field != "references":
                for value in values:
                    if not _non_empty_string(value):
                        errors.append(f"asset '{asset_id}' {field} entries must not be empty")
            else:
                for spec in values:
                    if not isinstance(spec, dict) or not ({"ref", "image"} & set(spec)):
                        errors.append(
                            f"asset '{asset_id}' reference requires ref or image"
                        )
                        continue
                    if "ref" in spec and spec["ref"] not in reference_images:
                        errors.append(
                            f"asset '{asset_id}' has unknown reference key '{spec['ref']}'"
                        )
                    if "image" in spec:
                        try:
                            _asset_path(spec["image"], base, f"asset '{asset_id}' reference")
                        except VisualAssetError as exc:
                            errors.append(str(exc))
        attachment = asset.get("attachment")
        if attachment is not None:
            if not isinstance(attachment, dict) or not _non_empty_string(
                    attachment.get("body_part")):
                errors.append(
                    f"asset '{asset_id}' attachment requires non-empty body_part"
                )

    if errors:
        raise VisualAssetError("visual asset validation failed:\n- " + "\n- ".join(errors))


def merge_input_references(references: list[dict]) -> list[dict]:
    """Deduplicate resolved paths in first-use order and combine their roles."""
    merged = []
    by_path = {}
    for reference in references:
        path = reference["path"].resolve()
        current = by_path.get(path)
        if current is None:
            current = {"path": path, "roles": []}
            by_path[path] = current
            merged.append(current)
        role = reference.get("role")
        if role and role not in current["roles"]:
            current["roles"].append(role)
    return merged


def _resolved_reference_specs(specs: list, reference_images: dict,
                              base: Path) -> list[dict]:
    resolved = []
    for spec in specs:
        if "ref" in spec:
            entry = reference_images.get(spec["ref"])
            if entry is None:
                raise VisualAssetError(f"unknown reference key: {spec['ref']}")
            path = _asset_path(entry.get("output_file"), base, f"reference {spec['ref']}")
        else:
            path = _asset_path(spec.get("image"), base, "direct image reference")
        if path is None:
            raise VisualAssetError("reference requires a non-empty ref or image path")
        resolved.append({"path": path, "role": spec.get("role")})
    return resolved


def _asset_continuity_block(bindings: list[dict], assets: dict,
                            *, motion: bool) -> str:
    sections = []
    for binding in bindings:
        asset_id = binding["asset"]
        asset = assets[asset_id]
        lines = [
            f"- {asset_id}: {asset['name']} ({asset['type']})",
            f"  description: {asset['description']}",
        ]
        owner = asset.get("owner")
        if owner:
            lines.append(f"  owner: {owner}")
        attachment = asset.get("attachment")
        if attachment:
            placement = attachment.get("placement", "at")
            persistence = "; persistent" if attachment.get("persistent") else ""
            lines.append(
                f"  attachment: {placement} {owner + chr(39) + 's ' if owner else ''}"
                f"anatomical {attachment['body_part']}{persistence}"
            )
        lines.append(f"  visibility: {binding.get('visibility', 'visible')}")
        if binding.get("shot_notes"):
            lines.append(f"  shot notes: {binding['shot_notes']}")
        constraints = list(asset.get("constraints", []))
        if motion:
            constraints.extend(asset.get("motion_constraints", []))
        lines.extend(f"  constraint: {constraint}" for constraint in constraints)
        sections.append("\n".join(lines))
    if not sections:
        return ""
    return "\n\nASSET CONTINUITY (binding):\n" + "\n".join(sections)


def resolve_asset_bindings(shot: dict, assets: dict, reference_images: dict,
                           base: Path) -> ResolvedAssetBindings:
    """Resolve legacy and asset references plus deterministic prompt blocks."""
    image_cfg = shot.get("start_image", {})
    bindings = image_cfg.get("assets", [])
    legacy = _resolved_reference_specs(
        image_cfg.get("references", []), reference_images, base
    )
    asset_references = []
    for binding in bindings:
        asset = assets[binding["asset"]]
        asset_references.extend(_resolved_reference_specs(
            asset.get("references", []), reference_images, base
        ))
    references = merge_input_references(legacy + asset_references)
    roles = [role for reference in references for role in reference["roles"]]
    role_block = ""
    if roles:
        role_block = ("\n\nREFERENCE IMAGE ROLES (binding):\n"
                      + "\n".join(f"- {role}" for role in roles))
    return ResolvedAssetBindings(
        references=references,
        still_block=role_block + _asset_continuity_block(bindings, assets, motion=False),
        motion_block=_asset_continuity_block(bindings, assets, motion=True),
    )


def resolve_references(specs: list, reference_images: dict, base: Path,
                       append_roles: bool) -> tuple[list, str]:
    """Resolve a shot/anchor reference spec list into API input_references.

    Each spec is either {"ref": "<key>", "role": "..."} (key into the
    project's reference_images map) or {"image": "<path>", "role": "..."}.
    Role sentences are collected into a binding block appended to the prompt.
    """
    refs, roles = [], []
    for spec in specs:
        if "ref" in spec:
            entry = reference_images.get(spec["ref"])
            if entry is None:
                die(f"unknown reference key: {spec['ref']}")
            path = base / entry["output_file"]
        else:
            path = base / spec["image"]
        if not path.exists():
            die(f"reference image missing (generate it first): {path}")
        refs.append({"type": "image_url",
                     "image_url": {"url": load_image_data_url(path)}})
        if append_roles and spec.get("role"):
            roles.append(spec["role"])
    role_block = ""
    if roles:
        role_block = ("\n\nREFERENCE IMAGE ROLES (binding):\n"
                      + "\n".join(f"- {role}" for role in roles))
    return refs, role_block


def post_image(payload: dict, api_key: str, out_path: Path, label: str,
               attempts: int = 3) -> Path:
    """POST one image-generation request and save data[0] to out_path.

    Retries transient failures (HTTP 5xx, 429, network errors) with
    exponential backoff — failed generations are not billed, so a retry
    never double-charges. Non-transient HTTP errors (other 4xx) raise.
    """
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        if attempt > 1:
            wait = min(10 * 2 ** (attempt - 2), 60)
            log(f"{label}: retrying in {wait}s "
                f"(attempt {attempt}/{attempts} after: {last_error})")
            time.sleep(wait)
        else:
            log(f"generating image: {label} ({payload['model']}) ...")
        request = urllib.request.Request(
            IMAGES_API_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=600) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code < 500 and exc.code != 429:
                die(f"{label}: non-transient HTTP error: {exc}")
            continue
        except urllib.error.URLError as exc:
            last_error = exc
            continue

        images = result.get("data") or []
        if not images or not images[0].get("b64_json"):
            die(f"no image data in response for {label}")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(base64.b64decode(images[0]["b64_json"]))
        log(f"image saved: {out_path}")
        return out_path

    die(f"{label}: failed after {attempts} attempts: {last_error}")


def generate_reference_anchors(storyboard: dict, api_key: str, base: Path,
                               force: bool,
                               image_model: str | None = None,
                               reference_id: str | None = None) -> None:
    """Generate the project's canonical reference anchor images if missing.

    `image_model` (optional) overrides each entry's 'model' from the JSON.
    """
    refs_cfg = storyboard.get("project", {}).get("reference_images", {})
    if reference_id is not None and reference_id not in refs_cfg:
        raise VisualAssetError(f"unknown reference '{reference_id}'")
    for key, entry in refs_cfg.items():
        if reference_id is not None and key != reference_id:
            continue
        out_path = base / entry["output_file"]
        if out_path.exists() and not force:
            log(f"[ref:{key}] anchor exists: {out_path}")
            continue
        prompt = read_prompt_file(base / entry["prompt_file"])
        model = image_model or entry.get("model", DEFAULT_IMAGE_MODEL)
        payload = {
            "model": model,
            "prompt": prompt,
            "aspect_ratio": entry.get("aspect_ratio", "16:9"),
        }
        quality = entry.get("quality")
        if quality or model == DEFAULT_IMAGE_MODEL:
            payload["quality"] = quality or DEFAULT_IMAGE_QUALITY
        refs, _ = resolve_references(entry.get("input_images", []),
                                     refs_cfg, base, append_roles=False)
        if refs:
            payload["input_references"] = refs
        post_image(payload, api_key, out_path, f"ref:{key}")


def generate_visual_asset_candidate(storyboard: dict, asset_id: str,
                                    reference_id: str, api_key: str,
                                    base: Path, *, now: str | None = None,
                                    image_model: str | None = None,
                                    project_dir: Path | None = None) -> Path:
    """Generate one review-only asset anchor candidate without promotion."""
    project = storyboard.get("project", {})
    assets = project.get("assets", {})
    references = project.get("reference_images", {})
    asset = assets.get(asset_id) if isinstance(assets, dict) else None
    if not isinstance(asset, dict):
        raise VisualAssetError(f"unknown asset '{asset_id}'")
    bound_reference_ids = {
        spec.get("ref") for spec in asset.get("references", [])
        if isinstance(spec, dict) and isinstance(spec.get("ref"), str)
    }
    if reference_id not in bound_reference_ids:
        raise VisualAssetError(
            f"reference '{reference_id}' is not bound to asset '{asset_id}'"
        )
    entry = references.get(reference_id) if isinstance(references, dict) else None
    if not isinstance(entry, dict):
        raise VisualAssetError(f"unknown reference key: {reference_id}")
    prompt_path = _asset_path(
        entry.get("prompt_file"), base, f"reference {reference_id} prompt"
    )
    canonical = _asset_path(
        entry.get("output_file"), base, f"reference {reference_id} output"
    )
    if prompt_path is None or canonical is None:
        raise VisualAssetError(f"reference '{reference_id}' has incomplete paths")
    prompt = read_prompt_file(prompt_path)
    model = image_model or entry.get("model", DEFAULT_IMAGE_MODEL)
    payload = {
        "model": model,
        "prompt": prompt,
        "aspect_ratio": entry.get("aspect_ratio", "16:9"),
    }
    quality = entry.get("quality")
    if quality or model == DEFAULT_IMAGE_MODEL:
        payload["quality"] = quality or DEFAULT_IMAGE_QUALITY
    input_references, _ = resolve_references(
        entry.get("input_images", []), references, base, append_roles=False
    )
    if input_references:
        payload["input_references"] = input_references
    timestamp = now or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    suffix = canonical.suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
        suffix = ".png"
    project_dir = project_dir.resolve() if project_dir is not None \
        else canonical.parent.parent
    candidate_dir = project_dir / "images" / "candidates" / "assets" / asset_id
    candidate = candidate_dir / f"candidate-{timestamp}{suffix}"
    if candidate.exists() or candidate.with_suffix(".json").exists():
        raise VisualAssetError(f"asset candidate already exists: {candidate.name}")
    post_image(payload, api_key, candidate, f"asset:{asset_id}/{reference_id} candidate")
    report = {
        "schema_version": CANDIDATE_REPORT_SCHEMA_VERSION,
        "asset_id": asset_id,
        "reference_id": reference_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "prompt_file": prompt_path.relative_to(base).as_posix(),
        "model": model,
        "candidate": {
            "file": candidate.name,
            "sha256": sha256_file(candidate),
            "size": candidate.stat().st_size,
        },
    }
    candidate.with_suffix(".json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    return candidate


def generate_start_image(shot: dict, api_key: str, base: Path,
                         reference_images: dict, force: bool,
                         image_model: str | None = None,
                         assets: dict | None = None) -> Path:
    """Generate the shot's start image, with identity-locking references.

    `image_model` (optional) overrides the shot's image 'model' from the JSON.
    """
    image_cfg = shot["start_image"]
    out_path = base / image_cfg["output_file"]
    if out_path.exists() and not force:
        log(f"[{shot['id']}] start image exists: {out_path}")
        return out_path

    prompt = (base / image_cfg["prompt_file"]).read_text(encoding="utf-8")
    if assets is not None:
        resolved = resolve_asset_bindings(shot, assets, reference_images, base)
        missing = [reference["path"] for reference in resolved.references
                   if not reference["path"].is_file()]
        if missing:
            die(f"reference image missing (generate it first): {missing[0]}")
        refs = [
            {"type": "image_url", "image_url": {
                "url": load_image_data_url(reference["path"]),
            }}
            for reference in resolved.references
        ]
        role_block = resolved.still_block
    else:
        refs, role_block = resolve_references(
            image_cfg.get("references", []), reference_images, base,
            append_roles=True)

    model = image_model or image_cfg.get("model", DEFAULT_IMAGE_MODEL)
    payload = {
        "model": model,
        "prompt": prompt + role_block,
        "aspect_ratio": image_cfg.get("aspect_ratio", "16:9"),
    }
    quality = image_cfg.get("quality")
    if quality or model == DEFAULT_IMAGE_MODEL:
        payload["quality"] = quality or DEFAULT_IMAGE_QUALITY
    if refs:
        payload["input_references"] = refs

    post_image(payload, api_key, out_path, f"{shot['id']} start image")
    return out_path


def effective_video_prompt(shot: dict, base: Path) -> str:
    """Return the authored prompt plus deterministic speech-delivery constraints."""
    video_cfg = shot["video"]
    prompt = (base / video_cfg["prompt_file"]).read_text(encoding="utf-8").strip()
    constraints = []
    for line in shot.get("dialogue", []):
        speaker = speech_speaker(line) or "Unknown speaker"
        delivery = speech_delivery(line)
        if delivery == "off_screen":
            constraints.append(
                f"- {speaker}: off-screen dialogue. Keep the speaker outside the frame; "
                "no visible character mouths or lip-syncs these words."
            )
        elif delivery == "voice_over":
            constraints.append(
                f"- {speaker}: voice-over narration. Do not depict the speaker talking; "
                "no visible character mouths or lip-syncs these words."
            )
    if not constraints:
        return prompt
    return prompt + "\n\nPost-production speech constraints:\n" + "\n".join(constraints)


def compose_video_prompt(shot: dict, base: Path, assets: dict | None = None) -> str:
    """Append bound asset identity and motion constraints to the video prompt."""
    prompt = effective_video_prompt(shot, base)
    if not assets or not shot.get("start_image", {}).get("assets"):
        return prompt
    bindings = shot["start_image"]["assets"]
    return prompt + _asset_continuity_block(bindings, assets, motion=True)


def video_prompt_path(shot: dict, base: Path,
                      assets: dict | None = None) -> Path:
    """Return the authored prompt or materialize its runtime-composed form."""
    video_cfg = shot["video"]
    source_path = base / video_cfg["prompt_file"]
    has_non_on_screen_speech = any(
        speech_delivery(line) != "on_screen"
        for line in shot.get("dialogue", [])
    )
    has_assets = bool(assets and shot.get("start_image", {}).get("assets"))
    if not has_non_on_screen_speech and not has_assets:
        return source_path
    output_path = base / video_cfg["output_file"]
    effective_path = output_path.with_suffix(".prompt.txt")
    effective_path.parent.mkdir(parents=True, exist_ok=True)
    effective_path.write_text(
        compose_video_prompt(shot, base, assets).rstrip() + "\n",
        encoding="utf-8",
    )
    return effective_path


def render_clip(shot: dict, base: Path, video_args: list[str], dry_run: bool,
                video_model: str | None = None, video_duration: int | None = None,
                video_resolution: str | None = None,
                video_aspect_ratio: str | None = None,
                video_input_mode: str | None = None,
                assets: dict | None = None,
                reference_images: dict | None = None) -> bool:
    """Invoke generate_video.py for one shot. Returns True on success.

    `video_model`, `video_duration`, `video_resolution` and
    `video_aspect_ratio` (optional) override the shot's video settings from
    the JSON. Parameters that are neither overridden nor present in the JSON
    are simply not sent, letting the model/API defaults apply — hardcoded
    fallbacks would break models with different supported ranges.
    """
    video_cfg = shot["video"]
    duration = video_duration if video_duration is not None \
        else video_cfg.get("duration")
    resolution = video_resolution if video_resolution is not None \
        else video_cfg.get("resolution")
    aspect_ratio = video_aspect_ratio if video_aspect_ratio is not None \
        else video_cfg.get("aspect_ratio")

    model = video_model or video_cfg.get("model", DEFAULT_VIDEO_MODEL)
    input_mode = video_input_mode or video_cfg.get("input_mode", "first_frame")
    if input_mode not in {"first_frame", "references", "reverse_frame_pair"}:
        raise VisualAssetError(
            f"shot {shot['id']} video input_mode must be 'first_frame', "
            f"'references', or 'reverse_frame_pair', not {input_mode!r}"
        )
    if input_mode == "references" and model not in VIDEO_INPUT_REFERENCE_MODELS:
        raise VisualAssetError(
            f"model {model!r} does not support video input_mode 'references'"
        )
    output_path = base / video_cfg["output_file"]
    generated_path = (
        output_path.with_name(f"{output_path.stem}.reverse-source{output_path.suffix}")
        if input_mode == "reverse_frame_pair" else output_path
    )
    command = [
        sys.executable, str(base / "generate_video.py"),
        "-o", str(generated_path),
        "-m", model,
    ]
    if input_mode == "first_frame":
        command += ["-i", str(base / video_cfg["start_image"])]
    elif input_mode == "reverse_frame_pair":
        end_image = video_cfg.get("end_image")
        if not isinstance(end_image, str) or not end_image:
            raise VisualAssetError(
                f"shot {shot['id']} reverse_frame_pair requires video.end_image"
            )
        command += [
            "-i", str(base / end_image),
            "--last-image", str(base / video_cfg["start_image"]),
        ]
    has_assets = bool(assets and shot.get("start_image", {}).get("assets"))
    command += ["--prompt-file", str(video_prompt_path(shot, base, assets))]
    if duration is not None:
        command += ["--duration", str(duration)]
    if resolution is not None:
        command += ["--resolution", resolution]
    if aspect_ratio is not None:
        command += ["--aspect-ratio", aspect_ratio]
    if not video_cfg.get("audio", True):
        command.append("--no-audio")
    if input_mode == "references":
        video_reference_specs = list(video_cfg.get("references", []))
        if has_assets:
            for binding in shot["start_image"]["assets"]:
                video_reference_specs.extend(
                    assets[binding["asset"]].get("references", [])
                )
        resolved_references = merge_input_references([
            {
                "path": base / video_cfg["start_image"],
                "role": "Storyboard start-image guidance.",
            },
            *_resolved_reference_specs(
                video_reference_specs, reference_images or {}, base
            ),
        ]
        )
        for reference in resolved_references:
            command += ["--reference-image", str(reference["path"])]
    command.extend(video_args)

    reverse_command = None
    temporary_output = output_path.with_name(
        f".{output_path.stem}.reversing{output_path.suffix}"
    )
    if input_mode == "reverse_frame_pair":
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        reverse_command = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-i", str(generated_path), "-map", "0:v:0", "-vf", "reverse",
            "-an", "-c:v", "libx264", "-preset", "slow", "-crf", "16",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(temporary_output),
        ]

    log(f"[{shot['id']}] rendering clip -> {video_cfg['output_file']}")
    if not dry_run:
        (base / video_cfg["output_file"]).parent.mkdir(parents=True, exist_ok=True)
    if dry_run:
        print(shlex.join(command))
        if reverse_command is not None:
            print(shlex.join(reverse_command))
        return True
    try:
        subprocess.run(command, check=True, stdin=subprocess.DEVNULL)
        if reverse_command is not None:
            subprocess.run(
                reverse_command, check=True, stdin=subprocess.DEVNULL
            )
            os.replace(temporary_output, output_path)
    except subprocess.CalledProcessError as exc:
        temporary_output.unlink(missing_ok=True)
        log(f"[{shot['id']}] ERROR: clip rendering failed with exit code "
            f"{exc.returncode}; the actual cause is printed above by "
            f"generate_video.py.")
        log(f"[{shot['id']}] command was: {shlex.join(command)}")
        log(f"[{shot['id']}] the clip was not generated — fix the cause above "
            f"and re-run this shot.")
        return False
    except FileNotFoundError as exc:
        temporary_output.unlink(missing_ok=True)
        log(f"[{shot['id']}] ERROR: cannot execute generate_video.py: {exc}")
        return False
    return True


def generate_managed_dialogue(storyboard: dict, base: Path,
                              storyboard_path: Path,
                              selected: set[str] | None,
                              force: bool = False):
    """Validate and synthesize one selected managed-voice batch."""
    validation = validate_storyboard_audio(
        storyboard,
        base,
        selected=selected,
        project_dir=storyboard_path.parent,
    )
    profile = raven_profile_for_storyboard(storyboard, selected)
    installation = load_raven_installation()
    voices_dir = storyboard_path.parent / "voices" / ".raven-cache"
    provider = PocketTtsRavenProvider(
        installation=installation,
        voices_dir=voices_dir,
        settings=profile,
    )
    if provider.base_url is None:
        voices = storyboard["project"]["voices"]
        for voice_key in validation.voice_keys:
            voice = voices[voice_key]
            provider.stage_voice(
                voice["voice_id"], (base / voice["reference_audio"]).resolve()
            )
    runtime = {
        "engine_revision": installation.raven_revision,
        "onnx_runtime_version": installation.onnx_runtime_version,
        "model_manifest_sha256": installation.model_manifest_sha256,
    }
    with provider:
        return generate_dialogue_audio(
            storyboard,
            base,
            provider,
            runtime=runtime,
            selected=selected,
            project_dir=storyboard_path.parent,
            force=force,
        )


def selected_managed_shots(storyboard: dict,
                           selected: set[str] | None) -> list[dict]:
    return [
        shot for shot in storyboard["shots"]
        if (not selected or shot["id"] in selected)
        and shot.get("audio", {}).get("mode") in {"postproduction", "conditioned"}
        and (
            shot.get("dialogue")
            or shot.get("audio", {}).get("ambience_file")
            or shot.get("audio", {}).get("sfx")
        )
    ]


def log_mix_plan(shot: dict, base: Path) -> None:
    audio = shot["audio"]
    log(f"[{shot['id']}] would build audio mix: {base / audio['mix_file']}")
    ambience = audio.get("ambience_file")
    if ambience:
        log(
            f"  ambience: {base / ambience}, "
            f"{float(audio.get('ambience_gain_db', 0)):g}dB"
        )
    for entry in audio.get("sfx", []):
        log(
            f"  SFX {entry['id']}: {base / entry['file']} at "
            f"{float(entry['start_seconds']):g}s, "
            f"{float(entry.get('gain_db', 0)):g}dB"
        )


def build_selected_mixes(shots: list[dict], base: Path,
                          force: bool = False) -> dict[str, Path]:
    mixes: dict[str, Path] = {}
    for shot in shots:
        result = (build_shot_mix(shot, base, force=True) if force
                  else build_shot_mix(shot, base))
        status = "reused" if result.reused else "built"
        log(f"[{shot['id']}] audio mix {status}: {result.output_path}")
        mixes[shot["id"]] = result.output_path
    return mixes


def mux_selected_shots(shots: list[dict], base: Path,
                       mixes: dict[str, Path], force: bool = False) -> None:
    for shot in shots:
        result = (mux_shot_video(shot, base, mixes[shot["id"]], force=True)
                  if force else mux_shot_video(shot, base, mixes[shot["id"]]))
        status = "reused" if result.reused else "built"
        log(f"[{shot['id']}] final clip {status}: {result.output_path}")


def main(argv: list[str] | None = None) -> None:
    script_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        description="Generate all shots of a storyboard (references, start "
                    "images, clips).")
    parser.add_argument("--storyboard", metavar="FILE",
                        default=str(script_dir / "storyboard.json"),
                        help="storyboard JSON (default: next to this script)")
    parser.add_argument("--base-dir", metavar="DIR",
                        help="base directory for storyboard-relative paths "
                             "(default: the grandparent of the storyboard "
                             "file, i.e. the repo root in the standard layout)")
    parser.add_argument("--shots", metavar="ID[,ID...]",
                        help="only process the given shot ids")
    parser.add_argument("--refs-only", action="store_true",
                        help="generate only the reference anchor images")
    parser.add_argument("--reference-id", metavar="ID",
                        help="with --refs-only, generate exactly one reference")
    parser.add_argument("--images-only", action="store_true",
                        help="generate anchors + start images, do not render clips")
    parser.add_argument("--force-images", action="store_true",
                        help="regenerate anchors and start images even if they exist")
    parser.add_argument("--api-key", metavar="KEY",
                        help="OpenRouter API key (default: $OPENROUTER_API_KEY)")
    parser.add_argument("--image-model", metavar="SLUG",
                        help="override the image model used for reference "
                             "anchors and start images (default: each entry's "
                             "'model' from storyboard.json)")
    parser.add_argument("--video-model", metavar="SLUG",
                        help="override the video model used for clips "
                             "(default: each shot's video 'model' from "
                             "storyboard.json)")
    parser.add_argument("--video-duration", type=int, metavar="SEC",
                        help="override the clip duration in seconds for all "
                             "rendered clips (must be supported by the model)")
    parser.add_argument("--video-resolution", metavar="RES",
                        help="override the clip resolution for all rendered "
                             "clips, e.g. 2K, 1080p (must be supported by "
                             "the model)")
    parser.add_argument("--video-aspect-ratio", metavar="RATIO",
                        help="override the clip aspect ratio for all rendered "
                             "clips, e.g. 16:9, 9:16 (must be supported by "
                             "the model)")
    parser.add_argument(
        "--video-input-mode",
        choices=("first_frame", "references", "reverse_frame_pair"),
        help="override the video input mode for rendered clips",
    )
    parser.add_argument("--play", action="store_true",
                        help="table read-through: print the storyboard shot "
                             "by shot (synopsis, dialogue and audio cues from "
                             "each shot's video prompt) for review, then exit; "
                             "nothing is generated and no API key is needed")
    parser.add_argument("--create-deck", action="store_true",
                        help="create an HTML production studio and shot review "
                            "deck in the storyboard project's deck/ directory, "
                            "then exit; no generated media or API key required")
    parser.add_argument("--review-deck", action="store_true",
                        help="serve an editable local audio review deck that can "
                             "save, remix, and refresh final shot videos")
    parser.add_argument("--review-port", type=int, default=8765, metavar="PORT",
                        help="localhost port for --review-deck (default: 8765)")
    parser.add_argument("--no-open-browser", action="store_true",
                        help="do not open the browser when starting --review-deck")
    parser.add_argument("--quiet", action="store_true",
                        help="suppress terminal progress output; errors and the "
                             "review-deck URL still appear (on stderr)")
    parser.add_argument("--validate-dialogue", action="store_true",
                        help="validate voice and dialogue configuration, local "
                             "files, prompt parity, timing, and output paths, "
                             "then exit; no API key or Raven runtime required")
    parser.add_argument("--validate-audio", action="store_true",
                        help="validate dialogue, ambience, SFX, timing, local "
                             "files, and output paths, then exit; no API key "
                             "or audio runtime required")
    parser.add_argument("--voices-only", action="store_true",
                        help="generate or reuse selected managed dialogue WAVs, "
                             "then exit; no OpenRouter API key required")
    parser.add_argument("--audio-only", action="store_true",
                        help="generate dialogue and exact-duration shot mixes, "
                             "then exit; no OpenRouter API key required")
    parser.add_argument("--clips-only", action="store_true",
                        help="render raw visual clips without generating or "
                             "mixing managed speech")
    parser.add_argument("--mix-audio", action="store_true",
                        help="build shot mixes and mux existing raw clips into "
                             "final clips; no OpenRouter API key required")
    parser.add_argument("--force-audio", action="store_true",
                        help="regenerate selected dialogue WAVs and rebuild "
                            "shot mixes even when fingerprints match")
    parser.add_argument("--generate-sound-candidates", metavar="REQUEST_ID",
                        help="generate one review-only sound candidate set "
                             "declared by the single shot selected with --shots")
    parser.add_argument("--generate-asset-candidate", metavar="ASSET_ID",
                        help="generate one review-only visual asset candidate")
    parser.add_argument("--asset-reference", metavar="REFERENCE_ID",
                        help="configured reference anchor used with "
                             "--generate-asset-candidate")
    parser.add_argument("--dry-run", action="store_true",
                        help="print what would be generated, submit nothing")
    parser.add_argument("--fail-fast", action="store_true",
                        help="stop processing further shots after the first "
                             "failure (default: keep going and summarise)")
    args = parser.parse_args(argv)
    import studio.shared as _studio_shared
    _studio_shared.QUIET = args.quiet

    api_key = args.api_key or os.environ.get("OPENROUTER_API_KEY")
    if not api_key and not args.dry_run and not args.play \
            and not args.create_deck \
            and not args.validate_dialogue \
            and not args.validate_audio \
            and not args.voices_only and not args.audio_only \
            and not args.mix_audio and not args.generate_sound_candidates:
        die("No API key found. Set the OPENROUTER_API_KEY environment variable "
            "or pass --api-key.")

    storyboard_path = Path(args.storyboard)
    if args.storyboard == str(script_dir / "storyboard.json") \
            and not storyboard_path.exists():
        # The script lives at the repository root while storyboard.json sits
        # in a project subdirectory (e.g. The-Repairman/): fall back to the
        # single project storyboard found one level below the script.
        candidates = sorted(p for p in script_dir.glob("*/storyboard.json")
                            if p.is_file())
        if len(candidates) == 1:
            storyboard_path = candidates[0]
            log(f"Using storyboard: {storyboard_path}")
        else:
            storyboard_path = script_dir / "storyboard.json"
    storyboard_path = storyboard_path.resolve()
    base = (Path(args.base_dir).resolve() if args.base_dir
            else storyboard_path.parent.parent)
    if not base.exists():
        die(f"base directory does not exist: {base}")

    storyboard = load_storyboard(storyboard_path)
    reference_images = storyboard.get("project", {}).get("reference_images", {})
    assets = storyboard.get("project", {}).get("assets", {})
    selected = set(args.shots.split(",")) if args.shots else None
    managed_shots = selected_managed_shots(storyboard, selected)

    if bool(args.generate_asset_candidate) != bool(args.asset_reference):
        die("--generate-asset-candidate and --asset-reference must be used together")
    if args.generate_asset_candidate:
        try:
            validate_visual_assets(storyboard, base, selected)
            candidate = generate_visual_asset_candidate(
                storyboard,
                args.generate_asset_candidate,
                args.asset_reference,
                api_key,
                base,
                image_model=args.image_model,
                project_dir=storyboard_path.parent,
            )
        except VisualAssetError as exc:
            die(f"visual asset candidate generation failed: {exc}")
        print(f"Visual asset candidate ready: {candidate}")
        return

    if args.generate_sound_candidates:
        if selected is None or len(selected) != 1:
            die("--generate-sound-candidates requires exactly one shot in --shots")
        shot_id = next(iter(selected))
        try:
            report = generate_sound_request(
                storyboard,
                shot_id,
                args.generate_sound_candidates,
                base=base,
                project_dir=storyboard_path.parent,
            )
        except SoundRequestError as exc:
            die(f"sound candidate generation failed: {exc}")
        print(f"Sound candidates ready: {report}")
        return
    if args.video_duration is not None and managed_shots and any(
            shot["video"].get("duration") != args.video_duration
            for shot in managed_shots):
        die("--video-duration cannot override managed-audio shot durations; "
            "update each shot duration so dialogue timing and mixes validate")

    if args.validate_audio or args.validate_dialogue:
        try:
            result = validate_storyboard_audio(
                storyboard,
                base,
                selected=selected,
                project_dir=storyboard_path.parent,
            )
            sound_request_count = validate_sound_requests(
                storyboard,
                base=base,
                project_dir=storyboard_path.parent,
                selected=selected,
            )
        except (StoryboardAudioError, SoundRequestError) as exc:
            label = "audio" if args.validate_audio else "dialogue"
            die(f"{label} validation failed:\n{exc}")
        line_label = "line" if result.dialogue_count == 1 else "lines"
        voice_label = "voice" if len(result.voice_keys) == 1 else "voices"
        label = "Audio" if args.validate_audio else "Dialogue"
        print(
            f"{label} validation passed: {result.dialogue_count} dialogue "
            f"{line_label}, {len(result.voice_keys)} {voice_label}, "
            f"{len(result.shot_ids)} shot(s), "
            f"{sound_request_count} sound request(s)."
        )
        return

    if args.voices_only:
        try:
            result = generate_managed_dialogue(
                storyboard, base, storyboard_path, selected, args.force_audio
            )
        except StoryboardAudioError as exc:
            die(f"dialogue generation failed:\n{exc}")
        print(
            f"Dialogue generation complete: {result.generated} generated, "
            f"{result.reused} reused."
        )
        return

    if args.audio_only or args.mix_audio:
        if not managed_shots:
            die("no selected postproduction or conditioned shots have audio inputs")
        try:
            validate_storyboard_audio(
                storyboard,
                base,
                selected=selected,
                project_dir=storyboard_path.parent,
            )
            if args.dry_run:
                for shot in managed_shots:
                    log_mix_plan(shot, base)
                    if args.mix_audio:
                        log(f"[{shot['id']}] would mux final clip: "
                            f"{base / shot['audio']['output_file']}")
                print("\nDry run: nothing was generated.", file=sys.stderr)
                return
            if args.audio_only and any(shot.get("dialogue") for shot in managed_shots):
                result = generate_managed_dialogue(
                    storyboard, base, storyboard_path, selected, args.force_audio
                )
                log(f"Dialogue generation complete: {result.generated} generated, "
                    f"{result.reused} reused.")
            mixes = build_selected_mixes(
                managed_shots, base, force=args.force_audio
            )
            if args.mix_audio:
                mux_selected_shots(managed_shots, base, mixes)
        except StoryboardAudioError as exc:
            die(f"audio pipeline failed:\n{exc}")
        return

    if args.image_model:
        log(f"Image model override: {args.image_model}")
    if args.video_model:
        log(f"Video model override: {args.video_model}")

    if args.play:
        play_storyboard(storyboard, base, selected)
        return

    if args.create_deck:
        create_deck(storyboard, base, storyboard_path.parent / "deck", selected)
        return

    if args.review_deck:
        if not 1 <= args.review_port <= 65535:
            die("--review-port must be between 1 and 65535")
        serve_review_deck(
            storyboard_path=storyboard_path,
            base=base,
            deck_dir=storyboard_path.parent / "deck",
            selected=selected,
            render_deck=create_deck,
            port=args.review_port,
            open_browser=not args.no_open_browser,
            api_key=api_key,
            quiet=args.quiet,
        )
        return

    try:
        validate_visual_assets(storyboard, base, selected)
    except VisualAssetError as exc:
        die(str(exc))

    mixes: dict[str, Path] = {}
    if managed_shots and not args.clips_only \
            and not args.refs_only and not args.images_only:
        try:
            if args.dry_run:
                validate_storyboard_audio(
                    storyboard, base, selected=selected,
                    project_dir=storyboard_path.parent,
                )
                for shot in managed_shots:
                    if shot.get("dialogue"):
                        log(f"[{shot['id']}] would generate dialogue")
                    log_mix_plan(shot, base)
            else:
                result = generate_managed_dialogue(
                    storyboard, base, storyboard_path, selected, args.force_audio
                )
                log(f"Dialogue generation complete: {result.generated} generated, "
                    f"{result.reused} reused.")
                mixes = build_selected_mixes(
                    managed_shots, base, force=args.force_audio
                )
        except StoryboardAudioError as exc:
            die(f"audio pipeline failed:\n{exc}")

    if args.clips_only:
        log("Clips-only run: using existing start images.")
    elif args.dry_run:
        for key, entry in reference_images.items():
            log(f"[ref:{key}] prompt: {base / entry['prompt_file']} -> "
                f"{base / entry['output_file']}")
    else:
        generate_reference_anchors(storyboard, api_key, base,
                                   force=args.force_images,
                                   image_model=args.image_model,
                                   reference_id=args.reference_id)
    if args.refs_only:
        return

    failed_shots: list[str] = []
    for shot in storyboard["shots"]:
        if selected and shot["id"] not in selected:
            continue
        if args.clips_only:
            start_image = base / shot["video"]["start_image"]
            if not args.dry_run and not start_image.is_file():
                failed_shots.append(shot["id"])
                log(f"[{shot['id']}] ERROR: start image does not exist: {start_image}")
                if args.fail_fast:
                    die(f"stopping after first failure (--fail-fast); failed "
                        f"shot: {failed_shots[0]}")
                continue
        elif args.dry_run:
            n_refs = len(shot["start_image"].get("references", []))
            bindings = shot["start_image"].get("assets", [])
            asset_refs = sum(
                len(assets[binding["asset"]].get("references", []))
                for binding in bindings
            )
            ready_asset_refs = 0
            for binding in bindings:
                for spec in assets[binding["asset"]].get("references", []):
                    if "ref" in spec:
                        path_value = reference_images[spec["ref"]].get("output_file")
                    else:
                        path_value = spec.get("image")
                    path = _asset_path(path_value, base, "asset dry-run reference")
                    if path is not None and path.is_file():
                        ready_asset_refs += 1
            log(f"[{shot['id']}] {shot['title']} (references: {n_refs}, "
                f"assets: {len(bindings)}, asset references ready: "
                f"{ready_asset_refs}/{asset_refs})")
            log(f"  image prompt: {base / shot['start_image']['prompt_file']}")
            log(f"  video prompt: {base / shot['video']['prompt_file']}")
        else:
            generate_start_image(shot, api_key, base, reference_images,
                                 force=args.force_images,
                                 image_model=args.image_model,
                                 assets=assets)
        if not args.images_only:
            rendered = render_clip(shot, base,
                               ["--dry-run"] if args.dry_run else [],
                               args.dry_run,
                               video_model=args.video_model,
                               video_duration=args.video_duration,
                               video_resolution=args.video_resolution,
                               video_aspect_ratio=args.video_aspect_ratio,
                               video_input_mode=args.video_input_mode,
                               assets=assets,
                               reference_images=reference_images)
            if not rendered:
                failed_shots.append(shot["id"])
                if args.fail_fast:
                    die(f"stopping after first failure (--fail-fast); failed "
                        f"shot: {failed_shots[0]}")
            elif not args.dry_run and not args.clips_only \
                    and shot["id"] in mixes:
                try:
                    mux_selected_shots([shot], base, mixes)
                except StoryboardAudioError as exc:
                    failed_shots.append(shot["id"])
                    log(f"[{shot['id']}] ERROR: final mux failed:\n{exc}")
                    if args.fail_fast:
                        die(f"stopping after first failure (--fail-fast); failed "
                            f"shot: {failed_shots[0]}")

    if args.images_only:
        print("Images-only run: clips were NOT rendered. Run again without "
              "--images-only to render the video clips.", file=sys.stderr)

    if args.dry_run:
        print("\nDry run: nothing was submitted.", file=sys.stderr)
    elif failed_shots:
        print(f"\n{len(failed_shots)} shot(s) failed: "
              f"{', '.join(failed_shots)}", file=sys.stderr)
        print("Other shots were still processed. Re-run with the same "
              "--shots list to retry only the failed ones (existing clips "
              "are kept).", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrupted by user.", file=sys.stderr)
        sys.exit(130)
