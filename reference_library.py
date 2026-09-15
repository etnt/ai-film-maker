"""Validated mutations for the storyboard reference-image library."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Mapping

from reference_motion import REFERENCE_ID_PATTERN


REFERENCE_ASPECT_RATIOS = ("16:9", "3:4", "4:3", "1:1", "9:16")
DEFAULT_REFERENCE_MODEL = "openai/gpt-image-2"
REFERENCE_IMAGE_SUFFIXES = (".avif", ".gif", ".jpeg", ".jpg", ".png", ".webp")


class ReferenceLibraryError(ValueError):
    pass


def _reference_id(value: object) -> str:
    if not isinstance(value, str) or not REFERENCE_ID_PATTERN.fullmatch(value):
        raise ReferenceLibraryError(
            "reference ID must use only letters, numbers, underscores, and hyphens"
        )
    return value


def reference_usages(storyboard: Mapping[str, Any], reference_id: str) -> list[str]:
    reference_id = _reference_id(reference_id)
    usages: list[str] = []

    def visit(value: object, location: str) -> None:
        if isinstance(value, dict):
            if value.get("ref") == reference_id:
                usages.append(location)
            for key, child in value.items():
                visit(child, f"{location}.{key}")
        elif isinstance(value, list):
            for index, child in enumerate(value):
                visit(child, f"{location}[{index}]")

    project = storyboard.get("project", {})
    references = project.get("reference_images", {}) \
        if isinstance(project, Mapping) else {}
    for other_id, reference in references.items() \
            if isinstance(references, Mapping) else ():
        if other_id != reference_id:
            visit(reference, f"reference {other_id}")
    visit(project.get("assets", {}) if isinstance(project, Mapping) else {}, "assets")
    visit(storyboard.get("shots", []), "shots")
    return sorted(set(usages))


def add_reference(storyboard: Mapping[str, Any], *, reference_id: object,
                  prompt: object, aspect_ratio: object, base: Path,
                  project_dir: Path) -> tuple[dict[str, Any], Path]:
    reference_id = _reference_id(reference_id)
    if not isinstance(prompt, str) or not prompt.strip() \
            or "\x00" in prompt or len(prompt) > 20_000:
        raise ReferenceLibraryError(
            "reference prompt must contain 1 to 20000 characters"
        )
    if aspect_ratio not in REFERENCE_ASPECT_RATIOS:
        raise ReferenceLibraryError("reference aspect ratio is unsupported")
    base = base.resolve()
    project_dir = project_dir.resolve()
    try:
        project_prefix = project_dir.relative_to(base)
    except ValueError as exc:
        raise ReferenceLibraryError("project directory must be inside the base directory") from exc
    updated = copy.deepcopy(dict(storyboard))
    project = updated.setdefault("project", {})
    references = project.setdefault("reference_images", {})
    if not isinstance(references, dict):
        raise ReferenceLibraryError("project reference_images must be an object")
    if reference_id in references:
        raise ReferenceLibraryError(f"reference already exists: {reference_id}")
    prompt_path = project_dir / "prompts" / f"ref-{reference_id}.txt"
    output_path = project_dir / "images" / f"ref-{reference_id}.png"
    if prompt_path.exists() or output_path.exists():
        raise ReferenceLibraryError(
            "reference files already exist; choose another reference ID"
        )
    references[reference_id] = {
        "prompt_file": (project_prefix / "prompts" / f"ref-{reference_id}.txt").as_posix(),
        "output_file": (project_prefix / "images" / f"ref-{reference_id}.png").as_posix(),
        "model": DEFAULT_REFERENCE_MODEL,
        "aspect_ratio": aspect_ratio,
    }
    return updated, prompt_path


def add_reference_image(storyboard: Mapping[str, Any], *, reference_id: object,
                        aspect_ratio: object, image_suffix: object, base: Path,
                        project_dir: Path) -> tuple[dict[str, Any], Path]:
    reference_id = _reference_id(reference_id)
    if aspect_ratio not in REFERENCE_ASPECT_RATIOS:
        raise ReferenceLibraryError("reference aspect ratio is unsupported")
    if not isinstance(image_suffix, str) \
            or image_suffix.lower() not in REFERENCE_IMAGE_SUFFIXES:
        raise ReferenceLibraryError("reference image type is unsupported")
    base = base.resolve()
    project_dir = project_dir.resolve()
    try:
        project_prefix = project_dir.relative_to(base)
    except ValueError as exc:
        raise ReferenceLibraryError(
            "project directory must be inside the base directory"
        ) from exc
    updated = copy.deepcopy(dict(storyboard))
    project = updated.setdefault("project", {})
    references = project.setdefault("reference_images", {})
    if not isinstance(references, dict):
        raise ReferenceLibraryError("project reference_images must be an object")
    if reference_id in references:
        raise ReferenceLibraryError(f"reference already exists: {reference_id}")
    output_path = project_dir / "images" / f"ref-{reference_id}{image_suffix.lower()}"
    if output_path.exists():
        raise ReferenceLibraryError(
            "reference file already exists; choose another reference ID"
        )
    references[reference_id] = {
        "output_file": output_path.relative_to(base).as_posix(),
        "aspect_ratio": aspect_ratio,
        "source": "uploaded",
    }
    return updated, output_path


def remove_reference(storyboard: Mapping[str, Any],
                     reference_id: object) -> dict[str, Any]:
    reference_id = _reference_id(reference_id)
    updated = copy.deepcopy(dict(storyboard))
    project = updated.get("project", {})
    references = project.get("reference_images", {}) \
        if isinstance(project, dict) else {}
    if not isinstance(references, dict) or reference_id not in references:
        raise ReferenceLibraryError(f"unknown reference: {reference_id}")
    usages = reference_usages(updated, reference_id)
    if usages:
        raise ReferenceLibraryError(
            f"reference '{reference_id}' is still used by " + ", ".join(usages)
        )
    del references[reference_id]
    return updated