"""Pinned Stable Audio 3 MLX runtime and candidate-generation helpers."""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import struct
import subprocess
import sys
import tempfile
import time
import wave
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping


INSTALLATION_SCHEMA_VERSION = 1
CANDIDATE_REPORT_SCHEMA_VERSION = 1
RUNTIME_REPOSITORY = "https://github.com/Stability-AI/stable-audio-3.git"
RUNTIME_REVISION = "779434a908193105335fd8d833418603625b2859"
WEIGHT_REPOSITORY = "stabilityai/stable-audio-3-optimized"
WEIGHT_REVISION = "da6edc54ddba10bfd79a077102ded687f80e882b"
MODEL_LICENSE = "Stability AI Community License"
PYTHON_VERSION = "3.11.5"
MLX_VERSION = "0.32.2"
DEPENDENCY_VERSIONS = {
    "mlx": MLX_VERSION,
    "numpy": "2.4.6",
    "sentencepiece": "0.2.2",
    "huggingface_hub": "1.30.0",
    "soundfile": "0.14.0",
}
WEIGHT_FILES = (
    "MLX/dit_sm-sfx_f16.npz",
    "MLX/same_s_decoder_f32.npz",
    "MLX/same_s_encoder_f32.npz",
    "MLX/t5gemma_f16.npz",
)


class StableAudio3Error(Exception):
    """Raised when setup or candidate generation cannot proceed safely."""


@dataclass(frozen=True)
class StableAudio3Installation:
    root: Path
    runtime: Path
    python: Path
    manifest_path: Path
    manifest: Mapping[str, object]


def default_cache_root() -> Path:
    override = os.environ.get("AI_FILM_MAKER_CACHE")
    if override:
        return Path(override).expanduser() / "stable-audio-3-mlx"
    return Path.home() / "Library" / "Caches" / "ai-film-maker" / "stable-audio-3-mlx"


