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

    project["schema_version"] = SCHEMA_VERSION
    return storyboard


def ensure_migrated(storyboard: dict, project_dir: Path) -> dict:
    """Migrate the on-disk project (with backup) and return the v2 dict."""
    project_dir = Path(project_dir)
    project = storyboard.get("project", {}) \
        if isinstance(storyboard, dict) else {}
    if isinstance(project, dict) and project.get("schema_version") == SCHEMA_VERSION:
        return storyboard
    storyboard_path = project_dir / "storyboard.json"
    if not storyboard_path.is_file():
        return migrate_data(copy.deepcopy(storyboard), project_dir)
    backup = project_dir / "storyboard.v1.json"
    if not backup.exists():
        backup.write_bytes(storyboard_path.read_bytes())
    migrated = migrate_data(copy.deepcopy(storyboard), project_dir)
    temporary = storyboard_path.with_name(storyboard_path.name + ".part")
    try:
        temporary.write_text(
            json.dumps(migrated, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        import os
        os.replace(temporary, storyboard_path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return migrated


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
