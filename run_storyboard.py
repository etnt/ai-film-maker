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
  python3 run_storyboard.py --refs-only          # only reference anchors
  python3 run_storyboard.py --images-only        # anchors + shot stills
  python3 run_storyboard.py                      # anchors + stills + clips
  python3 run_storyboard.py --shots shot-04,shot-05
  python3 run_storyboard.py --force-images
  python3 run_storyboard.py --video-model bytedance/seedance-2.0
  python3 run_storyboard.py --video-model minimax/hailuo-3 --video-resolution 2K
  python3 run_storyboard.py --image-model bytedance-seed/seedream-5.0

Requires only the Python standard library (no external packages).
Paths in storyboard.json are relative to the base directory, which defaults
to the parent of the storyboard's project directory (i.e. the grandparent of
storyboard.json — the repository root in the standard layout). Override with
--base-dir. The script itself can live anywhere.
"""

import argparse
import base64
import json
import mimetypes
import os
import subprocess
import sys
import textwrap
import time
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


def read_prompt_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        die(f"cannot read prompt file {path}: {exc}")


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
                               image_model: str | None = None) -> None:
    """Generate the project's canonical reference anchor images if missing.

    `image_model` (optional) overrides each entry's 'model' from the JSON.
    """
    refs_cfg = storyboard.get("project", {}).get("reference_images", {})
    for key, entry in refs_cfg.items():
        out_path = base / entry["output_file"]
        if out_path.exists() and not force:
            log(f"[ref:{key}] anchor exists: {out_path}")
            continue
        prompt = (base / entry["prompt_file"]).read_text(encoding="utf-8")
        payload = {
            "model": image_model or entry.get("model",
                                              "bytedance-seed/seedream-5-0-lite"),
            "prompt": prompt,
            "aspect_ratio": entry.get("aspect_ratio", "16:9"),
        }
        refs, _ = resolve_references(entry.get("input_images", []),
                                     refs_cfg, base, append_roles=False)
        if refs:
            payload["input_references"] = refs
        post_image(payload, api_key, out_path, f"ref:{key}")


def generate_start_image(shot: dict, api_key: str, base: Path,
                         reference_images: dict, force: bool,
                         image_model: str | None = None) -> Path:
    """Generate the shot's start image, with identity-locking references.

    `image_model` (optional) overrides the shot's image 'model' from the JSON.
    """
    image_cfg = shot["start_image"]
    out_path = base / image_cfg["output_file"]
    if out_path.exists() and not force:
        log(f"[{shot['id']}] start image exists: {out_path}")
        return out_path

    prompt = (base / image_cfg["prompt_file"]).read_text(encoding="utf-8")
    refs, role_block = resolve_references(
        image_cfg.get("references", []), reference_images, base,
        append_roles=True)

    payload = {
        "model": image_model or image_cfg.get("model",
                                              "bytedance-seed/seedream-5-0-lite"),
        "prompt": prompt + role_block,
        "aspect_ratio": image_cfg.get("aspect_ratio", "16:9"),
    }
    if refs:
        payload["input_references"] = refs

    post_image(payload, api_key, out_path, f"{shot['id']} start image")
    return out_path


def render_clip(shot: dict, base: Path, video_args: list[str], dry_run: bool,
                video_model: str | None = None, video_duration: int | None = None,
                video_resolution: str | None = None,
                video_aspect_ratio: str | None = None) -> bool:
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

    command = [
        sys.executable, str(base / "generate_video.py"),
        "-i", str(base / video_cfg["start_image"]),
        "-f", str(base / video_cfg["prompt_file"]),
        "-o", str(base / video_cfg["output_file"]),
        "-m", video_model or video_cfg.get("model", "bytedance/seedance-2.0"),
    ]
    if duration is not None:
        command += ["--duration", str(duration)]
    if resolution is not None:
        command += ["--resolution", resolution]
    if aspect_ratio is not None:
        command += ["--aspect-ratio", aspect_ratio]
    if not video_cfg.get("audio", True):
        command.append("--no-audio")
    command.extend(video_args)

    log(f"[{shot['id']}] rendering clip -> {video_cfg['output_file']}")
    if not dry_run:
        (base / video_cfg["output_file"]).parent.mkdir(parents=True, exist_ok=True)
    if dry_run:
        print(" ".join(command))
        return True
    try:
        subprocess.run(command, check=True)
    except subprocess.CalledProcessError as exc:
        log(f"[{shot['id']}] ERROR: clip rendering failed with exit code "
            f"{exc.returncode}; the actual cause is printed above by "
            f"generate_video.py.")
        log(f"[{shot['id']}] command was: {' '.join(command)}")
        log(f"[{shot['id']}] the clip was not generated — fix the cause above "
            f"and re-run this shot.")
        return False
    except FileNotFoundError as exc:
        log(f"[{shot['id']}] ERROR: cannot execute generate_video.py: {exc}")
        return False
    return True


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
    parser.add_argument("--play", action="store_true",
                        help="table read-through: print the storyboard shot "
                             "by shot (synopsis, dialogue and audio cues from "
                             "each shot's video prompt) for review, then exit; "
                             "nothing is generated and no API key is needed")
    parser.add_argument("--dry-run", action="store_true",
                        help="print what would be generated, submit nothing")
    parser.add_argument("--fail-fast", action="store_true",
                        help="stop processing further shots after the first "
                             "failure (default: keep going and summarise)")
    args = parser.parse_args(argv)

    api_key = args.api_key or os.environ.get("OPENROUTER_API_KEY")
    if not api_key and not args.dry_run and not args.play:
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
    selected = set(args.shots.split(",")) if args.shots else None

    if args.image_model:
        log(f"Image model override: {args.image_model}")
    if args.video_model:
        log(f"Video model override: {args.video_model}")

    if args.play:
        play_storyboard(storyboard, base, selected)
        return

    if args.dry_run:
        for key, entry in reference_images.items():
            log(f"[ref:{key}] prompt: {base / entry['prompt_file']} -> "
                f"{base / entry['output_file']}")
    else:
        generate_reference_anchors(storyboard, api_key, base,
                                   force=args.force_images,
                                   image_model=args.image_model)
    if args.refs_only:
        return

    failed_shots: list[str] = []
    for shot in storyboard["shots"]:
        if selected and shot["id"] not in selected:
            continue
        if args.dry_run:
            n_refs = len(shot["start_image"].get("references", []))
            log(f"[{shot['id']}] {shot['title']} (references: {n_refs})")
            log(f"  image prompt: {base / shot['start_image']['prompt_file']}")
            log(f"  video prompt: {base / shot['video']['prompt_file']}")
        else:
            generate_start_image(shot, api_key, base, reference_images,
                                 force=args.force_images,
                                 image_model=args.image_model)
        if not args.images_only:
            if not render_clip(shot, base,
                               ["--dry-run"] if args.dry_run else [],
                               args.dry_run,
                               video_model=args.video_model,
                               video_duration=args.video_duration,
                               video_resolution=args.video_resolution,
                               video_aspect_ratio=args.video_aspect_ratio):
                failed_shots.append(shot["id"])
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
