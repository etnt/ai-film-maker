#!/usr/bin/env python3
"""
generate_video.py — Generate a video clip via the OpenRouter video-generation API
using the MiniMax Hailuo 3 model (default: minimax/hailuo-3), optionally
seeded with a start image (image-to-video) and driven by a text prompt read
from a file.

Workflow (async API, per https://openrouter.ai/docs/guides/overview/multimodal/video-generation):
  1. POST https://openrouter.ai/api/v1/videos          -> job id + polling_url
  2. GET  https://openrouter.ai/api/v1/videos/{jobId}  -> poll until "completed"
  3. Download from unsigned_urls[0] (or /videos/{jobId}/content?index=0)

Authentication:
  Set the OPENROUTER_API_KEY environment variable, or pass --api-key.
  Get a key at https://openrouter.ai/settings/keys

Examples:
  # Text-to-video with prompt from a file
  python3 generate_video.py --prompt-file the-repairman.txt

  # Image-to-video: use a start image (first frame) + context text from a file
  python3 generate_video.py -i The-Repairman.jpeg -f the-repairman.txt \
      --duration 10 --resolution 768p --aspect-ratio 16:9

  # Custom output path, no audio, 5 s vertical clip
  python3 generate_video.py -i photo.png -f scene.txt -o clip.mp4 \
      --duration 5 --aspect-ratio 9:16 --no-audio

  # Just show the JSON payload that would be sent (nothing is submitted)
  python3 generate_video.py -i photo.png -f scene.txt --dry-run

Model capabilities (minimax/hailuo-3):
    * Resolutions: 2K                    (price: $0.13/s)
  * Durations:   5 - 15 seconds
  * Aspect ratios: 21:9, 16:9, 4:3, 1:1, 3:4, 9:16
  * Image input: first frame and/or last frame (image-to-video)

Requires only the Python standard library (no external packages).
"""

import argparse
import base64
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "minimax/hailuo-3"

# Documented capabilities of minimax/hailuo-3 (used for friendly validation;
# values outside these ranges are only warned about, not rejected).
H3_DURATIONS = (5, 15)                      # inclusive, integer seconds
H3_RESOLUTIONS = ("2K",)
H3_ASPECT_RATIOS = ("21:9", "16:9", "4:3", "1:1", "3:4", "9:16")
INPUT_REFERENCE_MODELS = frozenset({"minimax/hailuo-3"})

ALLOWED_IMAGE_MIMES = {"image/jpeg", "image/png", "image/webp", "image/gif"}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #

def die(message: str, code: int = 1) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(code)


def log(message: str) -> None:
    print(message, flush=True)


# Transient HTTP statuses worth retrying (GETs only; the billable POST submit
# is never auto-retried to avoid creating duplicate jobs).
TRANSIENT_HTTP_CODES = {408, 409, 425, 429, 500, 502, 503, 504}

HTTP_ERROR_HINTS = {
    400: "the request was rejected as malformed — the server's message above "
         "usually lists the supported values; override duration/resolution/"
         "aspect-ratio accordingly (--video-duration/--video-resolution/"
         "--video-aspect-ratio in run_storyboard.py, or --duration/"
         "--resolution/--aspect-ratio here)",
    401: "authentication failed — check OPENROUTER_API_KEY / --api-key",
    402: "insufficient credits on the OpenRouter account "
         "(https://openrouter.ai/credits)",
    403: "access denied — the key may lack permission, or the model requires "
         "verification on the OpenRouter account",
    404: "not found — wrong URL, or a job id that does not exist",
    408: "request timeout — transient, worth retrying",
    409: "conflict — transient, worth retrying",
    425: "too early — the resource is not ready yet, retry",
    429: "rate limited — wait a bit and retry, or slow down the polling "
         "interval (--poll-interval)",
    500: "OpenRouter/server error — usually transient, worth retrying",
    502: "bad gateway — usually transient, worth retrying",
    503: "service unavailable — the provider may be overloaded or down",
    504: "gateway timeout — usually transient, worth retrying",
}


def http_error_hint(status: int, message: str) -> str:
    normalized = message.casefold()
    if status == 400 and (
        "inputimagesensitivecontentdetected" in normalized
        or "may contain real person" in normalized
    ):
        return (
            "the provider's privacy safety filter rejected the input image as "
            "possibly depicting a real person; retrying the same image with "
            "this model is unlikely to help — use another provider or a source "
            "image accepted by the provider's policy"
        )
    return HTTP_ERROR_HINTS.get(status, "unexpected HTTP status")


def http_request_json(url: str, api_key: str | None, payload: dict | None = None,
                      timeout: int = 120, attempts: int | None = None,
                      context: str | None = None) -> dict:
    """Send a GET (payload=None) or POST (payload=dict) and return parsed JSON.

    Transient failures (connection resets, timeouts, HTTP 408/429/5xx) are
    retried with exponential backoff. GET requests default to 4 attempts;
    POST requests default to 1 attempt (never auto-retried, because the
    server may have accepted a timed-out submit and a retry could create a
    duplicate, double-billed job). Persistent errors die() with a message
    that includes the HTTP status, the server's error text and a human
    hint. `context` (optional) is appended to explain what was in flight.
    """
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, headers=headers,
                                     method="POST" if data is not None else "GET")
    if attempts is None:
        attempts = 1 if data is not None else 4

    last_reason = "unknown error"
    for attempt in range(1, attempts + 1):
        if attempt > 1:
            wait = min(5 * 2 ** (attempt - 2), 60)
            log(f"  request failed ({last_reason}); retrying in {wait}s "
                f"(attempt {attempt}/{attempts}) ...")
            time.sleep(wait)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace").strip()
            try:
                detail = json.loads(body)
                message = detail.get("error", {}).get("message") or json.dumps(detail)
            except (ValueError, AttributeError):
                message = body or exc.reason
            hint = http_error_hint(exc.code, str(message))
            if exc.code in TRANSIENT_HTTP_CODES and attempt < attempts:
                last_reason = f"HTTP {exc.code}: {message[:120]}"
                continue
            where = f"\n  context: {context}" if context else ""
            die(f"HTTP {exc.code} from {url}\n"
                f"  server said: {message}\n"
                f"  likely cause: {hint}{where}")
        except (urllib.error.URLError, TimeoutError, ConnectionError,
                OSError) as exc:
            reason = getattr(exc, "reason", exc)
            last_reason = str(reason)
            if attempt < attempts:
                continue
            where = f"\n  context: {context}" if context else ""
            die(f"Network error talking to {url}: {reason}\n"
                f"  check your internet connection / proxy / VPN and try "
                f"again{where}")
    raise AssertionError("unreachable: retry loop always returns or dies")


