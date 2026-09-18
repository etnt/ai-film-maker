"""Camera-move exploration and frame extraction over Image Library entries.

Ported from ``reference_motion.py`` with the provenance machinery removed:
motion clips are scratch artifacts under ``images/motion/<image-id>/`` and
extracted frames land directly in the Image Library.
"""

from __future__ import annotations

import re
import secrets
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

MOTION_FILE_PATTERN = re.compile(
    r"motion-[0-9]{8}T[0-9]{6}Z(?:-[0-9a-f]{8})?\.mp4"
)


class MotionError(ValueError):
    pass


def motion_directory(project_dir: Path, image_id: str) -> Path:
    return Path(project_dir).resolve() / "images" / "motion" / _id(image_id)


def _id(image_id: str) -> str:
    if not isinstance(image_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", image_id):
        raise MotionError("image id is invalid")
    return image_id


def list_motion_clips(project_dir: Path, image_id: str) -> list[Path]:
    directory = motion_directory(project_dir, image_id)
    return sorted(
        (path.resolve() for path in directory.glob("motion-*.mp4")
         if MOTION_FILE_PATTERN.fullmatch(path.name)),
        reverse=True,
    ) if directory.is_dir() else []


def new_motion_clip(project_dir: Path, image_id: str) -> Path:
    directory = motion_directory(project_dir, image_id)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return directory / f"motion-{stamp}-{secrets.token_hex(4)}.mp4"


def motion_command(*, python: str, generator: Path, source: Path,
                   prompt: str, output: Path,
                   aspect_ratio: str = "16:9") -> list[str]:
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 8_000:
        raise MotionError("motion prompt must contain 1 to 8000 characters")
    return [
        python, str(generator), "--image", str(source),
        "--prompt", prompt.strip(), "--output", str(output),
        "--model", "minimax/hailuo-3", "--duration", "5",
        "--resolution", "2K", "--aspect-ratio", aspect_ratio, "--no-audio",
    ]


def clear_scratch(project_dir: Path, image_id: str) -> int:
    """Delete all scratch motion clips for one image; returns count removed."""
    directory = motion_directory(project_dir, image_id)
    removed = 0
    if directory.is_dir():
        for clip in directory.glob("motion-*.mp4"):
            clip.unlink(missing_ok=True)
            removed += 1
    return removed


def extract_frame(*, project_dir: Path, image_id: str, motion_file: str,
                  timestamp: float, target: Path) -> Path:
    """Extract one frame from a scratch clip into ``target`` (library file)."""
    image_id = _id(image_id)
    if not isinstance(motion_file, str) \
            or not MOTION_FILE_PATTERN.fullmatch(motion_file):
        raise MotionError("motion clip filename is invalid")
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)) \
            or not 0 <= float(timestamp) <= 86_400:
        raise MotionError("frame timestamp is invalid")
    source = (motion_directory(project_dir, image_id) / motion_file).resolve()
    if not source.is_file():
        raise MotionError("motion clip does not exist")
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise MotionError("ffmpeg is required to extract a reference frame")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.parent / f".{target.stem}.extracting{target.suffix}"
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
            raise MotionError(f"could not extract frame: {detail}")
        import os
        os.replace(temporary, target)
        return target
    finally:
        temporary.unlink(missing_ok=True)
