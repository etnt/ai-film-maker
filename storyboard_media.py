"""Deterministic FFmpeg shot mixing and final video muxing."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from storyboard_audio import (
    AudioErrorCode,
    StoryboardAudioError,
    ValidationIssue,
    canonical_synthesis_fingerprint,
    inspect_wav,
    sha256_file,
)


MIX_SIDECAR_SCHEMA_VERSION = 1
MIX_POLICY_VERSION = 1
MIX_SAMPLE_RATE = 48_000
MIX_CHANNELS = 2
DEFAULT_TAIL_MARGIN_SECONDS = 0.25


@dataclass(frozen=True)
class MediaProbe:
    duration_seconds: float
    audio_streams: int
    video_streams: int


@dataclass(frozen=True)
class MediaBuildResult:
    output_path: Path
    sidecar_path: Path
    reused: bool


def _failure(code: AudioErrorCode, location: str, message: str) -> StoryboardAudioError:
    return StoryboardAudioError([ValidationIssue(code, location, message)])


def require_media_tools() -> tuple[str, str]:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise _failure(
            AudioErrorCode.MEDIA_TOOL_MISSING,
            "FFmpeg",
            "ffmpeg and ffprobe are required; install both and ensure they are on PATH",
        )
    return ffmpeg, ffprobe


def _run(command: Sequence[str], location: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(command), check=True, capture_output=True, text=True
        )
    except FileNotFoundError as exc:
        raise _failure(AudioErrorCode.MEDIA_TOOL_MISSING, location, str(exc)) from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or str(exc)).strip()
        raise _failure(
            AudioErrorCode.SYNTHESIS_FAILURE,
            location,
            f"media command failed: {detail}",
        ) from exc


def probe_media(path: Path) -> MediaProbe:
    """Return duration and stream counts from ffprobe JSON output."""
    _, ffprobe = require_media_tools()
    if not path.is_file():
        raise _failure(AudioErrorCode.INVALID_WAV, str(path), "media file does not exist")
    result = _run(
        [
            ffprobe,
            "-v", "error",
            "-show_entries", "format=duration:stream=codec_type",
            "-of", "json",
            str(path),
        ],
        str(path),
    )
    try:
        payload = json.loads(result.stdout)
        duration = float(payload["format"]["duration"])
        streams = payload.get("streams", [])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise _failure(
            AudioErrorCode.SYNTHESIS_FAILURE,
            str(path),
            f"ffprobe returned invalid metadata: {exc}",
        ) from exc
    return MediaProbe(
        duration_seconds=duration,
        audio_streams=sum(stream.get("codec_type") == "audio" for stream in streams),
        video_streams=sum(stream.get("codec_type") == "video" for stream in streams),
    )


def _configured_path(base: Path, value: object, location: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise _failure(AudioErrorCode.INVALID_SCHEMA, location, "must be a path")
    path = (base / value).resolve()
    if not path.is_relative_to(base.resolve()):
        raise _failure(AudioErrorCode.UNSAFE_PATH, location, "must remain inside the base directory")
    return path


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    temporary = path.with_name(path.name + ".part")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _sidecar_matches(path: Path, sidecar: Path, fingerprint: str) -> bool:
    if not path.is_file() or not sidecar.is_file():
        return False
    try:
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
        return (
            payload.get("schema_version") == MIX_SIDECAR_SCHEMA_VERSION
            and payload.get("fingerprint") == fingerprint
            and payload.get("output", {}).get("sha256") == sha256_file(path)
        )
    except (OSError, AttributeError, json.JSONDecodeError):
        return False


def _probe_matches(path: Path, duration: float, *, audio: int, video: int,
                   tolerance: float) -> bool:
    try:
        probe = probe_media(path)
    except StoryboardAudioError:
        return False
    return (
        probe.audio_streams == audio
        and probe.video_streams == video
        and abs(probe.duration_seconds - duration) <= tolerance
    )


def _shot_duration(shot: Mapping[str, Any]) -> float:
    value = shot.get("video", {}).get("duration")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise _failure(
            AudioErrorCode.INVALID_SCHEMA,
            f"shots.{shot.get('id', '?')}.video.duration",
            "must be a positive number for audio mixing",
        )
    return float(value)


def _dialogue_inputs(
    shot: Mapping[str, Any], base: Path, tail_margin: float
) -> list[dict[str, Any]]:
    duration = _shot_duration(shot)
    allow_overlap = bool(shot.get("audio", {}).get("allow_overlap", False))
    entries: list[dict[str, Any]] = []
    previous_end = 0.0
    for line in shot.get("dialogue", []):
        path = _configured_path(base, line.get("output_file"), f"{line.get('id')}.output_file")
        info = inspect_wav(path)
        start = float(line.get("start_seconds", 0))
        end = start + info.duration_seconds
        if not allow_overlap and start < previous_end:
            raise _failure(
                AudioErrorCode.TIMING_INVALID,
                str(line.get("id")),
                f"starts at {start:g}s before the previous line ends at {previous_end:.3f}s",
            )
        if end > duration - tail_margin:
            minimum = end + tail_margin
            raise _failure(
                AudioErrorCode.OUTPUT_TOO_LONG,
                str(line.get("id")),
                f"ends at {end:.3f}s; shot needs at least {minimum:.3f}s including the {tail_margin:g}s tail margin",
            )
        entries.append({
            "id": line.get("id"),
            "path": path,
            "sha256": sha256_file(path),
            "start_seconds": start,
            "duration_seconds": info.duration_seconds,
        })
        previous_end = max(previous_end, end)
    if not entries:
        raise _failure(
            AudioErrorCode.INVALID_SCHEMA,
            f"shots.{shot.get('id', '?')}.dialogue",
            "must contain at least one line for a managed shot mix",
        )
    return entries


def build_shot_mix(
    shot: Mapping[str, Any],
    base: Path,
    *,
    force: bool = False,
    tail_margin: float = DEFAULT_TAIL_MARGIN_SECONDS,
) -> MediaBuildResult:
    """Place dialogue and optional ambience on an exact-duration shot timeline."""
    ffmpeg, _ = require_media_tools()
    shot_id = str(shot.get("id", "?"))
    audio = shot.get("audio", {})
    if audio.get("mode") not in {"postproduction", "conditioned"}:
        raise _failure(
            AudioErrorCode.INVALID_AUDIO_MODE,
            f"shots.{shot_id}.audio.mode",
            "shot mixing requires postproduction or conditioned mode",
        )
    output = _configured_path(base, audio.get("mix_file"), f"shots.{shot_id}.audio.mix_file")
    sidecar = output.with_suffix(".json")
    duration = _shot_duration(shot)
    dialogue = _dialogue_inputs(shot, base, tail_margin)
    ambience_path = None
    ambience_value = audio.get("ambience_file")
    if ambience_value is not None:
        ambience_path = _configured_path(
            base, ambience_value, f"shots.{shot_id}.audio.ambience_file"
        )
        if not ambience_path.is_file():
            raise _failure(
                AudioErrorCode.INVALID_WAV, str(ambience_path), "ambience file does not exist"
            )

    fingerprint_inputs: dict[str, Any] = {
        "schema_version": MIX_SIDECAR_SCHEMA_VERSION,
        "mix_policy_version": MIX_POLICY_VERSION,
        "shot_id": shot_id,
        "duration_seconds": duration,
        "tail_margin_seconds": tail_margin,
        "allow_overlap": bool(audio.get("allow_overlap", False)),
        "dialogue": [
            {key: value for key, value in entry.items() if key != "path"}
            for entry in dialogue
        ],
        "ambience": None if ambience_path is None else {
            "path": str(ambience_path.relative_to(base.resolve())),
            "sha256": sha256_file(ambience_path),
        },
        "sample_rate_hz": MIX_SAMPLE_RATE,
        "channels": MIX_CHANNELS,
    }
    fingerprint = canonical_synthesis_fingerprint(fingerprint_inputs)
    if not force and _sidecar_matches(output, sidecar, fingerprint) \
            and _probe_matches(output, duration, audio=1, video=0, tolerance=0.03):
        return MediaBuildResult(output, sidecar, True)

    command = [ffmpeg, "-v", "error"]
    for entry in dialogue:
        command.extend(("-i", str(entry["path"])))
    if ambience_path is not None:
        command.extend(("-stream_loop", "-1", "-i", str(ambience_path)))

    filters: list[str] = []
    labels: list[str] = []
    for index, entry in enumerate(dialogue):
        delay_ms = round(float(entry["start_seconds"]) * 1_000)
        label = f"dialogue{index}"
        filters.append(
            f"[{index}:a]aresample={MIX_SAMPLE_RATE},"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"adelay={delay_ms}:all=1[{label}]"
        )
        labels.append(f"[{label}]")
    if ambience_path is not None:
        ambience_index = len(dialogue)
        filters.append(
            f"[{ambience_index}:a]aresample={MIX_SAMPLE_RATE},"
            "aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=duration={duration:g}[ambience]"
        )
        labels.append("[ambience]")
    filters.append(
        "".join(labels)
        + f"amix=inputs={len(labels)}:duration=longest:dropout_transition=0:normalize=0,"
        + f"alimiter=limit=0.95,apad,atrim=duration={duration:g}[mix]"
    )

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.stem + ".part" + output.suffix)
    command.extend((
        "-filter_complex", ";".join(filters),
        "-map", "[mix]",
        "-ar", str(MIX_SAMPLE_RATE),
        "-ac", str(MIX_CHANNELS),
        "-c:a", "pcm_s16le",
        "-f", "wav",
        "-y", str(temporary),
    ))
    try:
        _run(command, shot_id)
        probe = probe_media(temporary)
        if probe.audio_streams != 1 or abs(probe.duration_seconds - duration) > 0.03:
            raise _failure(
                AudioErrorCode.SYNTHESIS_FAILURE,
                shot_id,
                "shot mix does not contain one exact-duration audio stream",
            )
        os.replace(temporary, output)
    except BaseException:
        temporary.unlink(missing_ok=True)
        sidecar.unlink(missing_ok=True)
        raise

    payload = {
        **fingerprint_inputs,
        "fingerprint": fingerprint,
        "ffmpeg_argv": command,
        "output": {
            "path": str(output.relative_to(base.resolve())),
            "sha256": sha256_file(output),
            "duration_seconds": probe.duration_seconds,
            "sample_rate_hz": MIX_SAMPLE_RATE,
            "channels": MIX_CHANNELS,
        },
    }
    _atomic_json(sidecar, payload)
    return MediaBuildResult(output, sidecar, False)


def mux_shot_video(
    shot: Mapping[str, Any], base: Path, mix_path: Path, *, force: bool = False
) -> MediaBuildResult:
    """Mux a shot mix with its raw visual clip without re-encoding video."""
    ffmpeg, _ = require_media_tools()
    shot_id = str(shot.get("id", "?"))
    raw_video = _configured_path(
        base, shot.get("video", {}).get("output_file"), f"shots.{shot_id}.video.output_file"
    )
    output = _configured_path(
        base, shot.get("audio", {}).get("output_file"), f"shots.{shot_id}.audio.output_file"
    )
    if raw_video == output:
        raise _failure(
            AudioErrorCode.INVALID_SCHEMA,
            f"shots.{shot_id}.audio.output_file",
            "must differ from the raw video output_file",
        )
    if not raw_video.is_file() or not mix_path.is_file():
        missing = raw_video if not raw_video.is_file() else mix_path
        raise _failure(AudioErrorCode.SYNTHESIS_FAILURE, str(missing), "media input does not exist")
    duration = _shot_duration(shot)
    if not _probe_matches(raw_video, duration, audio=0, video=1, tolerance=0.1):
        raise _failure(
            AudioErrorCode.OUTPUT_TOO_LONG,
            str(raw_video),
            "raw clip must contain one video stream, no audio stream, and the shot duration",
        )
    if not _probe_matches(mix_path, duration, audio=1, video=0, tolerance=0.03):
        raise _failure(
            AudioErrorCode.SYNTHESIS_FAILURE,
            str(mix_path),
            "shot mix must contain one exact-duration audio stream",
        )
    sidecar = output.with_suffix(".json")
    inputs = {
        "schema_version": MIX_SIDECAR_SCHEMA_VERSION,
        "mux_policy_version": 1,
        "shot_id": shot_id,
        "duration_seconds": duration,
        "raw_video_sha256": sha256_file(raw_video),
        "mix_sha256": sha256_file(mix_path),
    }
    fingerprint = canonical_synthesis_fingerprint(inputs)
    if not force and _sidecar_matches(output, sidecar, fingerprint) \
            and _probe_matches(output, duration, audio=1, video=1, tolerance=0.1):
        return MediaBuildResult(output, sidecar, True)

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.stem + ".part" + output.suffix)
    command = [
        ffmpeg, "-v", "error", "-i", str(raw_video), "-i", str(mix_path),
        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
        "-t", f"{duration:g}", "-movflags", "+faststart", "-y", str(temporary),
    ]
    try:
        _run(command, shot_id)
        probe = probe_media(temporary)
        if probe.video_streams != 1 or probe.audio_streams != 1 \
                or abs(probe.duration_seconds - duration) > 0.1:
            raise _failure(
                AudioErrorCode.SYNTHESIS_FAILURE,
                shot_id,
                "final clip must contain one video stream, one audio stream, and the shot duration",
            )
        os.replace(temporary, output)
    except BaseException:
        temporary.unlink(missing_ok=True)
        sidecar.unlink(missing_ok=True)
        raise

    payload = {
        **inputs,
        "fingerprint": fingerprint,
        "ffmpeg_argv": command,
        "output": {
            "path": str(output.relative_to(base.resolve())),
            "sha256": sha256_file(output),
            "duration_seconds": probe.duration_seconds,
            "video_streams": probe.video_streams,
            "audio_streams": probe.audio_streams,
        },
    }
    _atomic_json(sidecar, payload)
    return MediaBuildResult(output, sidecar, False)
