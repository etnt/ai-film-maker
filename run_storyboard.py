#!/usr/bin/env python3
"""
run_storyboard.py — Automate a storyboard defined in storyboard.json.

For every shot it:
  1. Ensures the start image exists; if missing, generates it via the
     OpenRouter Image API (POST /api/v1/images) from the shot's image prompt.
  2. Invokes generate_video.py (image-to-video) with the shot's video prompt
     and parameters, producing the shot's clip.

Authentication:
  Set the OPENROUTER_API_KEY environment variable, or pass --api-key.

Examples:
  # Preview every command and prompt file without spending anything
  python3 The-Repairman/run_storyboard.py --dry-run

  # Generate everything
  python3 The-Repairman/run_storyboard.py

  # Only (re)generate the start images
  python3 The-Repairman/run_storyboard.py --images-only

  # Render only two shots
  python3 The-Repairman/run_storyboard.py --shots shot-04,shot-05

Requires only the Python standard library (no external packages).
Paths in storyboard.json are relative to the base directory, which defaults
to the parent of the storyboard's project directory (i.e. the grandparent of
storyboard.json — the repository root in the standard layout). Override with
--base-dir. The script itself can live anywhere.
"""

import argparse
import base64
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

IMAGES_API_URL = "https://openrouter.ai/api/v1/images"


def die(message: str, code: int = 1) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(code)


def log(message: str) -> None:
    print(message, flush=True)


def load_storyboard(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        die(f"cannot read storyboard {path}: {exc}")


def generate_start_image(shot: dict, api_key: str, base: Path, force: bool) -> Path:
    """Generate the shot's start image via the OpenRouter Image API."""
    image_cfg = shot["start_image"]
    out_path = base / image_cfg["output_file"]
    if out_path.exists() and not force:
        log(f"[{shot['id']}] start image exists: {out_path}")
        return out_path

    prompt_file = base / image_cfg["prompt_file"]
    prompt = prompt_file.read_text(encoding="utf-8")
    payload = {
        "model": image_cfg.get("model", "openai/gpt-image-2"),
        "prompt": prompt,
        "aspect_ratio": image_cfg.get("aspect_ratio", "16:9"),
    }

    log(f"[{shot['id']}] generating start image ({payload['model']}) ...")
    request = urllib.request.Request(
        IMAGES_API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=600) as response:
        result = json.loads(response.read().decode("utf-8"))

    images = result.get("data") or []
    if not images or not images[0].get("b64_json"):
        die(f"[{shot['id']}] no image data in response")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(base64.b64decode(images[0]["b64_json"]))
    log(f"[{shot['id']}] start image saved: {out_path}")
    return out_path


def render_clip(shot: dict, base: Path, video_args: list[str], dry_run: bool) -> None:
    """Invoke generate_video.py for one shot."""
    video_cfg = shot["video"]
    command = [
        sys.executable, str(base / "generate_video.py"),
        "-i", str(base / video_cfg["start_image"]),
        "-f", str(base / video_cfg["prompt_file"]),
        "-o", str(base / video_cfg["output_file"]),
        "-m", video_cfg.get("model", "minimax/hailuo-3-max"),
        "--duration", str(video_cfg.get("duration", 10)),
        "--resolution", video_cfg.get("resolution", "768p"),
        "--aspect-ratio", video_cfg.get("aspect_ratio", "16:9"),
    ]
    if not video_cfg.get("audio", True):
        command.append("--no-audio")
    command.extend(video_args)

    log(f"[{shot['id']}] rendering clip -> {video_cfg['output_file']}")
    if not dry_run:
        (base / video_cfg["output_file"]).parent.mkdir(parents=True, exist_ok=True)
    if dry_run:
        print(" ".join(command))
        return
    subprocess.run(command, check=True)


def main(argv: list[str] | None = None) -> None:
    script_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        description="Generate all shots of a storyboard (start images + clips).")
    parser.add_argument("--storyboard", metavar="FILE",
                        default=str(script_dir / "storyboard.json"),
                        help="storyboard JSON (default: next to this script)")
    parser.add_argument("--base-dir", metavar="DIR",
                        help="base directory for storyboard-relative paths "
                             "(default: the grandparent of the storyboard "
                             "file, i.e. the repo root in the standard layout)")
    parser.add_argument("--shots", metavar="ID[,ID...]",
                        help="only process the given shot ids")
    parser.add_argument("--images-only", action="store_true",
                        help="generate start images, do not render clips")
    parser.add_argument("--force-images", action="store_true",
                        help="regenerate start images even if they already exist")
    parser.add_argument("--api-key", metavar="KEY",
                        help="OpenRouter API key (default: $OPENROUTER_API_KEY)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print what would be generated, submit nothing")
    args = parser.parse_args(argv)

    api_key = args.api_key or os.environ.get("OPENROUTER_API_KEY")
    if not api_key and not args.dry_run:
        die("No API key found. Set the OPENROUTER_API_KEY environment variable "
            "or pass --api-key.")

    storyboard_path = Path(args.storyboard).resolve()
    base = (Path(args.base_dir).resolve() if args.base_dir
            else storyboard_path.parent.parent)
    if not base.exists():
        die(f"base directory does not exist: {base}")

    storyboard = load_storyboard(storyboard_path)
    selected = set(args.shots.split(",")) if args.shots else None

    for shot in storyboard["shots"]:
        if selected and shot["id"] not in selected:
            continue
        if args.dry_run:
            log(f"[{shot['id']}] {shot['title']}")
            log(f"  image prompt: {base / shot['start_image']['prompt_file']}")
            log(f"  video prompt: {base / shot['video']['prompt_file']}")
        else:
            generate_start_image(shot, api_key, base, force=args.force_images)
        if not args.images_only:
            render_clip(shot, base, ["--dry-run"] if args.dry_run else [], args.dry_run)

    if args.dry_run:
        print("\nDry run: nothing was submitted.", file=sys.stderr)


if __name__ == "__main__":
    main()
