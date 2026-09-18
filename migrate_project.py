"""Storyboard v1 -> v2 migrator.

Converts a legacy project in place (with a ``storyboard.v1.json`` backup):
``project.reference_images`` entries are copied into ``project.images`` (the
Image Library), ``project.models`` defaults are filled in, and
``project.schema_version`` is set to 2. Legacy keys are retained until the
Phase 4 cutover so the CLI pipeline keeps working. The migration is
idempotent: a v2 marker short-circuits it.

Usage:
    python3 migrate_project.py --storyboard <project>/storyboard.json
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2
DEFAULT_MODELS = {
    "image": "openai/gpt-image-2",
    "video": "minimax/hailuo-3",
    "assist": "z-ai/glm-5.3-flash",
}


def migrate_data(storyboard: dict, project_dir: Path) -> dict:
    """Return the migrated storyboard dict (does not touch disk)."""
    if not isinstance(storyboard, dict):
        raise ValueError("storyboard must be a JSON object")
    project = storyboard.setdefault("project", {})
    if not isinstance(project, dict):
        raise ValueError("storyboard.project must be an object")
    if project.get("schema_version") == SCHEMA_VERSION:
        # Already stamped v2: still normalize asset shapes so projects
        # migrated by earlier migrator revisions self-heal.
        images = project.get("images") \
            if isinstance(project.get("images"), dict) else {}
        _migrate_assets(project, images)
        return storyboard

    images = project.get("images")
    if not isinstance(images, dict):
        images = {}
        project["images"] = images

    references = project.get("reference_images")
    if isinstance(references, dict):
        for reference_id, reference in references.items():
            if not isinstance(reference, dict) or reference_id in images:
                continue
            output_file = reference.get("output_file")
            if not isinstance(output_file, str) or not output_file:
                continue
            entry = {
                "file": output_file,
                "aspect_ratio": reference.get("aspect_ratio", "16:9"),
            }
            prompt_file = reference.get("prompt_file")
            if isinstance(prompt_file, str) and prompt_file:
                prompt_path = Path(project_dir) / prompt_file
                if prompt_path.is_file():
                    for line in prompt_path.read_text(
                            encoding="utf-8").splitlines():
                        if line.strip():
                            entry["caption"] = line.strip()[:200]
                            break
            images[str(reference_id)] = entry

    models = project.get("models")
    if not isinstance(models, dict):
        models = {}
        project["models"] = models
    for key, value in DEFAULT_MODELS.items():
        models.setdefault(key, value)

    _migrate_assets(project, images)

    project["schema_version"] = SCHEMA_VERSION
    return storyboard


def _migrate_assets(project: dict, images: dict) -> None:
    """Convert legacy characters, voices and visual assets to v2 assets."""
    legacy_assets = project.get("assets") \
        if isinstance(project.get("assets"), dict) else {}
    references = project.get("reference_images") \
        if isinstance(project.get("reference_images"), dict) else {}
    voices = project.get("voices") \
        if isinstance(project.get("voices"), dict) else {}
    characters = project.get("characters") \
        if isinstance(project.get("characters"), dict) else {}

    v2_assets: dict[str, dict] = {}
    for asset_id, asset in legacy_assets.items():
        if isinstance(asset, dict) and "kind" in asset:
            v2_assets[asset_id] = asset  # already v2
            continue
        if not isinstance(asset, dict):
            continue
        kind = "character" if asset.get("type") == "character" else "item"
        v2: dict[str, Any] = {
            "kind": kind,
            "description": asset.get("description", ""),
            "images": [],
        }
        # Legacy fields are carried over so the read-only legacy Studio
        # panels keep rendering until the Phase 4 cutover.
        for legacy_key in ("type", "name", "constraints",
                           "motion_constraints", "references"):
            if legacy_key in asset:
                v2[legacy_key] = asset[legacy_key]
        if isinstance(asset.get("name"), str) and asset["name"]:
            v2["name"] = asset["name"]
        specs = asset.get("references") if isinstance(asset.get("references"), list) else []
        for spec in specs:
            if not isinstance(spec, dict):
                continue
            if isinstance(spec.get("ref"), str):
                reference = references.get(spec["ref"])
                if isinstance(reference, dict) \
                        and isinstance(reference.get("output_file"), str):
                    if reference["output_file"] not in v2["images"]:
                        v2["images"].append(reference["output_file"])
            elif isinstance(spec.get("image"), str):
                if spec["image"] not in v2["images"]:
                    v2["images"].append(spec["image"])
        v2_assets[asset_id] = v2

    # Legacy project.characters (id -> description string or dict) become
    # v2 character assets keyed by their existing ids.
    for character_id, character in characters.items():
        key = str(character_id)
        if key in v2_assets:
            continue
        if isinstance(character, str):
            description, name = character, ""
        elif isinstance(character, dict):
            description = character.get("description", "")
            name = character.get("name", "") \
                if isinstance(character.get("name"), str) else ""
        else:
            continue
        v2 = {"kind": "character", "description": description, "images": []}
        if name:
            v2["name"] = name
        v2_assets[key] = v2

    for voice_id, voice in voices.items():
        if not isinstance(voice, dict):
            continue
        key = str(voice_id)
        target = _find_voice_target(
            v2_assets, key,
            str(voice.get("reference_audio", "")))
        if target is None:
            target = v2_assets.setdefault(
                key, {"kind": "character", "description": "", "images": []})
            target["kind"] = "character"
        elif "kind" not in target:
            target["kind"] = "character"
        target["voice"] = {
            "provider": voice.get("provider", "pocket_tts_raven"),
            "reference_audio": voice.get("reference_audio", ""),
            "settings": voice.get("settings", {})
            if isinstance(voice.get("settings"), dict) else {},
        }
        entry = images.get(key)
        if isinstance(entry, dict) and isinstance(entry.get("file"), str) \
                and entry["file"] not in target["images"]:
            target["images"].append(entry["file"])

    project["assets"] = v2_assets


def _find_voice_target(assets: dict[str, dict], voice_id: str,
                       reference_audio: str = "") -> dict | None:
    """Find the v2 asset a legacy voice belongs to.

    Preference order: an exact id match that is voiceless or already
    carries this same voice; a long-form character id whose prefix is the
    voice id (``jason`` -> ``jason_dinalt``) that is voiceless or already
    carries this same voice; character-kind matches win over items.
    Re-merging the same voice is a no-op, which keeps the migration
    idempotent.
    """
    exact = assets.get(voice_id)
    if isinstance(exact, dict) and ("voice" not in exact
            or exact.get("voice", {}).get("reference_audio") == reference_audio):
        return exact
    candidates: list[tuple[int, dict]] = []
    for asset_id, asset in assets.items():
        if not (asset_id.startswith(voice_id + "_")
                or asset_id.startswith(voice_id + "-")):
            continue
        if not isinstance(asset, dict):
            continue
        voice = asset.get("voice")
        if isinstance(voice, dict):
            if reference_audio and \
                    voice.get("reference_audio") == reference_audio:
                candidates.append((1, asset))
        else:
            candidates.append((0 if asset.get("kind") == "character" else 2,
                               asset))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]



def ensure_migrated(storyboard: dict, project_dir: Path) -> dict:
    """Migrate the on-disk project (with backup) and return the v2 dict."""
    project_dir = Path(project_dir)
    project = storyboard.get("project", {}) \
        if isinstance(storyboard, dict) else {}
    if isinstance(project, dict) and project.get("schema_version") == SCHEMA_VERSION:
        return _renormalize(storyboard, project_dir)
    storyboard_path = project_dir / "storyboard.json"
    if not storyboard_path.is_file():
        return migrate_data(copy.deepcopy(storyboard), project_dir)
    backup = project_dir / "storyboard.v1.json"
    if not backup.exists():
        backup.write_bytes(storyboard_path.read_bytes())
    migrated = migrate_data(copy.deepcopy(storyboard), project_dir)
    _write_storyboard(storyboard_path, migrated)
    return migrated


def _renormalize(storyboard: dict, project_dir: Path) -> dict:
    """Normalize asset shapes in an already-v2 project, writing back changes.

    Projects migrated by earlier migrator revisions may still carry legacy
    asset shapes; re-running the asset migration is idempotent, so apply it
    and persist only when it actually changes something.
    """
    project = storyboard["project"]
    images = project.get("images") \
        if isinstance(project.get("images"), dict) else {}
    before = copy.deepcopy(project.get("assets"))
    _migrate_assets(project, images)
    if project.get("assets") == before:
        return storyboard
    storyboard_path = project_dir / "storyboard.json"
    if not storyboard_path.is_file():
        return storyboard
    try:
        on_disk = json.loads(storyboard_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return storyboard
    if on_disk.get("project", {}).get("assets") == project.get("assets"):
        return storyboard
    _write_storyboard(storyboard_path, storyboard)
    return storyboard


def _write_storyboard(storyboard_path: Path, storyboard: dict) -> None:
    temporary = storyboard_path.with_name(storyboard_path.name + ".part")
    try:
        temporary.write_text(
            json.dumps(storyboard, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        import os
        os.replace(temporary, storyboard_path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Migrate a storyboard project to schema v2 "
                    "(creates storyboard.v1.json backup).")
    parser.add_argument("--storyboard", required=True, metavar="FILE")
    args = parser.parse_args(argv)
    storyboard_path = Path(args.storyboard).resolve()
    storyboard = json.loads(storyboard_path.read_text(encoding="utf-8"))
    if storyboard.get("project", {}).get("schema_version") == SCHEMA_VERSION:
        print(f"Already migrated: {storyboard_path}")
        return 0
    migrated = ensure_migrated(storyboard, storyboard_path.parent)
    image_count = len(migrated.get("project", {}).get("images", {}))
    print(f"Migration complete: {storyboard_path} "
          f"({image_count} image library entries, "
          f"backup at {storyboard_path.parent / 'storyboard.v1.json'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
