#!/usr/bin/env python3
"""Generate reproducible Stable Audio 3 MLX Foley candidate sets."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from stable_audio_3_mlx import StableAudio3Error, default_cache_root, generate_candidates


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate raw, human-reviewable Foley candidates."
    )
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--duration", type=float, default=5.0)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--candidates", type=int, default=3)
    parser.add_argument("--steps", type=int, default=8)
    parser.add_argument("--cfg", type=float, default=1.0)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--cache-root", type=Path, default=default_cache_root())
    parser.add_argument("--timeout", type=float, default=300.0)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    report = generate_candidates(
        prompt=args.prompt,
        output_dir=args.output_dir,
        seed=args.seed,
        candidates=args.candidates,
        seconds=args.duration,
        steps=args.steps,
        cfg=args.cfg,
        cache_root=args.cache_root,
        timeout_seconds=args.timeout,
    )
    print(f"Candidate set generated: {report.parent}")
    print(f"Report: {report}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except StableAudio3Error as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc