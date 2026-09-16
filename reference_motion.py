"""Reference-image camera exploration candidates and versioned frames."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping


REFERENCE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
MOTION_FILE_PATTERN = re.compile(
    r"motion-[0-9]{8}T[0-9]{6}Z(?:-[0-9a-f]{8})?\.mp4"
)
VERSION_FILE_PATTERN = re.compile(
    r"frame-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\.png"
)


class ReferenceMotionError(ValueError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _reference_id(value: str) -> str:
    if not isinstance(value, str) or not REFERENCE_ID_PATTERN.fullmatch(value):
        raise ReferenceMotionError("reference ID is invalid")
    return value


def motion_directory(project_dir: Path, reference_id: str) -> Path:
    return project_dir.resolve() / "images" / "candidates" / "references" / \
        _reference_id(reference_id) / "motion"


def version_directory(project_dir: Path, reference_id: str) -> Path:
    return project_dir.resolve() / "images" / "versions" / "references" / \
        _reference_id(reference_id)


def list_motion_candidates(project_dir: Path, reference_id: str) -> list[Path]:
    directory = motion_directory(project_dir, reference_id)
    return sorted(
        (path.resolve() for path in directory.glob("motion-*.mp4")
         if MOTION_FILE_PATTERN.fullmatch(path.name)),
        reverse=True,
    ) if directory.is_dir() else []


def list_reference_versions(project_dir: Path, reference_id: str) -> list[Path]:
    directory = version_directory(project_dir, reference_id)
    return sorted(
        (path.resolve() for path in directory.glob("frame-*.png")
         if VERSION_FILE_PATTERN.fullmatch(path.name)),
        reverse=True,
    ) if directory.is_dir() else []


def resolve_reference_source(storyboard: Mapping[str, Any], reference_id: str,
                             source_image: str | None, base: Path,
                             project_dir: Path) -> Path:
    reference_id = _reference_id(reference_id)
    references = storyboard.get("project", {}).get("reference_images", {})
    reference = references.get(reference_id) if isinstance(references, dict) else None
    output_file = reference.get("output_file") if isinstance(reference, dict) else None
    if not isinstance(output_file, str) or not output_file:
        raise ReferenceMotionError(f"unknown reference: {reference_id}")
    canonical = (base / output_file).resolve()
    allowed = {canonical, *list_reference_versions(project_dir, reference_id)}
    source = canonical if source_image is None else (base / source_image).resolve()
    if source not in allowed or not source.is_file():
        raise ReferenceMotionError("reference motion source is invalid")
    return source


def reference_motion_command(*, python: str, generator: Path, source: Path,
                             prompt: str, output: Path) -> list[str]:
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 8_000:
        raise ReferenceMotionError(
            "motion prompt must contain 1 to 8000 characters"
        )
    return [
        python, str(generator), "--image", str(source),
        "--prompt", prompt.strip(), "--output", str(output),
        "--model", "minimax/hailuo-3", "--duration", "5",
        "--resolution", "2K", "--aspect-ratio", "16:9", "--no-audio",
    ]


def reference_version_image_command(*, python: str, generator: Path,
                                    source: Path, references: list[Path],
                                    prompt: str, output: Path, model: str,
                                    aspect_ratio: str) -> list[str]:
    if not isinstance(prompt, str) or not prompt.strip() \
            or len(prompt) > 20_000:
        raise ReferenceMotionError(
            "reference image prompt must contain 1 to 20000 characters"
        )
    if aspect_ratio not in ("16:9", "3:4", "4:3", "1:1", "9:16"):
        raise ReferenceMotionError("reference image aspect ratio is unsupported")
    if not references:
        raise ReferenceMotionError(
            "reference image generation requires at least one input image"
        )
    command = [python, str(generator), "-i", str(source)]
    for reference in references:
        command += ["-i", str(reference)]
    command += [
        "-p", prompt.strip(), "-o", str(output),
        "-m", model, "--aspect-ratio", aspect_ratio,
    ]
    return command


def new_generated_version_candidate(project_dir: Path, reference_id: str) -> Path:
    directory = version_directory(project_dir, reference_id)
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f".generated-{secrets.token_hex(8)}.png"


def save_generated_reference_version(*, project_dir: Path, reference_id: str,
                                     candidate: Path, source: Path,
                                     references: list[Path], prompt: str,
                                     model: str, aspect_ratio: str) -> tuple[Path, Path]:
    reference_id = _reference_id(reference_id)
    if not candidate.is_file():
        raise ReferenceMotionError("generated reference image does not exist")
    digest = sha256_file(candidate)
    versions = version_directory(project_dir, reference_id)
    versions.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = versions / f"frame-{stamp}-{digest[:12]}.png"
    os.replace(candidate, target)
    project_dir = project_dir.resolve()
    sidecar = target.with_suffix(".png.json")
    sidecar.write_text(json.dumps({
        "schema_version": 1,
        "reference_id": reference_id,
        "asset": target.relative_to(project_dir).as_posix(),
        "asset_sha256": digest,
        "source_image": source.relative_to(project_dir).as_posix(),
        "source_image_sha256": sha256_file(source),
        "reference_images": [
            os.path.relpath(path, project_dir).replace(os.sep, "/")
            for path in references
        ],
        "generation_prompt": prompt.strip(),
        "model": model,
        "aspect_ratio": aspect_ratio,
        "usage": "Versioned AI-generated reference view; not geometric ground truth.",
    }, indent=2) + "\n", encoding="utf-8")
    return target, sidecar


def new_motion_output(project_dir: Path, reference_id: str) -> Path:
    directory = motion_directory(project_dir, reference_id)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return directory / f"motion-{stamp}-{secrets.token_hex(4)}.mp4"


def extract_reference_frame(*, project_dir: Path, reference_id: str,
                            motion_file: str, timestamp: float) -> tuple[Path, Path]:
    reference_id = _reference_id(reference_id)
    if not isinstance(motion_file, str) or not MOTION_FILE_PATTERN.fullmatch(motion_file):
        raise ReferenceMotionError("motion candidate filename is invalid")
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)) \
            or not 0 <= float(timestamp) <= 86_400:
        raise ReferenceMotionError("frame timestamp is invalid")
    source = (motion_directory(project_dir, reference_id) / motion_file).resolve()
    if not source.is_file():
        raise ReferenceMotionError("motion candidate does not exist")
    project_dir = project_dir.resolve()
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise ReferenceMotionError("ffmpeg is required to extract a reference frame")
    versions = version_directory(project_dir, reference_id)
    versions.mkdir(parents=True, exist_ok=True)
    for stale in versions.glob(".frame-*.png"):
        stale.unlink(missing_ok=True)
    temporary = versions / f".frame-{secrets.token_hex(8)}.png"
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-ss", f"{float(timestamp):.6f}", "-i", str(source),
        "-map", "0:v:0", "-frames:v", "1", str(temporary),
    ]
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, check=False,
        )
        if result.returncode != 0 or not temporary.is_file():
            detail = result.stdout.strip() or "FFmpeg produced no image"
            raise ReferenceMotionError(f"could not extract reference frame: {detail}")
        digest = sha256_file(temporary)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target = versions / f"frame-{stamp}-{digest[:12]}.png"
        os.replace(temporary, target)
        sidecar = target.with_suffix(".png.json")
        sidecar.write_text(json.dumps({
            "schema_version": 1,
            "reference_id": reference_id,
            "asset": target.relative_to(project_dir).as_posix(),
            "asset_sha256": digest,
            "source_video": source.relative_to(project_dir).as_posix(),
            "source_video_sha256": sha256_file(source),
            "source_frame_timestamp_seconds": float(timestamp),
            "usage": "Versioned AI-inferred reference view; not geometric ground truth.",
        }, indent=2) + "\n", encoding="utf-8")
        return target, sidecar
    finally:
        temporary.unlink(missing_ok=True)