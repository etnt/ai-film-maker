#!/usr/bin/env python3
"""Build and exercise Pocket TTS Raven twice with one consented voice."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import re
import shutil
import struct
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PINNED_RAVEN_REVISION = "abd26158ab50f954616eaf42296b09c4856489d7"
PINNED_DR_LIBS_REVISION = "cd99e2cca5ccb48f8d000f1cd844424dcdbbaf59"
DR_LIBS_REPOSITORY = "https://github.com/mackron/dr_libs.git"
DEFAULT_TEXT = "The road ahead is more dangerous than it looks."
EXPECTED_SAMPLE_RATE = 24_000
MIN_REFERENCE_SECONDS = 6.0
MAX_REFERENCE_SECONDS = 15.0


class SmokeTestError(RuntimeError):
    """A Phase 0 prerequisite or validation failed."""


def log(message: str) -> None:
    print(f"[raven-phase0] {message}", flush=True)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_command(
    command: list[str],
    *,
    cwd: Path | None = None,
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    log("+ " + " ".join(command))
    return subprocess.run(
        command,
        cwd=cwd,
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )


def require_command(name: str) -> str:
    resolved = shutil.which(name)
    if resolved is None:
        raise SmokeTestError(f"required command is not installed: {name}")
    return resolved


def git_output(raven_dir: Path, *arguments: str) -> str:
    result = run_command(
        ["git", "-C", str(raven_dir), *arguments], capture=True
    )
    return result.stdout.strip()


def validate_checkout(raven_dir: Path, allow_dirty: bool) -> dict[str, Any]:
    if not (raven_dir / "CMakeLists.txt").is_file():
        raise SmokeTestError(f"not a Pocket TTS Raven checkout: {raven_dir}")

    revision = git_output(raven_dir, "rev-parse", "HEAD")
    if revision != PINNED_RAVEN_REVISION:
        raise SmokeTestError(
            "Raven checkout is at "
            f"{revision}, expected pinned revision {PINNED_RAVEN_REVISION}"
        )

    source_status = git_output(
        raven_dir,
        "status",
        "--short",
        "--untracked-files=all",
        "--",
        ".",
        ":(exclude)models/**",
    )
    if source_status and not allow_dirty:
        raise SmokeTestError(
            "Raven checkout has uncommitted changes; use --allow-dirty only for "
            "an intentional local experiment"
        )
    model_status = git_output(
        raven_dir, "status", "--short", "--untracked-files=all", "--", "models"
    )
    return {
        "revision": revision,
        "source_dirty": bool(source_status),
        "source_status": source_status,
        "model_status": model_status,
    }


def validate_host() -> dict[str, str]:
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise SmokeTestError(
            "Phase 0 currently supports only macOS arm64; "
            f"found {platform.system()} {platform.machine()}"
        )

    cmake = require_command("cmake")
    uv = require_command("uv")
    clang = run_command(["xcrun", "--find", "clang++"], capture=True).stdout.strip()
    cmake_version = run_command([cmake, "--version"], capture=True).stdout.splitlines()[0]
    uv_version = run_command([uv, "--version"], capture=True).stdout.strip()
    return {
        "os": platform.platform(),
        "architecture": platform.machine(),
        "cmake": cmake_version,
        "uv": uv_version,
        "clang++": clang,
    }


def inspect_wav(path: Path, *, reference: bool = False) -> dict[str, Any]:
    if not path.is_file() or path.stat().st_size <= 44:
        raise SmokeTestError(f"missing or empty WAV file: {path}")

    payload = path.read_bytes()
    if payload[:4] != b"RIFF" or payload[8:12] != b"WAVE":
        raise SmokeTestError(f"not a RIFF/WAVE file: {path}")

    audio_format = channels = sample_rate = bits_per_sample = block_align = 0
    audio_data = b""
    offset = 12
    while offset + 8 <= len(payload):
        chunk_id = payload[offset : offset + 4]
        chunk_size = struct.unpack_from("<I", payload, offset + 4)[0]
        body_start = offset + 8
        body_end = body_start + chunk_size
        if body_end > len(payload):
            raise SmokeTestError(f"truncated WAV chunk in {path}")
        if chunk_id == b"fmt ":
            if chunk_size < 16:
                raise SmokeTestError(f"invalid WAV fmt chunk in {path}")
            (
                audio_format,
                channels,
                sample_rate,
                _,
                block_align,
                bits_per_sample,
            ) = struct.unpack_from("<HHIIHH", payload, body_start)
            if audio_format == 0xFFFE and chunk_size >= 40:
                audio_format = struct.unpack_from("<H", payload, body_start + 24)[0]
        elif chunk_id == b"data":
            audio_data = payload[body_start:body_end]
        offset = body_end + (chunk_size % 2)

    if not audio_data or not all((channels, sample_rate, bits_per_sample, block_align)):
        raise SmokeTestError(f"WAV is missing valid fmt or data chunks: {path}")
    if audio_format not in (1, 3):
        raise SmokeTestError(f"unsupported WAV format {audio_format} in {path}")
    if len(audio_data) % block_align != 0:
        raise SmokeTestError(f"WAV data is not frame-aligned: {path}")

    frame_count = len(audio_data) // block_align
    sample_width = bits_per_sample // 8
    if audio_format == 3:
        if bits_per_sample != 32:
            raise SmokeTestError(f"unsupported float WAV bit depth in {path}")
        samples = struct.iter_unpack("<f", audio_data)
        if any(not math.isfinite(sample[0]) for sample in samples):
            raise SmokeTestError(f"WAV contains non-finite float samples: {path}")

    duration = frame_count / sample_rate if sample_rate else 0.0
    details = {
        "path": str(path),
        "sha256": sha256_file(path),
        "bytes": path.stat().st_size,
        "channels": channels,
        "sample_width_bytes": sample_width,
        "sample_format": "float" if audio_format == 3 else "pcm_integer",
        "wav_format_code": audio_format,
        "sample_rate_hz": sample_rate,
        "frame_count": frame_count,
        "duration_seconds": round(duration, 6),
    }

    if reference:
        if not MIN_REFERENCE_SECONDS <= duration <= MAX_REFERENCE_SECONDS:
            raise SmokeTestError(
                f"reference WAV must contain {MIN_REFERENCE_SECONDS:.0f}-"
                f"{MAX_REFERENCE_SECONDS:.0f} seconds of speech; found "
                f"{duration:.2f} seconds"
            )
    else:
        if channels != 1 or sample_rate != EXPECTED_SAMPLE_RATE:
            raise SmokeTestError(
                f"Raven output must be mono {EXPECTED_SAMPLE_RATE} Hz; found "
                f"{channels} channel(s) at {sample_rate} Hz in {path}"
            )
        if (audio_format, bits_per_sample) not in ((1, 16), (3, 32)):
            raise SmokeTestError(
                "Raven output must be PCM16 or IEEE float32 WAV; found "
                f"format {audio_format} at {bits_per_sample} bits"
            )
    return details


def directory_bytes(path: Path) -> int:
    return sum(
        entry.stat().st_size
        for entry in path.rglob("*")
        if entry.is_file() and not entry.is_symlink()
    )


def model_manifest(models_dir: Path) -> dict[str, Any]:
    required = [
        models_dir / "tokenizer.model",
        models_dir / "bos_before_voice.npy",
    ]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise SmokeTestError("prepared Raven models are incomplete: " + ", ".join(missing))

    files = []
    aggregate = hashlib.sha256()
    for path in sorted(entry for entry in models_dir.rglob("*") if entry.is_file()):
        relative = path.relative_to(models_dir).as_posix()
        digest = sha256_file(path)
        size = path.stat().st_size
        files.append({"path": relative, "bytes": size, "sha256": digest})
        aggregate.update(relative.encode("utf-8"))
        aggregate.update(b"\0")
        aggregate.update(digest.encode("ascii"))
        aggregate.update(b"\n")
    return {
        "path": str(models_dir),
        "bytes": directory_bytes(models_dir),
        "manifest_sha256": aggregate.hexdigest(),
        "files": files,
    }


def ensure_dr_libs(workspace: Path) -> Path:
    """Fetch Raven's raw dr_libs pin without its incompatible shallow clone."""
    checkout = workspace / "dependencies" / "dr_libs"
    if not (checkout / ".git").is_dir():
        checkout.mkdir(parents=True, exist_ok=True)
        run_command(["git", "-C", str(checkout), "init", "--quiet"])
        run_command(
            [
                "git",
                "-C",
                str(checkout),
                "remote",
                "add",
                "origin",
                DR_LIBS_REPOSITORY,
            ]
        )

    current = git_output(checkout, "rev-parse", "HEAD") if (checkout / "dr_wav.h").is_file() else ""
    if current != PINNED_DR_LIBS_REVISION:
        run_command(
            [
                "git",
                "-C",
                str(checkout),
                "fetch",
                "--depth=1",
                "origin",
                PINNED_DR_LIBS_REVISION,
            ]
        )
        run_command(
            [
                "git",
                "-C",
                str(checkout),
                "checkout",
                "--detach",
                "--force",
                "FETCH_HEAD",
            ]
        )

    revision = git_output(checkout, "rev-parse", "HEAD")
    if revision != PINNED_DR_LIBS_REVISION:
        raise SmokeTestError(
            f"dr_libs checkout is at {revision}, expected {PINNED_DR_LIBS_REVISION}"
        )
    return checkout


