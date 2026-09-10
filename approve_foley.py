#!/usr/bin/env python3
"""Promote one reviewed Foley candidate into a canonical production asset."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from foley_approval import FoleyApprovalError, approve_candidate, verify_approved_asset


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Approve, trim, and normalize one reviewed Foley candidate."
    )
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--trim-start", type=float)
    parser.add_argument("--trim-end", type=float)
    parser.add_argument("--fade-in", type=float, default=0.0)
    parser.add_argument("--fade-out", type=float, default=0.0)
    parser.add_argument("--reviewer")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--force", action="store_true")
    parser.add_argument(
        "--verify", type=Path, metavar="SIDECAR",
        help="verify an existing approved asset instead of promoting a candidate",
    )
    args = parser.parse_args(argv)
    if args.verify is None:
        missing = [
            flag for flag, value in (
                ("--candidate", args.candidate),
                ("--trim-start", args.trim_start),
                ("--trim-end", args.trim_end),
                ("--reviewer", args.reviewer),
                ("--output", args.output),
            ) if value is None
        ]
        if missing:
            parser.error(f"promotion requires: {', '.join(missing)}")
    else:
        incompatible = [
            flag for flag, value in (
                ("--candidate", args.candidate),
                ("--trim-start", args.trim_start),
                ("--trim-end", args.trim_end),
                ("--reviewer", args.reviewer),
                ("--output", args.output),
            ) if value is not None
        ]
        if incompatible or args.fade_in or args.fade_out or args.force:
            parser.error("--verify cannot be combined with promotion options")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.verify is not None:
        provenance = verify_approved_asset(args.verify)
        output = (args.verify.expanduser().resolve().parent / provenance["output"]["path"])
        print(f"Approved Foley valid: {output.resolve()}")
        return 0
    sidecar = approve_candidate(
        candidate=args.candidate,
        output=args.output,
        trim_start=args.trim_start,
        trim_end=args.trim_end,
        fade_in=args.fade_in,
        fade_out=args.fade_out,
        reviewer=args.reviewer,
        force=args.force,
    )
    print(f"Approved Foley published: {args.output.expanduser().resolve()}")
    print(f"Provenance: {sidecar}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except FoleyApprovalError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