def read_prompt_text(path: str) -> str:
    """Read the context/prompt text file, collapsing trailing whitespace."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        die(f"Cannot read prompt file '{path}': {exc}")
    text = text.strip()
    if not text:
        die(f"Prompt file '{path}' is empty.")
    return text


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


def image_to_data_url(path: str) -> str:
    """Encode a local image file as a base64 'data:' URL for the API."""
    image_path = Path(path)
    if not image_path.is_file():
        die(f"Image file not found: '{path}'")

    raw = image_path.read_bytes()
    mime = sniff_image_mime(raw) \
        or mimetypes.guess_type(image_path.name)[0] \
        or "application/octet-stream"
    if mime not in ALLOWED_IMAGE_MIMES:
        print(f"WARNING: '{path}' looks like '{mime}' "
              f"(expected jpeg/png/webp/gif); sending it anyway.", file=sys.stderr)

    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def image_url_for(path_or_url: str) -> str:
    """Return an http(s) URL unchanged, or a local file as a data URL."""
    parsed = urlparse(path_or_url)
    if parsed.scheme in ("http", "https"):
        return path_or_url
    return image_to_data_url(path_or_url)


# --------------------------------------------------------------------------- #
# Request building
# --------------------------------------------------------------------------- #

def build_payload(args: argparse.Namespace) -> dict:
    prompt = args.prompt if args.prompt is not None else read_prompt_text(args.prompt_file)

    if args.truncate and len(prompt) > args.truncate:
        log(f"NOTE: prompt truncated from {len(prompt)} to {args.truncate} characters.")
        prompt = prompt[: args.truncate].rstrip()

    if not prompt.strip():
        die("Prompt text is empty; provide --prompt or --prompt-file.")

    payload: dict = {
        "model": args.model,
        "prompt": prompt,
    }

    # ---- optional generation parameters ----
    if args.duration is not None:
        payload["duration"] = args.duration
    if args.resolution is not None:
        payload["resolution"] = args.resolution
    if args.aspect_ratio is not None:
        payload["aspect_ratio"] = args.aspect_ratio
    if args.seed is not None:
        payload["seed"] = args.seed
    if args.audio is False:
        payload["generate_audio"] = False

    # ---- image-to-video: start image as the first frame ----
    frame_images = []
    if args.image:
        frame_images.append({
            "type": "image_url",
            "image_url": {"url": image_url_for(args.image)},
            "frame_type": "first_frame",
        })
    if args.last_image:
        frame_images.append({
            "type": "image_url",
            "image_url": {"url": image_url_for(args.last_image)},
            "frame_type": "last_frame",
        })
    if frame_images:
        payload["frame_images"] = frame_images

    if args.reference_image:
        if args.model not in INPUT_REFERENCE_MODELS:
            die(f"Model '{args.model}' does not support input reference images.")
        if args.model == "minimax/hailuo-3" and frame_images:
            die(
                "MiniMax Hailuo 3 cannot combine --image/--last-image with "
                "--reference-image; choose frame images or references."
            )
        payload["input_references"] = [
            {
                "type": "image_url",
                "image_url": {"url": image_url_for(reference)},
            }
            for reference in args.reference_image
        ]

    # ---- provider-specific passthrough options (optional JSON string) ----
    if args.provider_options:
        try:
            payload["provider"] = {"options": json.loads(args.provider_options)}
        except ValueError as exc:
            die(f"--provider-options is not valid JSON: {exc}")

    validate_payload_warnings(args)
    return payload


def validate_payload_warnings(args: argparse.Namespace) -> None:
    """Warn (not fail) when parameters fall outside the model's documented range."""
    if args.model != DEFAULT_MODEL:
        return  # capability warnings only apply to the default model

    if args.duration is not None and not (H3_DURATIONS[0] <= args.duration <= H3_DURATIONS[1]):
        print(f"WARNING: duration {args.duration}s is outside hailuo-3's "
              f"supported {H3_DURATIONS[0]}-{H3_DURATIONS[1]}s range "
              f"(sending the request anyway).", file=sys.stderr)
    if args.resolution is not None and args.resolution not in H3_RESOLUTIONS:
        print(f"WARNING: resolution '{args.resolution}' is not one of "
              f"{', '.join(H3_RESOLUTIONS)} for hailuo-3 "
              f"(sending the request anyway).", file=sys.stderr)
    if args.aspect_ratio is not None and args.aspect_ratio not in H3_ASPECT_RATIOS:
        print(f"WARNING: aspect ratio '{args.aspect_ratio}' is not one of "
              f"{', '.join(H3_ASPECT_RATIOS)} for hailuo-3 "
              f"(sending the request anyway).", file=sys.stderr)


def default_output_path(args: argparse.Namespace) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    slug = Path(args.prompt_file).stem if args.prompt_file else "video"
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in slug)[:40] or "video"
    return Path(f"{safe}_{args.model.replace('/', '_')}_{stamp}.mp4")


# --------------------------------------------------------------------------- #
# Job lifecycle
# --------------------------------------------------------------------------- #

def submit_job(payload: dict, api_key: str) -> dict:
    log(f"Submitting video generation job to {BASE_URL}/videos "
        f"(model: {payload['model']}) ...")
    result = http_request_json(
        f"{BASE_URL}/videos", api_key, payload=payload,
        context="if this submission failed mid-flight, the job may or may not "
                "have been created — check https://openrouter.ai/activity "
                "before retrying, to avoid double-billing")

    job_id = result.get("id")
    if not job_id:
        die(f"Unexpected submit response (no job id): {json.dumps(result)}")

    log(f"Job submitted: {job_id}  (status: {result.get('status', 'unknown')})")
    return result


def wait_for_completion(submit_result: dict, api_key: str,
                        poll_interval: int, timeout: int) -> dict:
    job_id = submit_result["id"]
    polling_url = submit_result.get("polling_url") or f"{BASE_URL}/videos/{job_id}"
    started = time.monotonic()
    last_status = None

    while True:
        elapsed = time.monotonic() - started
        status = http_request_json(
            polling_url, api_key, attempts=6,
            context=f"job {job_id} is still running server-side; resume later "
                    f"without resubmitting: python3 generate_video.py "
                    f"--job-id {job_id} -o <output.mp4>")
        current = status.get("status", "unknown")

        if current != last_status:
            log(f"  [{int(elapsed):>4}s] status: {current}")
            last_status = current

        if current == "completed":
            usage = status.get("usage") or {}
            if usage.get("cost") is not None:
                log(f"  Generation cost: ${usage['cost']:.4f}")
            return status

        if current == "failed":
            error = status.get("error") or "unknown error"
            die(f"Generation failed for job {job_id}: {error}\n"
                f"  full job status: {json.dumps(status, indent=2)}")

        if elapsed > timeout:
            die(f"Timed out after {timeout}s waiting for job {job_id} "
                f"(last status: {current}). Resume later without "
                f"resubmitting: python3 generate_video.py "
                f"--job-id {job_id} -o <output.mp4>")

        time.sleep(poll_interval)


def download_video(url: str, output_path: Path, api_key: str | None,
                   job_id: str | None = None) -> None:
    """Stream the finished clip to disk (try with auth, then without)."""
    log(f"Downloading video to '{output_path}' ...")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    strategies = [("with auth", api_key), ("without auth", None)] if api_key \
        else [("without auth", None)]

    last_error = None
    for label, key in strategies:
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        for attempt in range(1, 4):
            if attempt > 1:
                wait = min(5 * 2 ** (attempt - 2), 20)
                log(f"  download failed ({last_error}); retrying in {wait}s "
                    f"(attempt {attempt}/3, {label}) ...")
                time.sleep(wait)
            request = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with urllib.request.urlopen(request, timeout=600) as response, \
                        open(output_path, "wb") as out:
                    total = 0
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                        total += len(chunk)
                log(f"Downloaded {total / (1024 * 1024):.2f} MiB ({label}).")
                return
            except urllib.error.HTTPError as exc:
                last_error = f"HTTP {exc.code} {exc.reason} ({label})"
                break  # this strategy was rejected — try the next one
            except (urllib.error.URLError, TimeoutError, ConnectionError,
                    OSError) as exc:
                reason = getattr(exc, "reason", exc)
                last_error = str(reason)
                continue  # transient network problem — retry this strategy

    resume = (f"\n  the finished clip is still available on the server — "
              f"re-download it without regenerating: "
              f"python3 generate_video.py --job-id {job_id} -o {output_path}"
              if job_id else "")
    die(f"Failed to download video from {url}: {last_error}{resume}")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Generate a video clip with MiniMax Hailuo 3 (default: "
            "minimax/hailuo-3) via the OpenRouter video-generation API, "
            "optionally using a start image (image-to-video) and a context "
            "text file as the prompt. The finished clip is downloaded to disk."
        ),
        epilog=(
            "examples:\n"
            "  python3 generate_video.py -i start.jpg -f context.txt\n"
            "  python3 generate_video.py -i start.jpg -f context.txt -o clip.mp4 "
            "--duration 10 --resolution 2K --aspect-ratio 16:9\n"
            "  python3 generate_video.py --prompt 'a neon sign in the rain' --dry-run\n"
            "\n"
            "authentication:\n"
            "  export OPENROUTER_API_KEY=sk-or-v1-...   (or pass --api-key)"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    prompt_group = parser.add_mutually_exclusive_group(required=False)
    prompt_group.add_argument("-f", "--prompt-file", metavar="FILE",
                              help="file containing the context/prompt text")
    prompt_group.add_argument("-p", "--prompt", metavar="TEXT",
                              help="inline prompt text (overrides --prompt-file)")

    parser.add_argument("-i", "--image", metavar="FILE_OR_URL",
                        help="start image (first frame) for image-to-video; "
                             "a local file is sent base64-encoded, an http(s) "
                             "URL is passed through")
    parser.add_argument("--last-image", metavar="FILE_OR_URL",
                        help="optional last-frame image (end the clip on this frame)")
    parser.add_argument("--reference-image", action="append", default=[],
                        metavar="FILE_OR_URL",
                        help="additional visual reference image; repeat for "
                             "multiple references (supported models only)")

    parser.add_argument("-m", "--model", default=DEFAULT_MODEL,
                        help=f"video model slug (default: {DEFAULT_MODEL})")
    parser.add_argument("-o", "--output", metavar="FILE",
                        help="output .mp4 path (default: auto-generated name)")

    gen = parser.add_argument_group("generation parameters (optional)")
    gen.add_argument("--duration", type=int, metavar="SEC",
                     help="clip length in seconds (hailuo-3: 5-15)")
    gen.add_argument("--resolution", metavar="RES",
                     help="output resolution (hailuo-3: 2K)")
    gen.add_argument("--aspect-ratio", metavar="RATIO",
                     help="aspect ratio, e.g. 16:9, 9:16, 1:1 (hailuo-3 supported)")
    gen.add_argument("--seed", type=int, metavar="N",
                     help="seed for (best-effort) deterministic generation")
    gen.add_argument("--no-audio", dest="audio", action="store_false",
                     help="disable audio generation (default: audio on for "
                          "models that support it)")
    gen.add_argument("--provider-options", metavar="JSON",
                     help="provider-specific passthrough options as JSON")
    gen.add_argument("--truncate", type=int, metavar="N",
                     help="truncate the prompt text to N characters")

    job = parser.add_argument_group("job handling")
    job.add_argument("--poll-interval", type=int, default=15, metavar="SEC",
                     help="seconds between status polls (default: 15)")
    job.add_argument("--timeout", type=int, default=900, metavar="SEC",
                     help="max seconds to wait for completion (default: 900)")
    job.add_argument("--index", type=int, default=0, metavar="N",
                     help="output index if the model returns multiple clips (default: 0)")
    job.add_argument("--api-key", metavar="KEY",
                     help="OpenRouter API key (default: $OPENROUTER_API_KEY)")
    job.add_argument("--job-id", metavar="ID",
                     help="resume an already-submitted job instead of creating "
                          "a new one: polls it and downloads the finished clip "
                          "(requires -o/--output)")
    job.add_argument("--dry-run", action="store_true",
                     help="build and print the request payload, then exit "
                          "without submitting or charging anything")
    job.add_argument("-q", "--quiet", action="store_true",
                     help="suppress informational progress output")

    return parser.parse_args(argv)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    if args.quiet:
        global log
        log = lambda *a, **k: None  # noqa: E731  (silence progress output)

    api_key = args.api_key or os.environ.get("OPENROUTER_API_KEY")
    if not api_key and not args.dry_run:
        die("No API key found. Set the OPENROUTER_API_KEY environment variable "
            "or pass --api-key.")

    if args.job_id:
        # Resume mode: an earlier run already submitted (and paid for) this
        # job; just poll it again and download the result.
        if args.dry_run:
            die("--dry-run makes no sense together with --job-id.")
        if not args.output:
            die("--output is required when resuming with --job-id "
                "(where should the finished clip be saved?).")
        submit_result = {"id": args.job_id,
                         "polling_url": f"{BASE_URL}/videos/{args.job_id}"}
        payload: dict = {}
        log(f"Resuming existing job {args.job_id} "
            f"(no new job will be submitted).")
    else:
        if args.prompt is None and args.prompt_file is None:
            die("No prompt given. Provide --prompt or --prompt-file, or pass "
                "--job-id to resume an already-submitted job.")
        payload = build_payload(args)

        if args.dry_run:
            print(_redact_data_urls(payload))
            print("\nDry run: nothing was submitted.", file=sys.stderr)
            return

        submit_result = submit_job(payload, api_key)

    completed = wait_for_completion(submit_result, api_key,
                                    args.poll_interval, args.timeout)

    # Pick the download URL: prefer unsigned_urls[index], fall back to the
    # content endpoint.
    urls = completed.get("unsigned_urls") or []
    if urls:
        url = urls[min(args.index, len(urls) - 1)]
    else:
        url = f"{BASE_URL}/videos/{submit_result['id']}/content?index={args.index}"

    output_path = Path(args.output) if args.output else default_output_path(args)
    if output_path.suffix == "":
        output_path = output_path.with_suffix(".mp4")

    download_video(url, output_path, api_key, job_id=submit_result["id"])

    # Save a small metadata file next to the video for reference.
    meta = {
        "job_id": submit_result.get("id"),
        "model": payload.get("model") or completed.get("model"),
        "prompt": payload.get("prompt"),
        "request_parameters": {k: v for k, v in payload.items()
                               if k not in (
                                   "prompt", "model", "frame_images",
                                   "input_references",
                               )},
        "frame_images": bool(payload.get("frame_images")),
        "input_reference_count": len(payload.get("input_references", [])),
        "usage": completed.get("usage"),
        "unsigned_urls": completed.get("unsigned_urls"),
        "output_file": str(output_path),
    }
    meta_path = output_path.with_suffix(output_path.suffix + ".json")
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False),
                         encoding="utf-8")

    log(f"Done. Video saved to: {output_path}")
    log(f"Metadata saved to: {meta_path}")


def _redact_data_urls(payload: dict) -> str:
    """Pretty-print payload with base64 data URLs shortened for display."""
    def shorten(node):
        if isinstance(node, dict):
            return {k: shorten(v) for k, v in node.items()}
        if isinstance(node, list):
            return [shorten(v) for v in node]
        if isinstance(node, str) and node.startswith("data:"):
            return f"{node[:60]}...<base64 redacted, {len(node)} chars>"
        return node

    return json.dumps(shorten(payload), indent=2, ensure_ascii=False)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrupted by user.", file=sys.stderr)
        sys.exit(130)