def build_raven(raven_dir: Path, workspace: Path) -> Path:
    build_dir = workspace / "build"
    bin_dir = workspace / "bin"
    dr_libs_dir = ensure_dr_libs(workspace)
    run_command(
        [
            require_command("cmake"),
            "-S",
            str(raven_dir),
            "-B",
            str(build_dir),
            "-DCMAKE_BUILD_TYPE=Release",
            f"-DPTT_OUTPUT_DIR={bin_dir}",
            f"-DFETCHCONTENT_SOURCE_DIR_DR_LIBS={dr_libs_dir}",
        ]
    )
    run_command(
        [require_command("cmake"), "--build", str(build_dir), "--parallel"]
    )
    executable = bin_dir / "pocket-tts"
    if not executable.is_file():
        raise SmokeTestError(f"build completed without expected executable: {executable}")
    return executable


def prepare_models(raven_dir: Path) -> None:
    script = raven_dir / "tools" / "prepare_models.sh"
    if not script.is_file():
        raise SmokeTestError(f"model preparation script is missing: {script}")
    run_command([str(script)], cwd=raven_dir)


def remove_voice_cache(voices_dir: Path, stem: str) -> None:
    cache_dir = voices_dir / ".cache"
    for suffix in ("emb", "kv"):
        path = cache_dir / f"{stem}.{suffix}"
        if path.exists():
            path.unlink()


