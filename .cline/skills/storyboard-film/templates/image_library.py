"""Image Library: ``project.images`` entries and validated mutations.

The library is the single store of stills a project owns. Entries are keyed
by a human-readable id and carry the file path (relative to the base
directory), aspect ratio, and an optional caption. No provenance: the
caption may record the prompt that produced an image, but nothing enforces
it.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any, Mapping

from studio.shared import atomic_write_bytes

IMAGE_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
MAX_IMAGE_BYTES = 16 * 1024 * 1024

IMAGE_DATA_TYPES = {
    "image/avif": (".avif", lambda value: len(value) >= 12 and value[4:8] == b"ftyp"
                   and value[8:12] in {b"avif", b"avis"}),
    "image/gif": (".gif", lambda value: value.startswith((b"GIF87a", b"GIF89a"))),
    "image/jpeg": (".jpg", lambda value: value.startswith(b"\xff\xd8\xff")),
    "image/png": (".png", lambda value: value.startswith(b"\x89PNG\r\n\x1a\n")),
    "image/webp": (".webp", lambda value: len(value) >= 12
                    and value.startswith(b"RIFF") and value[8:12] == b"WEBP"),
}

IMAGE_SUFFIXES = {".avif", ".gif", ".jpeg", ".jpg", ".png", ".webp"}


class ImageLibraryError(ValueError):
    pass


def _images(storyboard: Mapping[str, Any]) -> dict[str, Any]:
    project = storyboard.get("project", {})
    images = project.get("images", {}) if isinstance(project, dict) else {}
    return images if isinstance(images, dict) else {}


def get_entry(storyboard: Mapping[str, Any], image_id: str) -> dict[str, Any] | None:
    entry = _images(storyboard).get(image_id)
    return entry if isinstance(entry, dict) else None


def validate_id(image_id: object) -> str:
    if not isinstance(image_id, str) or not IMAGE_ID_PATTERN.fullmatch(image_id):
        raise ImageLibraryError(
            "image id must be lowercase letters, digits, or hyphens "
            "(1-80 characters, starting with a letter or digit)"
        )
    return image_id


def unique_id(storyboard: Mapping[str, Any], base_id: str) -> str:
    image_id = validate_id(base_id)
    taken = set(_images(storyboard))
    if image_id not in taken:
        return image_id
    index = 2
    while f"{image_id}-{index}" in taken:
        index += 1
    return f"{image_id}-{index}"


def add_entry(storyboard: Mapping[str, Any], *, image_id: str, file: str,
              aspect_ratio: str, caption: str | None = None) -> dict[str, Any]:
    image_id = validate_id(image_id)
    if not isinstance(file, str) or not file:
        raise ImageLibraryError("image entry requires a file path")
    if image_id in _images(storyboard):
        raise ImageLibraryError(f"image already exists: {image_id}")
    updated = copy.deepcopy(dict(storyboard))
    project = updated.setdefault("project", {})
    images = project.setdefault("images", {})
    if not isinstance(images, dict):
        raise ImageLibraryError("project.images must be an object")
    entry: dict[str, Any] = {"file": file, "aspect_ratio": aspect_ratio}
    if caption:
        entry["caption"] = caption
    images[image_id] = entry
    return updated


def delete_entry(storyboard: Mapping[str, Any], image_id: str) -> dict[str, Any]:
    image_id = validate_id(image_id)
    if get_entry(storyboard, image_id) is None:
        raise ImageLibraryError(f"unknown image: {image_id}")
    updated = copy.deepcopy(dict(storyboard))
    del updated["project"]["images"][image_id]
    return updated


def default_images_root(storyboard: Mapping[str, Any], base: Path,
                        project_dir: Path) -> Path:
    """Directory new image files are written to: <project dir>/images."""
    images_root = Path(project_dir) / "images"
    images_root.mkdir(parents=True, exist_ok=True)
    return images_root


def register_upload(storyboard: Mapping[str, Any], base: Path,
                    project_dir: Path, *, image_id: str, image_bytes: bytes,
                    suffix: str, caption: str | None,
                    aspect_ratio: str) -> tuple[dict[str, Any], Path]:
    image_id = unique_id(storyboard, image_id)
    images_root = default_images_root(storyboard, base, project_dir)
    path = images_root / f"{image_id}{suffix.lower()}"
    if path.exists():
        raise ImageLibraryError(f"image file already exists: {path}")
    atomic_write_bytes(path, image_bytes)
    updated = add_entry(storyboard, image_id=image_id,
                        file=path.resolve().relative_to(base.resolve()).as_posix(),
                        aspect_ratio=aspect_ratio, caption=caption)
    return updated, path


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    slug = re.sub(r"-+", "-", slug)[:40].strip("-")
    return slug or "image"


def used_by(storyboard: Mapping[str, Any], file: str) -> list[str]:
    """Non-blocking usage hints: shots and assets referencing this file."""
    users: list[str] = []
    normalized = file.replace("\\", "/")
    for shot in storyboard.get("shots", []) or []:
        if not isinstance(shot, dict):
            continue
        start_image = shot.get("start_image", {})
        video = shot.get("video", {})
        candidates = {
            start_image.get("output_file") if isinstance(start_image, dict) else None,
            video.get("start_image") if isinstance(video, dict) else None,
            video.get("end_image") if isinstance(video, dict) else None,
        }
        if any(value == normalized for value in candidates if isinstance(value, str)):
            users.append(str(shot.get("id", "?")))
    assets = storyboard.get("project", {}).get("assets", {})
    if isinstance(assets, dict):
        for asset_id, asset in assets.items():
            if isinstance(asset, dict) and isinstance(asset.get("images"), list) \
                    and normalized in asset["images"]:
                users.append(f"asset:{asset_id}")
    return sorted(set(users))


def generation_allowlist(storyboard: Mapping[str, Any], base: Path,
                         project_dir: Path) -> dict[str, Path]:
    """Every registered image path usable as source/identity reference."""
    base = base.resolve()
    allowed: dict[str, Path] = {}
    for entry in _images(storyboard).values():
        if isinstance(entry, dict) and isinstance(entry.get("file"), str):
            path = (base / entry["file"]).resolve()
            if path.is_file():
                allowed[path.relative_to(base).as_posix()] = path
    references = storyboard.get("project", {}).get("reference_images", {})
    if isinstance(references, dict):
        for reference in references.values():
            if isinstance(reference, dict) and isinstance(reference.get("output_file"), str):
                path = (base / reference["output_file"]).resolve()
                if path.is_file():
                    allowed[path.relative_to(base).as_posix()] = path
    from reference_motion import list_reference_versions
    refs = storyboard.get("project", {}).get("reference_images", {})
    if isinstance(refs, dict):
        for reference_id in refs:
            for version in list_reference_versions(project_dir, str(reference_id)):
                allowed[version.relative_to(base).as_posix()] = version
    assets = storyboard.get("project", {}).get("assets", {})
    if isinstance(assets, dict):
        for asset in assets.values():
            if not isinstance(asset, dict):
                continue
            images = asset.get("images") if isinstance(asset.get("images"), list) else []
            for value in images:
                if isinstance(value, str):
                    path = (base / value).resolve()
                    if path.is_file():
                        allowed[path.relative_to(base).as_posix()] = path
            specs = asset.get("references", []) \
                if isinstance(asset.get("references"), list) else []
            for spec in specs:
                if not isinstance(spec, dict):
                    continue
                value = None
                if isinstance(spec.get("ref"), str) and isinstance(refs, dict):
                    reference = refs.get(spec["ref"])
                    if isinstance(reference, dict) and isinstance(reference.get("output_file"), str):
                        value = reference["output_file"]
                elif isinstance(spec.get("image"), str):
                    value = spec["image"]
                if value:
                    path = (base / value).resolve()
                    if path.is_file():
                        allowed[path.relative_to(base).as_posix()] = path
    return allowed


def decode_image_data(value: object) -> tuple[bytes, str]:
    """Decode a data-URL upload; returns (bytes, suffix)."""
    import base64
    import binascii
    if not isinstance(value, str):
        raise ImageLibraryError("image data must be a string")
    match = re.fullmatch(r"data:([^;,]+);base64,([A-Za-z0-9+/=]+)", value)
    if match is None or match.group(1) not in IMAGE_DATA_TYPES:
        raise ImageLibraryError("image must be PNG, JPEG, WebP, GIF, or AVIF")
    try:
        image_bytes = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ImageLibraryError("image data is invalid") from exc
    if not image_bytes or len(image_bytes) > MAX_IMAGE_BYTES:
        raise ImageLibraryError("image must be between 1 byte and 16 MB")
    suffix, signature_matches = IMAGE_DATA_TYPES[match.group(1)]
    if not signature_matches(image_bytes):
        raise ImageLibraryError("image data does not match its media type")
    return image_bytes, suffix

