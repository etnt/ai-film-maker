"""Deterministic FFmpeg shot mixing and final video muxing."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from storyboard_audio import (
    ACOUSTIC_CONTROL_RANGES,
    AudioErrorCode,
    MAX_MIX_GAIN_DB,
    MIN_MIX_GAIN_DB,
    StoryboardAudioError,
    ValidationIssue,
    canonical_synthesis_fingerprint,
    inspect_wav,
    sha256_file,
    speech_delivery,
    speech_speaker,
)


MIX_SIDECAR_SCHEMA_VERSION = 1
MIX_POLICY_VERSION = 6
MIX_SAMPLE_RATE = 48_000
MIX_CHANNELS = 2
DEFAULT_TAIL_MARGIN_SECONDS = 0.25
RAW_VIDEO_UNDERRUN_TOLERANCE_SECONDS = 0.1
RAW_VIDEO_OVERRUN_TOLERANCE_SECONDS = 0.5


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
            list(command), check=True, capture_output=True, text=True,
            stdin=subprocess.DEVNULL,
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
        configured_end = line.get("end_seconds")
        if configured_end is not None:
            if isinstance(configured_end, bool) \
                    or not isinstance(configured_end, (int, float)) \
                    or not math.isfinite(configured_end) \
                    or configured_end <= start or configured_end > duration:
                raise _failure(
                    AudioErrorCode.TIMING_INVALID,
                    f"{line.get('id')}.end_seconds",
                    "must be after start_seconds and no later than the shot end",
                )
            effective_duration = min(info.duration_seconds, float(configured_end) - start)
        else:
            effective_duration = info.duration_seconds
        end = start + effective_duration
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
            "speaker": speech_speaker(line),
            "delivery": speech_delivery(line),
            "path": path,
            "sha256": sha256_file(path),
            "start_seconds": start,
            "end_seconds": None if configured_end is None else float(configured_end),
            "source_duration_seconds": info.duration_seconds,
            "duration_seconds": effective_duration,
            "gain_db": _mix_gain(line.get("gain_db", 0.0), f"{line.get('id')}.gain_db"),
            **_acoustic_controls(line, str(line.get("id"))),
        })
        previous_end = max(previous_end, end)
    return entries


def _mix_gain(value: object, location: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) \
            or not MIN_MIX_GAIN_DB <= float(value) <= MAX_MIX_GAIN_DB:
        raise _failure(
            AudioErrorCode.INVALID_SCHEMA,
            location,
            f"must be a finite number between {MIN_MIX_GAIN_DB:g} and {MAX_MIX_GAIN_DB:g} dB",
        )
    return float(value)


def _acoustic_controls(source: Mapping[str, Any], location: str,
                       *, prefix: str = "") -> dict[str, float]:
    controls: dict[str, float] = {}
    room_size = source.get(f"{prefix}room_size", 0.0)
    legacy_reverb_default = 50.0 if isinstance(room_size, (int, float)) \
        and not isinstance(room_size, bool) and math.isfinite(room_size) \
        and room_size > 0 else 0.0
    for field, (minimum, maximum) in ACOUSTIC_CONTROL_RANGES.items():
        key = f"{prefix}{field}"
        default = legacy_reverb_default if field == "reverb_amount" else 0.0
        value = source.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value) or not minimum <= float(value) <= maximum:
            raise _failure(
                AudioErrorCode.INVALID_SCHEMA,
                f"{location}.{key}",
                f"must be a finite number between {minimum:g} and {maximum:g}",
            )
        controls[field] = float(value)
    return controls


def _direct_acoustic_filters(controls: Mapping[str, float]) -> list[str]:
    filters: list[str] = []
    distance = controls["distance"]
    if distance > 0:
        filters.extend((
            f"highpass=f={80 + distance * 0.8:g}",
            f"lowpass=f={12000 - distance * 95:g}",
        ))
    position = controls["position"]
    if position != 0:
        filters.append(f"stereotools=balance_out={position / 100:g}")
    return filters


def _append_layer_filter(
    filters: list[str],
    *,
    input_index: int,
    label: str,
    gain_db: float,
    controls: Mapping[str, float],
    duration: float,
    delay_ms: int,
    fade_in: float = 0.0,
    fade_out: float = 0.0,
) -> None:
    base = [
        f"[{input_index}:a]aresample={MIX_SAMPLE_RATE}",
        "aformat=sample_fmts=fltp:channel_layouts=stereo",
        f"volume={gain_db:g}dB",
        *_direct_acoustic_filters(controls),
        f"atrim=duration={duration:g}",
    ]
    room_size = controls["room_size"]
    reverb_amount = controls["reverb_amount"]
    if room_size > 0 and reverb_amount > 0:
        dry_label = f"{label}dry"
        wet_input_label = f"{label}wetinput"
        wet_label = f"{label}wet"
        direct_label = f"{label}direct"
        filters.append(
            ",".join(base) + f",asplit=2[{dry_label}][{wet_input_label}]"
        )
        mix = reverb_amount / 100.0
        dry_gain = math.cos(mix * math.pi / 2.0)
        wet_gain = math.sin(mix * math.pi / 2.0)
        delay_1 = round(10 + room_size * 0.4)
        delay_2 = round(20 + room_size * 0.8)
        decay_1 = 0.1 + room_size * 0.003
        decay_2 = decay_1 * 0.55
        reflection_cutoff = 2500 + controls["wall_material"] * 95
        filters.append(f"[{dry_label}]volume={dry_gain:.6g}[{direct_label}]")
        filters.append(
            f"[{wet_input_label}]aecho=0:1:{delay_1}|{delay_2}:"
            f"{decay_1:.4g}|{decay_2:.4g},"
            f"lowpass=f={reflection_cutoff:g},volume={wet_gain:.6g}[{wet_label}]"
        )
        chain = (
            f"[{direct_label}][{wet_label}]"
            "amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
            f"atrim=duration={duration:g}"
        )
    else:
        chain = ",".join(base)
    if fade_in > 0:
        chain += f",afade=t=in:st=0:d={fade_in:g}"
    if fade_out > 0:
        chain += f",afade=t=out:st={duration - fade_out:g}:d={fade_out:g}"
    chain += f",adelay={delay_ms}:all=1[{label}]"
    filters.append(chain)


def _sfx_inputs(
    shot: Mapping[str, Any], base: Path
) -> list[dict[str, Any]]:
    shot_id = str(shot.get("id", "?"))
    duration = _shot_duration(shot)
    raw_entries = shot.get("audio", {}).get("sfx", [])
    if not isinstance(raw_entries, list):
        raise _failure(
            AudioErrorCode.INVALID_SCHEMA,
            f"shots.{shot_id}.audio.sfx",
            "must be an array",
        )

    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw_entry in enumerate(raw_entries):
        location = f"shots.{shot_id}.audio.sfx[{index}]"
        if not isinstance(raw_entry, dict):
            raise _failure(AudioErrorCode.INVALID_SCHEMA, location, "must be an object")
        entry_id = raw_entry.get("id")
        if not isinstance(entry_id, str) or not entry_id.strip():
            raise _failure(
                AudioErrorCode.INVALID_SCHEMA,
                f"{location}.id",
                "must be a non-empty string",
            )
        if entry_id in seen_ids:
            raise _failure(
                AudioErrorCode.INVALID_SCHEMA,
                f"{location}.id",
                f"duplicate SFX id: {entry_id}",
            )
        seen_ids.add(entry_id)

        path = _configured_path(base, raw_entry.get("file"), f"{location}.file")
        info = inspect_wav(path)
        start = raw_entry.get("start_seconds")
        if isinstance(start, bool) or not isinstance(start, (int, float)) \
                or not math.isfinite(start) or start < 0:
            raise _failure(
                AudioErrorCode.INVALID_SCHEMA,
                f"{location}.start_seconds",
                "must be a finite non-negative number",
            )
        configured_end = raw_entry.get("end_seconds")
        if configured_end is not None:
            if isinstance(configured_end, bool) \
                    or not isinstance(configured_end, (int, float)) \
                    or not math.isfinite(configured_end) \
                    or configured_end <= start or configured_end > duration:
                raise _failure(
                    AudioErrorCode.TIMING_INVALID,
                    f"{location}.end_seconds",
                    "must be after start_seconds and no later than the shot end",
                )
            effective_duration = min(info.duration_seconds, float(configured_end) - float(start))
        else:
            effective_duration = min(info.duration_seconds, duration - float(start))
        gain = _mix_gain(raw_entry.get("gain_db", 0.0), f"{location}.gain_db")
        fades: dict[str, float] = {}
        for field in ("fade_in_seconds", "fade_out_seconds"):
            fade = raw_entry.get(field, 0.0)
            if isinstance(fade, bool) or not isinstance(fade, (int, float)) \
                    or not math.isfinite(fade) or fade < 0 \
                    or fade > effective_duration:
                raise _failure(
                    AudioErrorCode.TIMING_INVALID,
                    f"{location}.{field}",
                    "must be finite, non-negative, and no longer than the source",
                )
            fades[field] = float(fade)
        entries.append({
            "id": entry_id,
            "path": path,
            "sha256": sha256_file(path),
            "source_duration_seconds": info.duration_seconds,
            "duration_seconds": effective_duration,
            "start_seconds": float(start),
            "end_seconds": None if configured_end is None else float(configured_end),
            "gain_db": gain,
            **_acoustic_controls(raw_entry, location),
            **fades,
        })
    return entries


def build_shot_mix(
    shot: Mapping[str, Any],
    base: Path,
    *,
    force: bool = False,
    tail_margin: float = DEFAULT_TAIL_MARGIN_SECONDS,
) -> MediaBuildResult:
    """Place dialogue, ambience, and approved SFX on an exact shot timeline."""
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
    sfx = _sfx_inputs(shot, base)
    ambience_path = None
    ambience_gain = _mix_gain(
        audio.get("ambience_gain_db", 0.0),
        f"shots.{shot_id}.audio.ambience_gain_db",
    )
    ambience_controls = _acoustic_controls(
        audio, f"shots.{shot_id}.audio", prefix="ambience_"
    )
    ambience_value = audio.get("ambience_file")
    ambience_start = float(audio.get("ambience_start_seconds", 0.0))
    ambience_end = float(audio.get("ambience_end_seconds", duration))
    if ambience_start < 0 or ambience_end <= ambience_start or ambience_end > duration:
        raise _failure(
            AudioErrorCode.TIMING_INVALID,
            f"shots.{shot_id}.audio.ambience_end_seconds",
            "ambience range must fit within the shot duration",
        )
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
            "gain_db": ambience_gain,
            **ambience_controls,
            "start_seconds": ambience_start,
            "end_seconds": ambience_end,
        },
        "sfx": [
            {
                **{key: value for key, value in entry.items() if key != "path"},
                "file": str(entry["path"].relative_to(base.resolve())),
            }
            for entry in sfx
        ],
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
    for entry in sfx:
        command.extend(("-i", str(entry["path"])))

    filters: list[str] = []
    labels: list[str] = []
    for index, entry in enumerate(dialogue):
        delay_ms = round(float(entry["start_seconds"]) * 1_000)
        label = f"dialogue{index}"
        _append_layer_filter(
            filters,
            input_index=index,
            label=label,
            gain_db=float(entry["gain_db"]),
            controls=entry,
            duration=float(entry["duration_seconds"]),
            delay_ms=delay_ms,
        )
        labels.append(f"[{label}]")
    if ambience_path is not None:
        ambience_index = len(dialogue)
        _append_layer_filter(
            filters,
            input_index=ambience_index,
            label="ambience",
            gain_db=ambience_gain,
            controls=ambience_controls,
            duration=ambience_end - ambience_start,
            delay_ms=round(ambience_start * 1_000),
        )
        labels.append("[ambience]")
    sfx_input_index = len(dialogue) + (1 if ambience_path is not None else 0)
    for index, entry in enumerate(sfx):
        label = f"sfx{index}"
        fade_in = float(entry["fade_in_seconds"])
        fade_out = float(entry["fade_out_seconds"])
        delay_ms = round(float(entry["start_seconds"]) * 1_000)
        _append_layer_filter(
            filters,
            input_index=sfx_input_index + index,
            label=label,
            gain_db=float(entry["gain_db"]),
            controls=entry,
            duration=float(entry["duration_seconds"]),
            delay_ms=delay_ms,
            fade_in=fade_in,
            fade_out=fade_out,
        )
        labels.append(f"[{label}]")
    if not labels:
        raise _failure(
            AudioErrorCode.INVALID_SCHEMA,
            f"shots.{shot_id}.audio",
            "must configure dialogue, ambience, or SFX for a managed shot mix",
        )
    filters.append(
        "".join(labels)
        + f"amix=inputs={len(labels)}:duration=longest:dropout_transition=0:normalize=0,"
        + f"alimiter=limit=0.95,apad=whole_dur={duration:g},"
        + f"atrim=duration={duration:g}[mix]"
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
    raw_probe = probe_media(raw_video)
    if raw_probe.video_streams != 1 \
            or raw_probe.duration_seconds < duration - RAW_VIDEO_UNDERRUN_TOLERANCE_SECONDS \
            or raw_probe.duration_seconds > duration + RAW_VIDEO_OVERRUN_TOLERANCE_SECONDS:
        raise _failure(
            AudioErrorCode.OUTPUT_TOO_LONG,
            str(raw_video),
            "raw clip must contain one video stream within the supported "
            "shot-duration tolerance",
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
        "mux_policy_version": 2,
        "shot_id": shot_id,
        "duration_seconds": duration,
        "raw_video_sha256": sha256_file(raw_video),
        "raw_video_audio_streams": raw_probe.audio_streams,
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
