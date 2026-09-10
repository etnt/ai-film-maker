"""Validate, trim, normalize, and publish reviewed Foley candidates."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import tempfile
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from stable_audio_3_mlx import (
    CANDIDATE_REPORT_SCHEMA_VERSION,
    StableAudio3Error,
    inspect_pcm16_wav,
    sha256_file,
)


APPROVED_ASSET_SCHEMA_VERSION = 1
NORMALIZATION_POLICY = {
    "version": 1,
    "sample_rate_hz": 48_000,
    "channels": 2,
    "sample_width_bits": 16,
    "codec": "pcm_s16le",
    "peak_normalization": False,
}


class FoleyApprovalError(Exception):
    """Raised when a candidate cannot be promoted or verified safely."""


def _canonical_sha256(value: object) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _require_keys(
    value: object, *, required: set[str], allowed: set[str], location: str
) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise FoleyApprovalError(f"{location} must be an object")
    missing = required - value.keys()
    unknown = value.keys() - allowed
    if missing:
        raise FoleyApprovalError(f"{location} is missing fields: {', '.join(sorted(missing))}")
    if unknown:
        raise FoleyApprovalError(f"{location} has unknown fields: {', '.join(sorted(unknown))}")
    return value


def _load_candidate(candidate: Path) -> tuple[Mapping[str, Any], Mapping[str, Any], Path]:
    candidate = candidate.expanduser().resolve()
    report_path = candidate.parent / "report.json"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FoleyApprovalError(f"candidate report does not exist: {report_path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise FoleyApprovalError(f"candidate report is invalid: {exc}") from exc
    report = _require_keys(
        report,
        required={
            "schema_version", "created_at", "prompt", "runtime", "model",
            "settings", "candidates",
        },
        allowed={
            "schema_version", "created_at", "prompt", "runtime", "model",
            "settings", "candidates",
        },
        location="candidate report",
    )
    if report["schema_version"] != CANDIDATE_REPORT_SCHEMA_VERSION:
        raise FoleyApprovalError("candidate report schema version is unsupported")
    if not isinstance(report["prompt"], str) or not report["prompt"].strip():
        raise FoleyApprovalError("candidate report prompt must be non-empty")
    if not isinstance(report["created_at"], str) or not report["created_at"]:
        raise FoleyApprovalError("candidate report created_at must be non-empty")
    runtime = _require_keys(
        report["runtime"],
        required={
            "repository", "revision", "python_version", "mlx_version",
            "installation_manifest_sha256",
        },
        allowed={
            "repository", "revision", "python_version", "mlx_version",
            "installation_manifest_sha256",
        },
        location="candidate runtime",
    )
    model = _require_keys(
        report["model"],
        required={"repository", "revision", "dit", "decoder", "license"},
        allowed={"repository", "revision", "dit", "decoder", "license"},
        location="candidate model",
    )
    if not isinstance(runtime["revision"], str) or not runtime["revision"] \
            or not isinstance(model["revision"], str) or not model["revision"]:
        raise FoleyApprovalError("candidate runtime and model revisions must be non-empty")
    settings = _require_keys(
        report["settings"],
        required={
            "seconds", "steps", "cfg", "base_seed", "candidate_count",
            "negative_prompt", "dit_dtype",
        },
        allowed={
            "seconds", "steps", "cfg", "base_seed", "candidate_count",
            "negative_prompt", "dit_dtype",
        },
        location="candidate settings",
    )
    candidates = report["candidates"]
    if not isinstance(candidates, list) or not candidates:
        raise FoleyApprovalError("candidate report candidates must be a non-empty array")
    if settings["candidate_count"] != len(candidates):
        raise FoleyApprovalError("candidate count does not match the report entries")
    selected = None
    filenames: set[str] = set()
    for value in candidates:
        entry = _require_keys(
            value,
            required={"index", "file", "seed", "elapsed_seconds", "peak_memory_bytes", "media"},
            allowed={"index", "file", "seed", "elapsed_seconds", "peak_memory_bytes", "media"},
            location="candidate report entry",
        )
        filename = entry["file"]
        if not isinstance(filename, str) or Path(filename).name != filename:
            raise FoleyApprovalError("candidate report entry file must be a filename")
        if filename in filenames:
            raise FoleyApprovalError("candidate report contains a duplicate file")
        filenames.add(filename)
        if filename == candidate.name:
            selected = entry
    if selected is None:
        raise FoleyApprovalError(f"candidate is not listed in report: {candidate.name}")
    if not candidate.is_file():
        raise FoleyApprovalError(f"candidate does not exist: {candidate}")
    media = _require_keys(
        selected["media"],
        required={
            "channels", "sample_rate", "sample_width_bits", "frames",
            "duration_seconds", "peak_dbfs", "clipped_samples",
            "clipped_sample_percent", "sha256", "size",
        },
        allowed={
            "channels", "sample_rate", "sample_width_bits", "frames",
            "duration_seconds", "peak_dbfs", "clipped_samples",
            "clipped_sample_percent", "sha256", "size",
        },
        location="candidate media",
    )
    for field in ("index", "seed"):
        if isinstance(selected[field], bool) or not isinstance(selected[field], int):
            raise FoleyApprovalError(f"candidate {field} must be an integer")
    for field in ("duration_seconds", "size"):
        if isinstance(media[field], bool) or not isinstance(media[field], (int, float)):
            raise FoleyApprovalError(f"candidate media {field} must be numeric")
    if not isinstance(media["sha256"], str) or len(media["sha256"]) != 64:
        raise FoleyApprovalError("candidate media sha256 must be a SHA-256 digest")
    if sha256_file(candidate) != media["sha256"] or candidate.stat().st_size != media["size"]:
        raise FoleyApprovalError("candidate checksum or size does not match its report")
    try:
        actual_media = inspect_pcm16_wav(candidate, float(media["duration_seconds"]))
    except StableAudio3Error as exc:
        raise FoleyApprovalError(str(exc)) from exc
    if actual_media != media:
        raise FoleyApprovalError("candidate media metadata does not match its report")
    return report, selected, report_path


def _finite_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value):
        raise FoleyApprovalError(f"{name} must be a finite number")
    return float(value)


def candidate_duration(candidate: Path) -> float:
    """Validate a reported candidate and return its declared duration."""
    _, selected, _ = _load_candidate(candidate.expanduser().resolve())
    return float(selected["media"]["duration_seconds"])


def _inspect_approved_wav(path: Path, expected_duration: float) -> dict[str, object]:
    try:
        with wave.open(str(path), "rb") as source:
            channels = source.getnchannels()
            sample_width = source.getsampwidth()
            sample_rate = source.getframerate()
            frames = source.getnframes()
            compression = source.getcomptype()
    except (OSError, EOFError, wave.Error) as exc:
        raise FoleyApprovalError(f"approved WAV is unreadable: {exc}") from exc
    if channels != 2 or sample_width != 2 or sample_rate != 48_000 or compression != "NONE":
        raise FoleyApprovalError("approved WAV must be stereo 48 kHz PCM16")
    duration = frames / sample_rate
    if abs(duration - expected_duration) > 1 / sample_rate:
        raise FoleyApprovalError(
            f"approved WAV duration mismatch: expected {expected_duration:g}s, got {duration:.6f}s"
        )
    return {
        "sha256": sha256_file(path),
        "size": path.stat().st_size,
        "duration_seconds": duration,
        "frames": frames,
    }


def _provenance_basis(provenance: Mapping[str, Any]) -> dict[str, object]:
    return {
        key: value for key, value in provenance.items()
        if key != "provenance_fingerprint"
    }


def _recorded_path(base: Path, path: Path) -> str:
    return Path(os.path.relpath(path, base)).as_posix()


def _resolve_recorded_path(base: Path, value: object, location: str) -> Path:
    if not isinstance(value, str) or not value:
        raise FoleyApprovalError(f"approved {location} must be a path")
    path = Path(value)
    if path.is_absolute():
        raise FoleyApprovalError(f"approved {location} must be relative to the sidecar")
    return (base / path).resolve()


def approve_candidate(
    *,
    candidate: Path,
    output: Path,
    trim_start: float,
    trim_end: float,
    reviewer: str,
    fade_in: float = 0.0,
    fade_out: float = 0.0,
    force: bool = False,
) -> Path:
    candidate = candidate.expanduser().resolve()
    output = output.expanduser().resolve()
    if output.suffix.lower() != ".wav":
        raise FoleyApprovalError("approved output must use a .wav extension")
    sidecar = output.with_suffix(".json")
    report, selected, report_path = _load_candidate(candidate)
    reviewer = reviewer.strip()
    if not reviewer or "\n" in reviewer:
        raise FoleyApprovalError("reviewer must be one non-empty line")
    trim_start = _finite_number(trim_start, "trim start")
    trim_end = _finite_number(trim_end, "trim end")
    fade_in = _finite_number(fade_in, "fade in")
    fade_out = _finite_number(fade_out, "fade out")
    source_duration = float(selected["media"]["duration_seconds"])
    if trim_start < 0 or trim_end <= trim_start or trim_end > source_duration + 1 / 44_100:
        raise FoleyApprovalError("trim bounds must define a positive range within the candidate")
    duration = trim_end - trim_start
    if fade_in < 0 or fade_out < 0 or fade_in + fade_out > duration:
        raise FoleyApprovalError("fades must be non-negative and fit within the trimmed duration")
    if candidate in {output, sidecar} or report_path in {output, sidecar}:
        raise FoleyApprovalError("candidate, report, output, and sidecar paths must be distinct")
    if (output.exists() or sidecar.exists()) and not force:
        raise FoleyApprovalError(f"approved asset already exists: {output}; use --force to replace it")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise FoleyApprovalError("ffmpeg is required and must be on PATH")

    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output.stem}-approve-", dir=output.parent))
    staged_wav = staging / output.name
    staged_sidecar = staging / sidecar.name
    backup = staging / "backup"
    filters = [
        f"atrim=start={trim_start:g}:end={trim_end:g}",
        "asetpts=PTS-STARTPTS",
    ]
    if fade_in:
        filters.append(f"afade=t=in:st=0:d={fade_in:g}")
    if fade_out:
        filters.append(f"afade=t=out:st={duration - fade_out:g}:d={fade_out:g}")
    command = [
        ffmpeg, "-v", "error", "-i", str(candidate), "-af", ",".join(filters),
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", "-f", "wav",
        "-y", str(staged_wav),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode != 0:
            raise FoleyApprovalError(
                f"FFmpeg approval failed: {(result.stderr or result.stdout or 'no output').strip()}"
            )
        output_media = _inspect_approved_wav(staged_wav, duration)
        source = {
            "candidate_path": _recorded_path(sidecar.parent, candidate),
            "candidate_sha256": selected["media"]["sha256"],
            "candidate_size": selected["media"]["size"],
            "report_path": _recorded_path(sidecar.parent, report_path),
            "report_sha256": sha256_file(report_path),
        }
        provenance: dict[str, Any] = {
            "schema_version": APPROVED_ASSET_SCHEMA_VERSION,
            "approved_at": datetime.now(timezone.utc).isoformat(),
            "reviewer": reviewer,
            "source": source,
            "selection": {
                "candidate_index": selected["index"],
                "prompt": report["prompt"],
                "seed": selected["seed"],
                "model_revision": report["model"]["revision"],
                "runtime_revision": report["runtime"]["revision"],
            },
            "edit": {
                "trim_start_seconds": trim_start,
                "trim_end_seconds": trim_end,
                "fade_in_seconds": fade_in,
                "fade_out_seconds": fade_out,
            },
            "normalization": dict(NORMALIZATION_POLICY),
            "output": {
                "path": _recorded_path(sidecar.parent, output),
                **output_media,
            },
        }
        provenance["provenance_fingerprint"] = _canonical_sha256(
            _provenance_basis(provenance)
        )
        staged_sidecar.write_text(
            json.dumps(provenance, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        backup.mkdir()
        replaced: list[tuple[Path, Path]] = []
        published: list[Path] = []
        try:
            for destination in (output, sidecar):
                if destination.exists():
                    saved = backup / destination.name
                    os.replace(destination, saved)
                    replaced.append((saved, destination))
            os.replace(staged_wav, output)
            published.append(output)
            os.replace(staged_sidecar, sidecar)
            published.append(sidecar)
        except BaseException:
            for destination in published:
                destination.unlink(missing_ok=True)
            for saved, destination in reversed(replaced):
                if saved.exists():
                    os.replace(saved, destination)
            raise
        return sidecar
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def verify_approved_asset(sidecar: Path) -> Mapping[str, Any]:
    sidecar = sidecar.expanduser().resolve()
    try:
        provenance = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FoleyApprovalError(f"approved provenance is invalid: {exc}") from exc
    provenance = _require_keys(
        provenance,
        required={
            "schema_version", "approved_at", "reviewer", "source", "selection",
            "edit", "normalization", "output", "provenance_fingerprint",
        },
        allowed={
            "schema_version", "approved_at", "reviewer", "source", "selection",
            "edit", "normalization", "output", "provenance_fingerprint",
        },
        location="approved provenance",
    )
    if provenance["schema_version"] != APPROVED_ASSET_SCHEMA_VERSION:
        raise FoleyApprovalError("approved provenance schema version is unsupported")
    if provenance["normalization"] != NORMALIZATION_POLICY:
        raise FoleyApprovalError("approved normalization policy is unsupported")
    expected_fingerprint = _canonical_sha256(_provenance_basis(provenance))
    if provenance["provenance_fingerprint"] != expected_fingerprint:
        raise FoleyApprovalError("approved provenance fingerprint does not match")
    source = provenance["source"]
    selection = provenance["selection"]
    edit = provenance["edit"]
    output = provenance["output"]
    source = _require_keys(
        source,
        required={
            "candidate_path", "candidate_sha256", "candidate_size",
            "report_path", "report_sha256",
        },
        allowed={
            "candidate_path", "candidate_sha256", "candidate_size",
            "report_path", "report_sha256",
        },
        location="approved source",
    )
    _require_keys(
        selection,
        required={
            "candidate_index", "prompt", "seed", "model_revision",
            "runtime_revision",
        },
        allowed={
            "candidate_index", "prompt", "seed", "model_revision",
            "runtime_revision",
        },
        location="approved selection",
    )
    edit = _require_keys(
        edit,
        required={
            "trim_start_seconds", "trim_end_seconds", "fade_in_seconds",
            "fade_out_seconds",
        },
        allowed={
            "trim_start_seconds", "trim_end_seconds", "fade_in_seconds",
            "fade_out_seconds",
        },
        location="approved edit",
    )
    output = _require_keys(
        output,
        required={"path", "sha256", "size", "duration_seconds", "frames"},
        allowed={"path", "sha256", "size", "duration_seconds", "frames"},
        location="approved output",
    )
    candidate = _resolve_recorded_path(
        sidecar.parent, source.get("candidate_path"), "candidate_path"
    )
    report = _resolve_recorded_path(
        sidecar.parent, source.get("report_path"), "report_path"
    )
    output_path = _resolve_recorded_path(
        sidecar.parent, output.get("path"), "output path"
    )
    if not candidate.is_file() or sha256_file(candidate) != source.get("candidate_sha256"):
        raise FoleyApprovalError("approved source candidate checksum does not match")
    if not report.is_file() or sha256_file(report) != source.get("report_sha256"):
        raise FoleyApprovalError("approved candidate report checksum does not match")
    if not output_path.is_file() or sha256_file(output_path) != output.get("sha256"):
        raise FoleyApprovalError("approved output checksum does not match")
    try:
        expected_duration = (
            float(edit["trim_end_seconds"]) - float(edit["trim_start_seconds"])
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise FoleyApprovalError("approved edit has invalid trim bounds") from exc
    _inspect_approved_wav(output_path, expected_duration)
    return provenance
