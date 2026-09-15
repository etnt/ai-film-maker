#!/usr/bin/env python3
"""Generate or edit an image through the OpenRouter image API.

Examples:
  python3 generate_image.py -p "A brass airlock" -o airlock.png
  python3 generate_image.py -f edit.txt -i source.png -o candidate.png
  python3 generate_image.py -f edit.txt -i source.png -o candidate.png --dry-run

Set OPENROUTER_API_KEY or pass --api-key. Requires only the Python standard
library and reuses the image request implementation in run_storyboard.py.
"""

import argparse
import json
import os
from pathlib import Path

from run_storyboard import (
    DEFAULT_IMAGE_MODEL,
    DEFAULT_IMAGE_QUALITY,
    die,
    load_image_data_url,
    post_image,
    read_prompt_file,
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate or edit an image through OpenRouter.",
        epilog=(
            "examples:\n"
            "  python3 generate_image.py -p 'A brass airlock' -o airlock.png\n"
            "  python3 generate_image.py -f edit.txt -i source.png "
            "-o candidate.png --aspect-ratio 16:9\n"
            "  python3 generate_image.py -f edit.txt -i source.png "
            "-o candidate.png --dry-run"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    prompt_group = parser.add_mutually_exclusive_group(required=True)
    prompt_group.add_argument("-p", "--prompt", help="inline generation or edit prompt")
    prompt_group.add_argument("-f", "--prompt-file", type=Path,
                              help="file containing the generation or edit prompt")
    parser.add_argument("-i", "--reference-image", action="append", type=Path,
                        default=[], metavar="FILE",
                        help="source/reference image; repeat for multiple images")
    parser.add_argument("-o", "--output", required=True, type=Path, metavar="FILE",
                        help="destination image path")
    parser.add_argument("-m", "--model", default=DEFAULT_IMAGE_MODEL,
                        help=f"image model slug (default: {DEFAULT_IMAGE_MODEL})")
    parser.add_argument("--quality", default=DEFAULT_IMAGE_QUALITY,
                        help=f"generation quality (default: {DEFAULT_IMAGE_QUALITY})")
    parser.add_argument("--aspect-ratio", default="16:9", metavar="RATIO",
                        help="output aspect ratio (default: 16:9)")
    parser.add_argument("--api-key", metavar="KEY",
                        help="OpenRouter API key (default: $OPENROUTER_API_KEY)")
    parser.add_argument("--force", action="store_true",
                        help="replace the output file if it already exists")
    parser.add_argument("--dry-run", action="store_true",
                        help="print a redacted payload without submitting")
    return parser.parse_args(argv)


def build_payload(args: argparse.Namespace) -> dict:
    prompt = args.prompt if args.prompt is not None else read_prompt_file(args.prompt_file)
    if not prompt.strip():
        die("prompt must not be empty")

    references = []
    for path in args.reference_image:
        if not path.is_file():
            die(f"reference image not found: {path}")
        references.append({
            "type": "image_url",
            "image_url": {"url": load_image_data_url(path)},
        })

    payload = {
        "model": args.model,
        "prompt": prompt.strip(),
        "aspect_ratio": args.aspect_ratio,
        "quality": args.quality,
    }
    if references:
        payload["input_references"] = references
    return payload


def redacted_payload(payload: dict) -> dict:
    redacted = dict(payload)
    if "input_references" in payload:
        redacted["input_references"] = [
            {
                "type": reference["type"],
                "image_url": {"url": "data:<redacted>"},
            }
            for reference in payload["input_references"]
        ]
    return redacted


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    payload = build_payload(args)

    if args.dry_run:
        print(json.dumps(redacted_payload(payload), indent=2))
        print("Dry run: nothing was submitted.")
        return

    if args.output.exists() and not args.force:
        die(f"output already exists: {args.output} (pass --force to replace it)")

    api_key = args.api_key or os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        die("No API key found. Set OPENROUTER_API_KEY or pass --api-key.")

    post_image(payload, api_key, args.output, args.output.stem)


if __name__ == "__main__":
    main()