def installation_directory(cache_root: Path | None = None) -> Path:
    root = default_cache_root() if cache_root is None else cache_root.expanduser()
    return root / RUNTIME_REVISION


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def runtime_manifest_sha256(runtime: Path) -> str:
    digest = hashlib.sha256()
    ignored_roots = {".venv", "models", "output", "__pycache__"}
    for path in sorted(entry for entry in runtime.rglob("*") if entry.is_file()):
        relative = path.relative_to(runtime)
        if relative.parts[0] in ignored_roots or path.suffix == ".pyc":
            continue
        digest.update(relative.as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(sha256_file(path).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _safe_relative(root: Path, value: object, field: str) -> Path:
    if not isinstance(value, str) or not value:
        raise StableAudio3Error(f"installation manifest {field} must be a path")
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts:
        raise StableAudio3Error(f"installation manifest {field} is unsafe: {value}")
    return root / relative


def load_installation(
    cache_root: Path | None = None,
    *,
    expected_platform: str | None = None,
    expected_architecture: str | None = None,
) -> StableAudio3Installation:
    root = installation_directory(cache_root)
    manifest_path = root / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise StableAudio3Error(
            f"Stable Audio 3 MLX is not installed at {root}; "
            "run tools/setup_stable_audio_3_mlx.py"
        ) from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise StableAudio3Error(f"invalid installation manifest: {exc}") from exc
    if not isinstance(manifest, dict):
        raise StableAudio3Error("installation manifest must be a JSON object")
    expected = {
        "schema_version": INSTALLATION_SCHEMA_VERSION,
        "runtime_revision": RUNTIME_REVISION,
        "weight_repository": WEIGHT_REPOSITORY,
        "weight_revision": WEIGHT_REVISION,
        "mlx_version": MLX_VERSION,
        "python_version": PYTHON_VERSION,
        "dependencies": DEPENDENCY_VERSIONS,
    }
    for field, value in expected.items():
        if manifest.get(field) != value:
            raise StableAudio3Error(
                f"installation manifest {field} mismatch: expected {value!r}, "
                f"got {manifest.get(field)!r}"
            )
    host_platform = sys.platform if expected_platform is None else expected_platform
    host_architecture = platform.machine() \
        if expected_architecture is None else expected_architecture
    if manifest.get("platform") != host_platform \
            or manifest.get("architecture") != host_architecture:
        raise StableAudio3Error(
            "installation host mismatch: expected "
            f"{host_platform}/{host_architecture}, got "
            f"{manifest.get('platform')}/{manifest.get('architecture')}"
        )
    runtime = _safe_relative(root, manifest.get("runtime"), "runtime")
    python = _safe_relative(root, manifest.get("python"), "python")
    required_runtime = (runtime / "scripts" / "sa3_mlx.py", runtime / "requirements.txt")
    for path in (*required_runtime, python):
        if not path.is_file():
            raise StableAudio3Error(f"installation artifact is missing: {path}")
    if runtime_manifest_sha256(runtime) != manifest.get("runtime_manifest_sha256"):
        raise StableAudio3Error("installed runtime failed integrity validation")
    artifacts = manifest.get("weights")
    if not isinstance(artifacts, list) or len(artifacts) != len(WEIGHT_FILES):
        raise StableAudio3Error("installation manifest has an invalid weight inventory")
    expected_paths = {path.removeprefix("MLX/") for path in WEIGHT_FILES}
    actual_paths: set[str] = set()
    for item in artifacts:
        if not isinstance(item, dict):
            raise StableAudio3Error("installation weight entry must be an object")
        path = _safe_relative(runtime / "models" / "mlx", item.get("path"), "weights.path")
        actual_paths.add(str(item.get("path")))
        if not path.is_file():
            raise StableAudio3Error(f"installed weight is missing: {path}")
        if path.stat().st_size != item.get("size") or sha256_file(path) != item.get("sha256"):
            raise StableAudio3Error(f"installed weight failed integrity validation: {path}")
    if actual_paths != expected_paths:
        raise StableAudio3Error("installation manifest contains the wrong weight bundle")
    return StableAudio3Installation(root, runtime, python, manifest_path, manifest)


def inspect_pcm16_wav(path: Path, expected_seconds: float) -> dict[str, object]:
    try:
        with wave.open(str(path), "rb") as source:
            channels = source.getnchannels()
            sample_width = source.getsampwidth()
            sample_rate = source.getframerate()
            frame_count = source.getnframes()
            compression = source.getcomptype()
            frames = source.readframes(frame_count)
    except (OSError, EOFError, wave.Error) as exc:
        raise StableAudio3Error(f"generated WAV is unreadable: {path}: {exc}") from exc
    if channels != 2 or sample_width != 2 or sample_rate != 44_100 \
            or compression != "NONE":
        raise StableAudio3Error(
            f"generated WAV must be stereo 44.1 kHz PCM16: {path}"
        )
    duration = frame_count / sample_rate
    if abs(duration - expected_seconds) > 1 / sample_rate:
        raise StableAudio3Error(
            f"generated WAV duration mismatch: expected {expected_seconds:g}s, "
            f"got {duration:.6f}s"
        )
    samples = struct.unpack(f"<{len(frames) // 2}h", frames)
    peak = max((abs(sample) for sample in samples), default=0)
    clipped = sum(abs(sample) >= 32767 for sample in samples)
    peak_dbfs = -math.inf if peak == 0 else 20 * math.log10(peak / 32768)
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "sample_width_bits": sample_width * 8,
        "frames": frame_count,
        "duration_seconds": duration,
        "peak_dbfs": None if not math.isfinite(peak_dbfs) else round(peak_dbfs, 6),
        "clipped_samples": clipped,
        "clipped_sample_percent": round(clipped * 100 / len(samples), 9) if samples else 0.0,
        "sha256": sha256_file(path),
        "size": path.stat().st_size,
    }


def _peak_memory_bytes(stats_path: Path) -> int | None:
    if not stats_path.is_file():
        return None
    for line in stats_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "maximum resident set size" in line:
            try:
                return int(line.strip().split()[0])
            except (ValueError, IndexError):
                return None
    return None


def generate_candidates(
    *,
    prompt: str,
    output_dir: Path,
    seed: int,
    candidates: int = 3,
    seconds: float = 5.0,
    steps: int = 8,
    cfg: float = 1.0,
    cache_root: Path | None = None,
    timeout_seconds: float = 300.0,
) -> Path:
    prompt = prompt.strip()
    if not prompt or "\n" in prompt:
        raise StableAudio3Error("prompt must be one non-empty line describing one event")
    if isinstance(candidates, bool) or not isinstance(candidates, int) \
            or not 1 <= candidates <= 20:
        raise StableAudio3Error("candidates must be an integer between 1 and 20")
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0 \
            or seed + candidates - 1 > 2 ** 32 - 1:
        raise StableAudio3Error("candidate seeds must be between 0 and 4294967295")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) \
            or not math.isfinite(seconds) or not 1 <= float(seconds) <= 30:
        raise StableAudio3Error("seconds must be between 1 and 30")
    if isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= 100:
        raise StableAudio3Error("steps must be an integer between 1 and 100")
    if isinstance(cfg, bool) or not isinstance(cfg, (int, float)) \
            or not math.isfinite(cfg) or not 0 <= float(cfg) <= 10:
        raise StableAudio3Error("cfg must be between 0 and 10")
    output_dir = output_dir.expanduser().resolve()
    if output_dir.exists():
        raise StableAudio3Error(f"candidate output already exists: {output_dir}")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    installation = load_installation(cache_root)
    staging = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}-", dir=output_dir.parent))
    report_candidates = []
    try:
        for index in range(candidates):
            candidate_seed = seed + index
            filename = f"candidate-{index + 1:02d}.wav"
            output = staging / filename
            stats = staging / f"candidate-{index + 1:02d}.time.txt"
            runtime_command = [
                str(installation.python),
                "scripts/sa3_mlx.py",
                "--prompt", prompt,
                "--dit", "sm-sfx",
                "--decoder", "same-s",
                "--seconds", f"{float(seconds):g}",
                "--steps", str(steps),
                "--seed", str(candidate_seed),
                "--cfg", f"{float(cfg):g}",
                "--out", str(output),
            ]
            command = runtime_command
            if sys.platform == "darwin" and Path("/usr/bin/time").is_file():
                command = ["/usr/bin/time", "-l", "-o", str(stats), *runtime_command]
            environment = dict(os.environ)
            environment["HF_HUB_DISABLE_XET"] = "1"
            started = time.monotonic()
            try:
                result = subprocess.run(
                    command,
                    cwd=installation.runtime,
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                )
            except subprocess.TimeoutExpired as exc:
                raise StableAudio3Error(
                    f"candidate {index + 1} timed out after {timeout_seconds:g}s"
                ) from exc
            elapsed = time.monotonic() - started
            if result.returncode != 0:
                detail = result.stderr.strip() or result.stdout.strip() or "no output"
                raise StableAudio3Error(
                    f"candidate {index + 1} failed with exit code "
                    f"{result.returncode}: {detail[-2000:]}"
                )
            media = inspect_pcm16_wav(output, float(seconds))
            report_candidates.append({
                "index": index + 1,
                "file": filename,
                "seed": candidate_seed,
                "elapsed_seconds": round(elapsed, 6),
                "peak_memory_bytes": _peak_memory_bytes(stats),
                "media": media,
            })
            stats.unlink(missing_ok=True)
        report = {
            "schema_version": CANDIDATE_REPORT_SCHEMA_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "prompt": prompt,
            "runtime": {
                "repository": RUNTIME_REPOSITORY,
                "revision": RUNTIME_REVISION,
                "python_version": installation.manifest.get("python_version"),
                "mlx_version": installation.manifest.get("mlx_version"),
                "installation_manifest_sha256": sha256_file(installation.manifest_path),
            },
            "model": {
                "repository": WEIGHT_REPOSITORY,
                "revision": WEIGHT_REVISION,
                "dit": "sm-sfx",
                "decoder": "same-s",
                "license": MODEL_LICENSE,
            },
            "settings": {
                "seconds": float(seconds),
                "steps": steps,
                "cfg": float(cfg),
                "base_seed": seed,
                "candidate_count": candidates,
                "negative_prompt": None,
                "dit_dtype": "fp16",
            },
            "candidates": report_candidates,
        }
        (staging / "report.json").write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        os.replace(staging, output_dir)
        return output_dir / "report.json"
    except BaseException:
        for child in staging.iterdir():
            child.unlink(missing_ok=True)
        staging.rmdir()
        raise