def cache_details(voices_dir: Path, stem: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for suffix in ("emb", "kv"):
        path = voices_dir / ".cache" / f"{stem}.{suffix}"
        if not path.is_file() or path.stat().st_size == 0:
            raise SmokeTestError(f"Raven did not create expected voice cache: {path}")
        result[suffix] = {
            "path": str(path),
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "modified_ns": path.stat().st_mtime_ns,
        }
    return result


def parse_peak_rss(stderr: str) -> int | None:
    match = re.search(r"(\d+)\s+maximum resident set size", stderr)
    return int(match.group(1)) if match else None


def parse_first_audio_millis(profile_text: str) -> float | None:
    patterns = (
        r"first\s+chunk\s+latency[^\d]*(\d+(?:\.\d+)?)\s*ms",
        r"first\s+audio[^\d]*(\d+(?:\.\d+)?)\s*ms",
        r"time\s+to\s+first[^\d]*(\d+(?:\.\d+)?)\s*ms",
    )
    for pattern in patterns:
        match = re.search(pattern, profile_text, flags=re.IGNORECASE)
        if match:
            return float(match.group(1))
    return None


def parse_profile_seconds(profile_text: str, pattern: str) -> float | None:
    match = re.search(pattern, profile_text, flags=re.IGNORECASE)
    return float(match.group(1)) if match else None


def synthesize(
    executable: Path,
    models_dir: Path,
    voices_dir: Path,
    voice_name: str,
    text: str,
    output_path: Path,
    log_path: Path,
) -> dict[str, Any]:
    command = [
        "/usr/bin/time",
        "-l",
        str(executable),
        "--profile",
        "--models-dir",
        str(models_dir),
        "--voices-dir",
        str(voices_dir),
        "--tokenizer",
        str(models_dir / "tokenizer.model"),
        text,
        voice_name,
        str(output_path),
    ]
    log("+ " + " ".join(command))
    started = time.perf_counter()
    result = subprocess.run(command, text=True, capture_output=True)
    elapsed = time.perf_counter() - started
    combined_log = result.stdout + result.stderr
    log_path.write_text(combined_log, encoding="utf-8")
    if result.returncode != 0:
        raise SmokeTestError(
            f"Raven synthesis failed with exit code {result.returncode}; see {log_path}"
        )

    audio = inspect_wav(output_path)
    audio_seconds = audio["duration_seconds"]
    return {
        "command": command,
        "wall_seconds": round(elapsed, 6),
        "peak_rss_bytes": parse_peak_rss(result.stderr),
        "first_audio_millis": parse_first_audio_millis(combined_log),
        "model_load_seconds": parse_profile_seconds(
            combined_log, r"Loaded\s+in\s+(\d+(?:\.\d+)?)\s*s"
        ),
        "native_generation_seconds": parse_profile_seconds(
            combined_log, r"audio\s+in\s+(\d+(?:\.\d+)?)\s*s"
        ),
        "real_time_factor": round(elapsed / audio_seconds, 6),
        "audio": audio,
        "log": str(log_path),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the Pocket TTS Raven Phase 0 macOS arm64 smoke test."
    )
    parser.add_argument(
        "--raven-dir",
        type=Path,
        required=True,
        help="Pinned Pocket TTS Raven source checkout.",
    )
    parser.add_argument(
        "--voice",
        type=Path,
        required=True,
        help="Consented 6-15 second reference WAV.",
    )
    parser.add_argument("--voice-id", default="phase0-voice", help="Safe cache filename stem.")
    parser.add_argument("--text", default=DEFAULT_TEXT, help="Text synthesized on both runs.")
    parser.add_argument(
        "--workspace",
        type=Path,
        default=Path(__file__).resolve().parent / "workspace",
        help="Generated build, cache, audio, and report directory.",
    )
    parser.add_argument(
        "--models-dir",
        type=Path,
        help="Prepared model directory; defaults to <raven-dir>/models.",
    )
    parser.add_argument(
        "--prepare-models",
        action="store_true",
        help="Run Raven's hash-verified model preparation before synthesis.",
    )
    parser.add_argument(
        "--skip-build",
        action="store_true",
        help="Reuse <workspace>/bin/pocket-tts instead of building.",
    )
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="Allow an intentionally modified Raven checkout and record that state.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    raven_dir = args.raven_dir.expanduser().resolve()
    voice = args.voice.expanduser().resolve()
    workspace = args.workspace.expanduser().resolve()
    models_dir = (
        args.models_dir.expanduser().resolve()
        if args.models_dir
        else raven_dir / "models"
    )

    try:
        host = validate_host()
        checkout = validate_checkout(raven_dir, args.allow_dirty)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.voice_id):
            raise SmokeTestError(
                "--voice-id must start with an alphanumeric character and contain "
                "only letters, numbers, dot, underscore, or hyphen"
            )
        if not voice.is_file():
            raise SmokeTestError(f"reference voice does not exist: {voice}")
        reference = inspect_wav(voice, reference=True)

        workspace.mkdir(parents=True, exist_ok=True)
        if args.prepare_models:
            prepare_models(raven_dir)
        models = model_manifest(models_dir)

        executable = workspace / "bin" / "pocket-tts"
        if not args.skip_build:
            executable = build_raven(raven_dir, workspace)
        elif not executable.is_file():
            raise SmokeTestError(f"--skip-build executable is missing: {executable}")

        voices_dir = workspace / "voices"
        generated_dir = workspace / "generated"
        logs_dir = workspace / "logs"
        for directory in (voices_dir, generated_dir, logs_dir):
            directory.mkdir(parents=True, exist_ok=True)

        staged_voice = voices_dir / f"{args.voice_id}.wav"
        shutil.copyfile(voice, staged_voice)
        remove_voice_cache(voices_dir, args.voice_id)

        cold = synthesize(
            executable,
            models_dir,
            voices_dir,
            staged_voice.name,
            args.text,
            generated_dir / "cold.wav",
            logs_dir / "cold.log",
        )
        cold_cache = cache_details(voices_dir, args.voice_id)
        warm = synthesize(
            executable,
            models_dir,
            voices_dir,
            staged_voice.name,
            args.text,
            generated_dir / "warm.wav",
            logs_dir / "warm.log",
        )
        warm_cache = cache_details(voices_dir, args.voice_id)

        cache_changed = any(
            cold_cache[key][field] != warm_cache[key][field]
            for key in ("emb", "kv")
            for field in ("sha256", "modified_ns")
        )
        if cache_changed:
            raise SmokeTestError("Raven voice cache changed unexpectedly on the warm run")

        report = {
            "schema_version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "status": "awaiting_manual_listening_review",
            "manual_review": {
                "cold_intelligible": None,
                "warm_intelligible": None,
                "speaker_similarity_acceptable": None,
                "notes": "Listen to generated/cold.wav and generated/warm.wav.",
            },
            "host": host,
            "raven": {
                **checkout,
                "source_dir": str(raven_dir),
                "executable": str(executable),
                "executable_sha256": sha256_file(executable),
            },
            "models": models,
            "reference": reference,
            "voice_id": args.voice_id,
            "text": args.text,
            "cold_run": cold,
            "warm_run": warm,
            "voice_cache": warm_cache,
            "warm_wall_speedup": round(
                cold["wall_seconds"] / warm["wall_seconds"], 6
            ),
        }
        report_path = workspace / "report.json"
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        log(f"automated checks passed; report: {report_path}")
        log("manual gate: listen to generated/cold.wav and generated/warm.wav")
        return 0
    except (SmokeTestError, subprocess.CalledProcessError, OSError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())