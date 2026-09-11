"""Offline validation and cache contracts for storyboard dialogue audio."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import struct
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

from voice_providers import VoiceRequest, VoiceResult


SIDECAR_SCHEMA_VERSION = 2
TEXT_POLICY_VERSION = 2
AUDIO_POLICY_VERSION = 2
SUPPORTED_AUDIO_MODES = frozenset({"native", "postproduction", "conditioned"})
SUPPORTED_SPEECH_DELIVERIES = frozenset({"on_screen", "off_screen", "voice_over"})
RAVEN_SETTINGS = frozenset(
    {"precision", "temperature", "lsd_steps", "threads", "soften_commas"}
)
VOICE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SFX_FIELDS = frozenset({
    "id",
    "file",
    "start_seconds",
    "end_seconds",
    "gain_db",
    "fade_in_seconds",
    "fade_out_seconds",
    "room_size",
    "reverb_amount",
    "distance",
    "position",
    "wall_material",
})
MIN_MIX_GAIN_DB = -60.0
MAX_MIX_GAIN_DB = 12.0
ACOUSTIC_CONTROL_RANGES = {
    "room_size": (0.0, 100.0),
    "reverb_amount": (0.0, 100.0),
    "distance": (0.0, 100.0),
    "position": (-100.0, 100.0),
    "wall_material": (0.0, 100.0),
}


class AudioErrorCode(str, Enum):
    INVALID_SCHEMA = "invalid_schema"
    UNKNOWN_VOICE = "unknown_voice"
    UNSAFE_PATH = "unsafe_path"
    DIALOGUE_PROMPT_MISMATCH = "dialogue_prompt_mismatch"
    INVALID_AUDIO_MODE = "invalid_audio_mode"
    VOICE_INVALID = "voice_invalid"
    RUNTIME_MISSING = "runtime_missing"
    MODEL_INVALID = "model_invalid"
    STARTUP_TIMEOUT = "startup_timeout"
    REQUEST_TIMEOUT = "request_timeout"
    SYNTHESIS_FAILURE = "synthesis_failure"
    TIMING_INVALID = "timing_invalid"
    MEDIA_TOOL_MISSING = "media_tool_missing"
    OUTPUT_TOO_LONG = "output_too_long"
    INVALID_WAV = "invalid_wav"
    SHUTDOWN_TIMEOUT = "shutdown_timeout"
    STALE_SIDECAR = "stale_sidecar"


@dataclass(frozen=True)
class ValidationIssue:
    code: AudioErrorCode
    location: str
    message: str

    def __str__(self) -> str:
        return f"{self.location}: {self.message} [{self.code.value}]"


class StoryboardAudioError(Exception):
    def __init__(self, issues: Sequence[ValidationIssue]):
        if not issues:
            raise ValueError("StoryboardAudioError requires at least one issue")
        self.issues = tuple(issues)
        super().__init__("\n".join(str(issue) for issue in self.issues))


@dataclass(frozen=True)
class AudioValidationResult:
    shot_ids: tuple[str, ...]
    voice_keys: tuple[str, ...]
    dialogue_count: int


@dataclass(frozen=True)
class WavInfo:
    sample_format: str
    sample_rate_hz: int
    channels: int
    bits_per_sample: int
    frame_count: int
    duration_seconds: float


@dataclass(frozen=True)
class DialogueGenerationResult:
    generated: int
    reused: int
    output_paths: tuple[Path, ...]


class SynthesisProvider(Protocol):
    def synthesize(self, request: VoiceRequest) -> VoiceResult:
        ...


def speech_speaker(line: Mapping[str, Any]) -> str | None:
    """Return the normalized project voice key for a speech segment."""
    speaker = line.get("speaker")
    character = line.get("character")
    if isinstance(speaker, str) and "character" not in line:
        return speaker
    if isinstance(character, str) and "speaker" not in line:
        return character
    return None


def speech_delivery(line: Mapping[str, Any]) -> str:
    """Return explicit delivery or the legacy on-screen default."""
    delivery = line.get("delivery", "on_screen")
    return delivery if isinstance(delivery, str) else ""


def normalize_tts_text(text: str) -> str:
    """Remove visual quote punctuation that can destabilize Raven stopping."""
    return (
        text.replace('"', "")
        .replace("\u201c", "")
        .replace("\u201d", "")
        .replace("\u201e", "")
        .replace("\u201f", "")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
    )


def plausible_audio_seconds(phrase: str) -> float:
    """Return a conservative duration ceiling for one synthesized phrase."""
    return len(phrase) / 10.0 + 4.0


def split_tts_retry_phrases(text: str, *, max_chars: int = 80) -> list[str]:
    """Split retry text at nearby clause punctuation, then whitespace."""
    if max_chars <= 0:
        raise ValueError("max_chars must be greater than zero")
    phrases: list[str] = []
    remaining = text.strip()
    while len(remaining) > max_chars:
        cut = -1
        for index in range(max_chars, max_chars // 2 - 1, -1):
            if remaining[index] in ",;:":
                cut = index + 1
                break
        if cut < 0:
            cut = remaining.rfind(" ", 0, max_chars + 1)
        if cut <= 0:
            cut = max_chars
        phrases.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining:
        phrases.append(remaining)
    return phrases


def _issue(
    issues: list[ValidationIssue],
    code: AudioErrorCode,
    location: str,
    message: str,
) -> None:
    issues.append(ValidationIssue(code, location, message))


def _safe_path(
    value: object,
    root: Path,
    location: str,
    issues: list[ValidationIssue],
) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        _issue(issues, AudioErrorCode.INVALID_SCHEMA, location, "must be a path")
        return None
    path = (root / value).resolve()
    if not path.is_relative_to(root.resolve()):
        _issue(issues, AudioErrorCode.UNSAFE_PATH, location, "must remain inside its root")
        return None
    return path


def _validate_raven_voice(
    key: str,
    voice: object,
    base: Path,
    project_dir: Path,
    issues: list[ValidationIssue],
) -> None:
    location = f"project.voices.{key}"
    if not isinstance(voice, dict):
        _issue(issues, AudioErrorCode.VOICE_INVALID, location, "must be an object")
        return

    if voice.get("provider") != "pocket_tts_raven":
        _issue(
            issues,
            AudioErrorCode.VOICE_INVALID,
            f"{location}.provider",
            "must be 'pocket_tts_raven'",
        )

    voice_id = voice.get("voice_id")
    if not isinstance(voice_id, str) or not VOICE_ID_PATTERN.fullmatch(voice_id):
        _issue(
            issues,
            AudioErrorCode.VOICE_INVALID,
            f"{location}.voice_id",
            "must use only filename-safe letters, digits, '.', '_' or '-'",
        )

    reference = _safe_path(
        voice.get("reference_audio"), base, f"{location}.reference_audio", issues
    )
    if reference is not None:
        if not reference.is_relative_to(project_dir.resolve()):
            _issue(
                issues,
                AudioErrorCode.UNSAFE_PATH,
                f"{location}.reference_audio",
                "must remain inside the storyboard project",
            )
        elif reference.suffix.lower() not in {".wav", ".mp3"}:
            _issue(
                issues,
                AudioErrorCode.VOICE_INVALID,
                f"{location}.reference_audio",
                "must be a WAV or MP3 file",
            )
        elif not reference.is_file():
            _issue(
                issues,
                AudioErrorCode.VOICE_INVALID,
                f"{location}.reference_audio",
                f"file does not exist: {reference}",
            )
        elif reference.suffix.lower() == ".wav":
            try:
                inspect_wav(reference)
            except StoryboardAudioError as exc:
                issues.extend(exc.issues)
        else:
            try:
                header = reference.read_bytes()[:3]
            except OSError as exc:
                _issue(
                    issues,
                    AudioErrorCode.VOICE_INVALID,
                    f"{location}.reference_audio",
                    f"cannot read {reference}: {exc}",
                )
            else:
                if header != b"ID3" and not (
                    len(header) >= 2 and header[0] == 0xFF and header[1] & 0xE0 == 0xE0
                ):
                    _issue(
                        issues,
                        AudioErrorCode.VOICE_INVALID,
                        f"{location}.reference_audio",
                        "does not have a recognizable MP3 header",
                    )

    consent = voice.get("consent")
    if not isinstance(consent, dict) or not isinstance(consent.get("basis"), str) \
            or not consent["basis"].strip():
        _issue(
            issues,
            AudioErrorCode.VOICE_INVALID,
            f"{location}.consent.basis",
            "must record a non-empty consent basis",
        )

    settings = voice.get("settings", {})
    if not isinstance(settings, dict):
        _issue(
            issues,
            AudioErrorCode.VOICE_INVALID,
            f"{location}.settings",
            "must be an object",
        )
        return
    unknown = sorted(set(settings) - RAVEN_SETTINGS)
    if unknown:
        _issue(
            issues,
            AudioErrorCode.VOICE_INVALID,
            f"{location}.settings",
            f"unknown Raven settings: {', '.join(unknown)}",
        )
    if "precision" in settings and settings["precision"] not in {"int8", "fp32"}:
        _issue(
            issues,
            AudioErrorCode.VOICE_INVALID,
            f"{location}.settings.precision",
            "must be 'int8' or 'fp32'",
        )
    temperature = settings.get("temperature")
    if temperature is not None and (
        isinstance(temperature, bool)
        or not isinstance(temperature, (int, float))
        or not math.isfinite(temperature)
        or temperature <= 0
    ):
        _issue(
            issues,
            AudioErrorCode.VOICE_INVALID,
            f"{location}.settings.temperature",
            "must be a finite number greater than zero",
        )
    for setting in ("lsd_steps", "threads"):
        value = settings.get(setting)
        minimum = 1 if setting == "lsd_steps" else 0
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < minimum
        ):
            _issue(
                issues,
                AudioErrorCode.VOICE_INVALID,
                f"{location}.settings.{setting}",
                f"must be an integer greater than or equal to {minimum}",
            )
    if "soften_commas" in settings and not isinstance(settings["soften_commas"], bool):
        _issue(
            issues,
            AudioErrorCode.VOICE_INVALID,
            f"{location}.settings.soften_commas",
            "must be a boolean",
        )


def _finite_number(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def _validate_acoustic_controls(source: Mapping[str, Any], location: str,
                                issues: list[ValidationIssue],
                                *, prefix: str = "") -> None:
    for field, (minimum, maximum) in ACOUSTIC_CONTROL_RANGES.items():
        key = f"{prefix}{field}"
        value = source.get(key, 0.0)
        if not _finite_number(value) or not minimum <= float(value) <= maximum:
            _issue(
                issues,
                AudioErrorCode.INVALID_SCHEMA,
                f"{location}.{key}",
                f"must be a finite number between {minimum:g} and {maximum:g}",
            )


def _validate_shot_audio(
    audio: object,
    video: Mapping[str, Any],
    base: Path,
    project_dir: Path,
    shot_location: str,
    issues: list[ValidationIssue],
) -> set[Path]:
    if not isinstance(audio, dict):
        _issue(
            issues,
            AudioErrorCode.INVALID_SCHEMA,
            f"{shot_location}.audio",
            "must be an object",
        )
        return set()

    output_paths: set[Path] = set()
    for field in ("mix_file", "output_file"):
        if field in audio:
            path = _safe_path(
                audio[field], base, f"{shot_location}.audio.{field}", issues
            )
            if path is not None:
                output_paths.add(path)
    input_paths: set[Path] = set()
    duration = video.get("duration")
    shot_duration = float(duration) if _finite_number(duration) and duration > 0 else None

    ambience_gain = audio.get("ambience_gain_db")
    if ambience_gain is not None and (
        not _finite_number(ambience_gain)
        or not MIN_MIX_GAIN_DB <= float(ambience_gain) <= MAX_MIX_GAIN_DB
    ):
        _issue(
            issues,
            AudioErrorCode.INVALID_SCHEMA,
            f"{shot_location}.audio.ambience_gain_db",
            f"must be a finite number between {MIN_MIX_GAIN_DB:g} and {MAX_MIX_GAIN_DB:g} dB",
        )
    _validate_acoustic_controls(
        audio, f"{shot_location}.audio", issues, prefix="ambience_"
    )

    ambience_start = audio.get("ambience_start_seconds", 0.0)
    ambience_end = audio.get("ambience_end_seconds", shot_duration)
    if not _finite_number(ambience_start) or ambience_start < 0:
        _issue(
            issues,
            AudioErrorCode.INVALID_SCHEMA,
            f"{shot_location}.audio.ambience_start_seconds",
            "must be a finite non-negative number",
        )
    if ambience_end is not None and (
        not _finite_number(ambience_end)
        or ambience_end <= float(ambience_start or 0)
        or (shot_duration is not None and ambience_end > shot_duration)
    ):
        _issue(
            issues,
            AudioErrorCode.TIMING_INVALID,
            f"{shot_location}.audio.ambience_end_seconds",
            "must be after ambience_start_seconds and no later than the shot end",
        )

    if "ambience_file" in audio:
        location = f"{shot_location}.audio.ambience_file"
        ambience_path = _safe_path(audio["ambience_file"], base, location, issues)
        if ambience_path is not None:
            input_paths.add(ambience_path)
            if not ambience_path.is_relative_to(project_dir):
                _issue(
                    issues,
                    AudioErrorCode.UNSAFE_PATH,
                    location,
                    "must remain inside the storyboard project",
                )
            elif ambience_path.suffix.lower() != ".wav":
                _issue(
                    issues,
                    AudioErrorCode.INVALID_SCHEMA,
                    location,
                    "must end in .wav",
                )
            elif not ambience_path.is_file():
                _issue(
                    issues,
                    AudioErrorCode.INVALID_WAV,
                    location,
                    f"file does not exist: {ambience_path}",
                )
            elif ambience_path in output_paths:
                _issue(
                    issues,
                    AudioErrorCode.INVALID_SCHEMA,
                    location,
                    "must differ from shot audio output paths",
                )
            else:
                try:
                    inspect_wav(ambience_path)
                except StoryboardAudioError as exc:
                    issues.extend(exc.issues)

    sfx = audio.get("sfx", [])
    if not isinstance(sfx, list):
        _issue(
            issues,
            AudioErrorCode.INVALID_SCHEMA,
            f"{shot_location}.audio.sfx",
            "must be an array",
        )
        return input_paths

    seen_ids: set[str] = set()

    for index, entry in enumerate(sfx):
        location = f"{shot_location}.audio.sfx[{index}]"
        if not isinstance(entry, dict):
            _issue(issues, AudioErrorCode.INVALID_SCHEMA, location, "must be an object")
            continue

        unknown = sorted(set(entry) - SFX_FIELDS)
        if unknown:
            _issue(
                issues,
                AudioErrorCode.INVALID_SCHEMA,
                location,
                f"unknown SFX fields: {', '.join(unknown)}",
            )

        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or not entry_id.strip():
            _issue(
                issues,
                AudioErrorCode.INVALID_SCHEMA,
                f"{location}.id",
                "must be a non-empty string",
            )
        elif entry_id in seen_ids:
            _issue(
                issues,
                AudioErrorCode.INVALID_SCHEMA,
                f"{location}.id",
                f"duplicate SFX id: {entry_id}",
            )
        else:
            seen_ids.add(entry_id)

        start = entry.get("start_seconds")
        valid_start = _finite_number(start) and start >= 0
        if not valid_start:
            _issue(
                issues,
                AudioErrorCode.INVALID_SCHEMA,
                f"{location}.start_seconds",
                "must be a finite non-negative number",
            )
        elif shot_duration is not None and start >= shot_duration:
            _issue(
                issues,
                AudioErrorCode.OUTPUT_TOO_LONG,
                f"{location}.start_seconds",
                "must begin before the shot ends",
            )

        end = entry.get("end_seconds")
        valid_end = end is None or (
            _finite_number(end)
            and valid_start
            and end > start
            and (shot_duration is None or end <= shot_duration)
        )
        if not valid_end:
            _issue(
                issues,
                AudioErrorCode.TIMING_INVALID,
                f"{location}.end_seconds",
                "must be after start_seconds and no later than the shot end",
            )

        gain = entry.get("gain_db", 0.0)
        if not _finite_number(gain) or not MIN_MIX_GAIN_DB <= float(gain) <= MAX_MIX_GAIN_DB:
            _issue(
                issues,
                AudioErrorCode.INVALID_SCHEMA,
                f"{location}.gain_db",
                f"must be a finite number between {MIN_MIX_GAIN_DB:g} and {MAX_MIX_GAIN_DB:g} dB",
            )
            _validate_acoustic_controls(entry, location, issues)

        fades: dict[str, float] = {}
        for field in ("fade_in_seconds", "fade_out_seconds"):
            value = entry.get(field, 0.0)
            if not _finite_number(value) or value < 0:
                _issue(
                    issues,
                    AudioErrorCode.INVALID_SCHEMA,
                    f"{location}.{field}",
                    "must be a finite non-negative number",
                )
            else:
                fades[field] = float(value)

        path = _safe_path(entry.get("file"), base, f"{location}.file", issues)
        if path is None:
            continue
        input_paths.add(path)
        if not path.is_relative_to(project_dir):
            _issue(
                issues,
                AudioErrorCode.UNSAFE_PATH,
                f"{location}.file",
                "must remain inside the storyboard project",
            )
        elif path.suffix.lower() != ".wav":
            _issue(
                issues,
                AudioErrorCode.INVALID_SCHEMA,
                f"{location}.file",
                "must end in .wav",
            )
        elif not path.is_file():
            _issue(
                issues,
                AudioErrorCode.INVALID_WAV,
                f"{location}.file",
                f"file does not exist: {path}",
            )
        elif path in output_paths:
            _issue(
                issues,
                AudioErrorCode.INVALID_SCHEMA,
                f"{location}.file",
                "must differ from shot audio output paths",
            )
        else:
            try:
                info = inspect_wav(path)
            except StoryboardAudioError as exc:
                issues.extend(exc.issues)
            else:
                audible_duration = (
                    min(info.duration_seconds, float(end) - float(start))
                    if end is not None and valid_start and valid_end
                    else min(
                        info.duration_seconds,
                        shot_duration - float(start),
                    ) if valid_start and shot_duration is not None
                    else info.duration_seconds
                )
                for field, fade in fades.items():
                    if fade > audible_duration:
                        _issue(
                            issues,
                            AudioErrorCode.TIMING_INVALID,
                            f"{location}.{field}",
                            "must not exceed the source duration",
                        )
    return input_paths


def validate_storyboard_audio(
    storyboard: Mapping[str, Any],
    base: Path,
    selected: set[str] | None = None,
    project_dir: Path | None = None,
) -> AudioValidationResult:
    """Validate voice and dialogue data without starting providers or networks."""
    issues: list[ValidationIssue] = []
    project_dir = (project_dir or base).resolve()
    project = storyboard.get("project", {})
    voices = project.get("voices", {}) if isinstance(project, dict) else {}
    shots = storyboard.get("shots", [])

    if not isinstance(voices, dict):
        _issue(
            issues,
            AudioErrorCode.INVALID_SCHEMA,
            "project.voices",
            "must be an object",
        )
        voices = {}
    if not isinstance(shots, list):
        _issue(issues, AudioErrorCode.INVALID_SCHEMA, "shots", "must be an array")
        shots = []

    for key, voice in voices.items():
        if not isinstance(key, str) or not key:
            _issue(
                issues,
                AudioErrorCode.VOICE_INVALID,
                "project.voices",
                "voice keys must be non-empty strings",
            )
            continue
        _validate_raven_voice(key, voice, base.resolve(), project_dir, issues)

    voice_ids: dict[str, str] = {}
    for key, voice in voices.items():
        if not isinstance(voice, dict) or not isinstance(voice.get("voice_id"), str):
            continue
        voice_id = voice["voice_id"]
        previous_key = voice_ids.get(voice_id)
        if previous_key is not None:
            _issue(
                issues,
                AudioErrorCode.VOICE_INVALID,
                f"project.voices.{key}.voice_id",
                f"duplicate voice_id {voice_id!r}; already used by {previous_key!r}",
            )
        else:
            voice_ids[voice_id] = key

    known_shot_ids = {
        shot.get("id") for shot in shots if isinstance(shot, dict)
        and isinstance(shot.get("id"), str)
    }
    if selected:
        for missing in sorted(selected - known_shot_ids):
            _issue(
                issues,
                AudioErrorCode.INVALID_SCHEMA,
                "--shots",
                f"unknown shot id: {missing}",
            )

    chosen_shots = [
        shot for shot in shots
        if isinstance(shot, dict) and (not selected or shot.get("id") in selected)
    ]
    dialogue_ids: set[str] = set()
    output_paths: set[Path] = set()
    referenced_voices: set[str] = set()
    dialogue_count = 0

    for shot_index, shot in enumerate(chosen_shots):
        shot_id = shot.get("id")
        shot_location = f"shots[{shot_index}]"
        if not isinstance(shot_id, str) or not shot_id:
            _issue(
                issues,
                AudioErrorCode.INVALID_SCHEMA,
                f"{shot_location}.id",
                "must be a non-empty string",
            )
            shot_id = f"index-{shot_index}"
        else:
            shot_location = f"shots.{shot_id}"

        dialogue = shot.get("dialogue", [])
        if not isinstance(dialogue, list):
            _issue(
                issues,
                AudioErrorCode.INVALID_SCHEMA,
                f"{shot_location}.dialogue",
                "must be an array",
            )
            continue
        dialogue_count += len(dialogue)
        if not dialogue and "audio" not in shot:
            continue

        audio = shot.get("audio", {})
        mode = audio.get("mode") if isinstance(audio, dict) else None
        if mode not in SUPPORTED_AUDIO_MODES:
            _issue(
                issues,
                AudioErrorCode.INVALID_AUDIO_MODE,
                f"{shot_location}.audio.mode",
                "must be native, postproduction, or conditioned",
            )
        video = shot.get("video", {})
        if not isinstance(video, dict):
            _issue(
                issues,
                AudioErrorCode.INVALID_SCHEMA,
                f"{shot_location}.video",
                "must be an object",
            )
            video = {}
        shot_audio_inputs = _validate_shot_audio(
            audio,
            video,
            base.resolve(),
            project_dir,
            shot_location,
            issues,
        )
        if mode == "postproduction" and video.get("audio", True):
            _issue(
                issues,
                AudioErrorCode.INVALID_AUDIO_MODE,
                f"{shot_location}.video.audio",
                "must be false when audio.mode is postproduction",
            )

        if not dialogue:
            continue

        prompt_text = ""
        prompt_path = _safe_path(
            video.get("prompt_file"),
            base.resolve(),
            f"{shot_location}.video.prompt_file",
            issues,
        )
        if prompt_path is not None:
            try:
                prompt_text = prompt_path.read_text(encoding="utf-8")
            except OSError as exc:
                _issue(
                    issues,
                    AudioErrorCode.INVALID_SCHEMA,
                    f"{shot_location}.video.prompt_file",
                    f"cannot read {prompt_path}: {exc}",
                )

        previous_start = -1.0
        duration = video.get("duration")
        for line_index, line in enumerate(dialogue):
            line_location = f"{shot_location}.dialogue[{line_index}]"
            if not isinstance(line, dict):
                _issue(
                    issues,
                    AudioErrorCode.INVALID_SCHEMA,
                    line_location,
                    "must be an object",
                )
                continue

            line_id = line.get("id")
            if not isinstance(line_id, str) or not line_id:
                _issue(
                    issues,
                    AudioErrorCode.INVALID_SCHEMA,
                    f"{line_location}.id",
                    "must be a non-empty string",
                )
            elif line_id in dialogue_ids:
                _issue(
                    issues,
                    AudioErrorCode.INVALID_SCHEMA,
                    f"{line_location}.id",
                    f"duplicate dialogue id: {line_id}",
                )
            else:
                dialogue_ids.add(line_id)

            speaker = speech_speaker(line)
            if speaker is None:
                _issue(
                    issues,
                    AudioErrorCode.INVALID_SCHEMA,
                    f"{line_location}.speaker",
                    "must contain exactly one of speaker or character",
                )
            elif speaker not in voices:
                _issue(
                    issues,
                    AudioErrorCode.UNKNOWN_VOICE,
                    f"{line_location}.speaker",
                    f"unknown voice key: {speaker!r}",
                )
            else:
                referenced_voices.add(speaker)

            delivery = speech_delivery(line)
            if delivery not in SUPPORTED_SPEECH_DELIVERIES:
                _issue(
                    issues,
                    AudioErrorCode.INVALID_SCHEMA,
                    f"{line_location}.delivery",
                    "must be on_screen, off_screen, or voice_over",
                )

            text = line.get("text")
            if not isinstance(text, str) or not text.strip():
                _issue(
                    issues,
                    AudioErrorCode.INVALID_SCHEMA,
                    f"{line_location}.text",
                    "must be non-empty text",
                )
            elif delivery == "on_screen" and text not in prompt_text:
                _issue(
                    issues,
                    AudioErrorCode.DIALOGUE_PROMPT_MISMATCH,
                    f"{line_location}.text",
                    "must appear verbatim in the video prompt",
                )

            start = line.get("start_seconds", 0)
            if isinstance(start, bool) or not isinstance(start, (int, float)) \
                    or not math.isfinite(start) or start < 0:
                _issue(
                    issues,
                    AudioErrorCode.INVALID_SCHEMA,
                    f"{line_location}.start_seconds",
                    "must be a finite non-negative number",
                )
            else:
                if start < previous_start:
                    _issue(
                        issues,
                        AudioErrorCode.INVALID_SCHEMA,
                        f"{line_location}.start_seconds",
                        "must not precede the previous dialogue line",
                    )
                if isinstance(duration, (int, float)) and not isinstance(duration, bool) \
                        and start >= duration:
                    _issue(
                        issues,
                        AudioErrorCode.OUTPUT_TOO_LONG,
                        f"{line_location}.start_seconds",
                        "must begin before the shot ends",
                    )
                previous_start = float(start)

            gain = line.get("gain_db", 0.0)
            if not _finite_number(gain) \
                    or not MIN_MIX_GAIN_DB <= float(gain) <= MAX_MIX_GAIN_DB:
                _issue(
                    issues,
                    AudioErrorCode.INVALID_SCHEMA,
                    f"{line_location}.gain_db",
                    f"must be a finite number between {MIN_MIX_GAIN_DB:g} and {MAX_MIX_GAIN_DB:g} dB",
                )
            _validate_acoustic_controls(line, line_location, issues)

            end = line.get("end_seconds")
            if end is not None and (
                not _finite_number(end)
                or not _finite_number(start)
                or end <= start
                or (
                    isinstance(duration, (int, float))
                    and not isinstance(duration, bool)
                    and end > duration
                )
            ):
                _issue(
                    issues,
                    AudioErrorCode.TIMING_INVALID,
                    f"{line_location}.end_seconds",
                    "must be after start_seconds and no later than the shot end",
                )

            output = _safe_path(
                line.get("output_file"),
                base.resolve(),
                f"{line_location}.output_file",
                issues,
            )
            if output is not None:
                if output.suffix.lower() != ".wav":
                    _issue(
                        issues,
                        AudioErrorCode.INVALID_SCHEMA,
                        f"{line_location}.output_file",
                        "must end in .wav",
                    )
                elif output in shot_audio_inputs:
                    _issue(
                        issues,
                        AudioErrorCode.INVALID_SCHEMA,
                        f"{line_location}.output_file",
                        "must differ from ambience and SFX input paths",
                    )
                elif output in output_paths:
                    _issue(
                        issues,
                        AudioErrorCode.INVALID_SCHEMA,
                        f"{line_location}.output_file",
                        f"duplicate dialogue output: {line['output_file']}",
                    )
                else:
                    output_paths.add(output)

    if issues:
        raise StoryboardAudioError(issues)
    return AudioValidationResult(
        shot_ids=tuple(shot["id"] for shot in chosen_shots),
        voice_keys=tuple(sorted(referenced_voices)),
        dialogue_count=dialogue_count,
    )


def canonical_synthesis_fingerprint(inputs: Mapping[str, Any]) -> str:
    """Hash synthesis inputs using a stable, strict JSON representation."""
    try:
        payload = json.dumps(
            inputs,
            allow_nan=False,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"fingerprint inputs are not canonical JSON: {exc}") from exc
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def raven_profile_for_storyboard(
    storyboard: Mapping[str, Any], selected: set[str] | None = None
) -> dict[str, Any]:
    """Return the one process-level Raven profile used by selected dialogue."""
    project = storyboard.get("project", {})
    voices = project.get("voices", {}) if isinstance(project, dict) else {}
    shots = storyboard.get("shots", [])
    voice_keys = {
        speech_speaker(line)
        for shot in shots
        if isinstance(shot, dict) and (not selected or shot.get("id") in selected)
        for line in shot.get("dialogue", [])
        if isinstance(line, dict)
    }
    defaults = {
        "precision": "int8",
        "temperature": 0.2,
        "lsd_steps": 4,
        "threads": 0,
        "soften_commas": True,
    }
    profiles: dict[str, dict[str, Any]] = {}
    for key in sorted(voice_keys):
        voice = voices.get(key, {}) if isinstance(voices, dict) else {}
        settings = voice.get("settings", {}) if isinstance(voice, dict) else {}
        profiles[key] = {**defaults, **settings}
    if not profiles:
        return defaults
    first_key = next(iter(profiles))
    first_profile = profiles[first_key]
    for key, profile in profiles.items():
        if profile != first_profile:
            raise StoryboardAudioError(
                [ValidationIssue(
                    AudioErrorCode.VOICE_INVALID,
                    f"project.voices.{key}.settings",
                    "selected voices must share one Raven process-level profile",
                )]
            )
    return first_profile


def synthesis_fingerprint_inputs(
    *,
    dialogue: Mapping[str, Any],
    voice: Mapping[str, Any],
    reference_audio_sha256: str,
    runtime: Mapping[str, Any],
) -> dict[str, Any]:
    settings = voice.get("settings", {})
    temperature = settings.get("temperature", 0.2)
    canonical_settings = {
        "precision": settings.get("precision", "int8"),
        "temperature_milli": round(float(temperature) * 1_000),
        "lsd_steps": settings.get("lsd_steps", 4),
        "threads": settings.get("threads", 0),
        "soften_commas": settings.get("soften_commas", True),
    }
    return {
        "sidecar_schema": SIDECAR_SCHEMA_VERSION,
        "dialogue_text": dialogue["text"],
        "speaker": speech_speaker(dialogue),
        "delivery": speech_delivery(dialogue),
        "voice_id": voice["voice_id"],
        "reference_audio_sha256": reference_audio_sha256,
        "engine_revision": runtime["engine_revision"],
        "onnx_runtime_version": runtime["onnx_runtime_version"],
        "model_manifest_sha256": runtime["model_manifest_sha256"],
        "settings": canonical_settings,
        "sample_rate_hz": 24_000,
        "output_format": "pcm16-wav",
        "text_policy_version": TEXT_POLICY_VERSION,
        "audio_policy_version": AUDIO_POLICY_VERSION,
    }


def generate_dialogue_audio(
    storyboard: Mapping[str, Any],
    base: Path,
    provider: SynthesisProvider,
    *,
    runtime: Mapping[str, Any],
    selected: set[str] | None = None,
    project_dir: Path | None = None,
    force: bool = False,
) -> DialogueGenerationResult:
    """Generate selected dialogue lines with deterministic sidecar reuse."""
    validate_storyboard_audio(
        storyboard, base, selected=selected, project_dir=project_dir
    )
    project = storyboard["project"]
    voices = project["voices"]
    generated = 0
    reused = 0
    output_paths: list[Path] = []

    for shot in storyboard["shots"]:
        if selected and shot["id"] not in selected:
            continue
        for line in shot.get("dialogue", []):
            speaker = speech_speaker(line)
            assert speaker is not None
            voice = voices[speaker]
            reference = (base / voice["reference_audio"]).resolve()
            reference_hash = sha256_file(reference)
            inputs = synthesis_fingerprint_inputs(
                dialogue=line,
                voice=voice,
                reference_audio_sha256=reference_hash,
                runtime=runtime,
            )
            fingerprint = canonical_synthesis_fingerprint(inputs)
            output = (base / line["output_file"]).resolve()
            sidecar = output.with_suffix(".json")
            output_paths.append(output)
            if not force and sidecar_matches(output, sidecar, fingerprint):
                reused += 1
                continue

            output.parent.mkdir(parents=True, exist_ok=True)
            output.unlink(missing_ok=True)
            sidecar.unlink(missing_ok=True)
            normalized_text = normalize_tts_text(line["text"])
            attempt_paths: list[Path] = []
            provider_metadata: dict[str, Any] = {}
            retry_count = 0

            def synthesize_plausible(text: str, attempts: int) -> Path | None:
                nonlocal provider_metadata, retry_count
                for _ in range(attempts):
                    attempt_path = output.with_name(
                        f"{output.stem}.attempt-{len(attempt_paths) + 1}.wav"
                    )
                    attempt_paths.append(attempt_path)
                    result = provider.synthesize(
                        VoiceRequest(
                            text=text,
                            voice_id=voice["voice_id"],
                            model="pocket-tts-raven",
                            settings=voice.get("settings", {}),
                            output_path=attempt_path,
                            idempotency_key=fingerprint,
                        )
                    )
                    provider_metadata = dict(result.provider_metadata)
                    info = inspect_wav(result.output_path)
                    if info.duration_seconds <= plausible_audio_seconds(text):
                        return result.output_path
                    retry_count += 1
                    result.output_path.unlink(missing_ok=True)
                return None

            try:
                generated_path = synthesize_plausible(normalized_text, 1)
                if generated_path is None:
                    processed_parts: list[list[int]] = []
                    for phrase in split_tts_retry_phrases(normalized_text):
                        phrase_path = synthesize_plausible(phrase, 2)
                        if phrase_path is None:
                            raise StoryboardAudioError(
                                [ValidationIssue(
                                    AudioErrorCode.OUTPUT_TOO_LONG,
                                    line["id"],
                                    "Raven produced implausibly long audio for a retry phrase",
                                )]
                            )
                        sample_rate, samples = _read_pcm16_mono(phrase_path)
                        if sample_rate != 24_000:
                            raise StoryboardAudioError(
                                [ValidationIssue(
                                    AudioErrorCode.INVALID_WAV,
                                    str(phrase_path),
                                    "Raven output must be mono at 24000 Hz",
                                )]
                            )
                        processed_parts.append(
                            _trim_and_fade_samples(samples, sample_rate)
                        )
                    samples = _join_phrase_samples(processed_parts, 24_000)
                    _write_pcm16_atomic(output, samples, 24_000)
                    info = inspect_wav(output)
                else:
                    info = postprocess_dialogue_wav(generated_path, output)
            finally:
                for attempt_path in attempt_paths:
                    attempt_path.unlink(missing_ok=True)
                    attempt_path.with_name(attempt_path.name + ".part").unlink(
                        missing_ok=True
                    )

            provider_metadata["retry_count"] = retry_count
            metadata = {
                "schema_version": SIDECAR_SCHEMA_VERSION,
                "dialogue_id": line["id"],
                "speaker": speaker,
                "delivery": speech_delivery(line),
                "text_sha256": hashlib.sha256(line["text"].encode("utf-8")).hexdigest(),
                "provider": "pocket_tts_raven",
                "voice_id": voice["voice_id"],
                "reference_audio_sha256": reference_hash,
                "runtime": dict(runtime),
                "settings": inputs["settings"],
                "text_policy_version": TEXT_POLICY_VERSION,
                "audio_policy_version": AUDIO_POLICY_VERSION,
                "synthesis_fingerprint": fingerprint,
                "deterministic_bytes": False,
                "output": {
                    "sample_rate_hz": info.sample_rate_hz,
                    "channels": info.channels,
                    "sample_format": info.sample_format,
                    "frame_count": info.frame_count,
                    "duration_seconds": info.duration_seconds,
                    "sha256": sha256_file(output),
                },
                "provider_metadata": provider_metadata,
            }
            sidecar.parent.mkdir(parents=True, exist_ok=True)
            temporary = sidecar.with_name(sidecar.name + ".part")
            try:
                with temporary.open("w", encoding="utf-8") as stream:
                    json.dump(metadata, stream, indent=2, sort_keys=True)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, sidecar)
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
            generated += 1

    return DialogueGenerationResult(generated, reused, tuple(output_paths))


def inspect_wav(path: Path) -> WavInfo:
    """Inspect PCM16 or Raven IEEE-float WAV data and reject malformed samples."""
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise StoryboardAudioError(
            [ValidationIssue(AudioErrorCode.INVALID_WAV, str(path), str(exc))]
        ) from exc

    def invalid(message: str) -> StoryboardAudioError:
        return StoryboardAudioError(
            [ValidationIssue(AudioErrorCode.INVALID_WAV, str(path), message)]
        )

    if len(content) < 12 or content[:4] != b"RIFF" or content[8:12] != b"WAVE":
        raise invalid("not a RIFF/WAVE file")
    declared_size = struct.unpack_from("<I", content, 4)[0] + 8
    if declared_size > len(content):
        raise invalid("truncated RIFF payload")

    format_code = channels = sample_rate = block_align = bits = None
    data = None
    offset = 12
    while offset + 8 <= len(content):
        chunk_id = content[offset:offset + 4]
        chunk_size = struct.unpack_from("<I", content, offset + 4)[0]
        chunk_start = offset + 8
        chunk_end = chunk_start + chunk_size
        if chunk_end > len(content):
            raise invalid(f"truncated {chunk_id!r} chunk")
        if chunk_id == b"fmt " and chunk_size >= 16:
            format_code, channels, sample_rate, _, block_align, bits = struct.unpack_from(
                "<HHIIHH", content, chunk_start
            )
        elif chunk_id == b"data":
            data = content[chunk_start:chunk_end]
        offset = chunk_end + (chunk_size % 2)

    if None in {format_code, channels, sample_rate, block_align, bits} or data is None:
        raise invalid("missing fmt or data chunk")
    if channels <= 0 or sample_rate <= 0 or block_align <= 0:
        raise invalid("invalid channel, sample-rate, or block-alignment metadata")
    if len(data) == 0 or len(data) % block_align:
        raise invalid("empty or misaligned sample data")

    if format_code == 1 and bits == 16:
        sample_format = "pcm_s16le"
    elif format_code == 3 and bits == 32:
        sample_format = "float32le"
        if len(data) % 4:
            raise invalid("misaligned float32 sample data")
        samples = struct.iter_unpack("<f", data)
        if any(not math.isfinite(sample[0]) for sample in samples):
            raise invalid("contains non-finite float samples")
    else:
        raise invalid(f"unsupported WAV format code {format_code} with {bits} bits")

    frame_count = len(data) // block_align
    return WavInfo(
        sample_format=sample_format,
        sample_rate_hz=sample_rate,
        channels=channels,
        bits_per_sample=bits,
        frame_count=frame_count,
        duration_seconds=frame_count / sample_rate,
    )


def normalize_wav_to_pcm16(source: Path, destination: Path) -> WavInfo:
    """Convert Raven mono float32/PCM16 WAV output to canonical mono PCM16."""
    info = inspect_wav(source)
    if info.channels != 1 or info.sample_rate_hz != 24_000:
        raise StoryboardAudioError(
            [ValidationIssue(
                AudioErrorCode.INVALID_WAV,
                str(source),
                "Raven output must be mono at 24000 Hz",
            )]
        )

    content = source.read_bytes()
    data = b""
    offset = 12
    while offset + 8 <= len(content):
        chunk_size = struct.unpack_from("<I", content, offset + 4)[0]
        chunk_start = offset + 8
        chunk_end = chunk_start + chunk_size
        if content[offset:offset + 4] == b"data":
            data = content[chunk_start:chunk_end]
            break
        offset = chunk_end + (chunk_size % 2)

    if info.sample_format == "float32le":
        pcm = bytearray()
        for (sample,) in struct.iter_unpack("<f", data):
            value = max(-1.0, min(1.0, sample))
            pcm.extend(struct.pack("<h", round(value * 32_767)))
        data = bytes(pcm)

    fmt = struct.pack("<HHIIHH", 1, 1, 24_000, 48_000, 2, 16)
    body = b"fmt " + struct.pack("<I", len(fmt)) + fmt
    body += b"data" + struct.pack("<I", len(data)) + data
    output = b"RIFF" + struct.pack("<I", len(body) + 4) + b"WAVE" + body
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".part")
    try:
        with temporary.open("wb") as stream:
            stream.write(output)
            stream.flush()
            os.fsync(stream.fileno())
        normalized = inspect_wav(temporary)
        os.replace(temporary, destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return normalized


def _read_pcm16(path: Path) -> tuple[int, int, list[int]]:
    info = inspect_wav(path)
    if info.sample_format != "pcm_s16le":
        raise StoryboardAudioError(
            [ValidationIssue(
                AudioErrorCode.INVALID_WAV,
                str(path),
                "audio processing requires PCM16 WAV audio",
            )]
        )
    content = path.read_bytes()
    offset = 12
    while offset + 8 <= len(content):
        chunk_size = struct.unpack_from("<I", content, offset + 4)[0]
        chunk_start = offset + 8
        chunk_end = chunk_start + chunk_size
        if content[offset:offset + 4] == b"data":
            interleaved = [sample[0] for sample in struct.iter_unpack(
                "<h", content[chunk_start:chunk_end]
            )]
            if info.channels == 1:
                samples = interleaved
            else:
                samples = [
                    round(sum(interleaved[index:index + info.channels]) / info.channels)
                    for index in range(0, len(interleaved), info.channels)
                ]
            return info.sample_rate_hz, info.channels, samples
        offset = chunk_end + (chunk_size % 2)
    raise AssertionError("inspect_wav accepted a WAV without a data chunk")


def _read_pcm16_mono(path: Path) -> tuple[int, list[int]]:
    sample_rate, channels, samples = _read_pcm16(path)
    if channels != 1:
        raise StoryboardAudioError(
            [ValidationIssue(
                AudioErrorCode.INVALID_WAV,
                str(path),
                "dialogue post-processing requires mono PCM16 WAV audio",
            )]
        )
    return sample_rate, samples


def _resample_linear(
    samples: list[int], source_rate: int, destination_rate: int
) -> list[int]:
    if source_rate == destination_rate or not samples:
        return samples
    output_length = max(1, round(len(samples) * destination_rate / source_rate))
    scale = source_rate / destination_rate
    output: list[int] = []
    for output_index in range(output_length):
        position = output_index * scale
        left = min(math.floor(position), len(samples) - 1)
        right = min(left + 1, len(samples) - 1)
        fraction = position - left
        output.append(round(samples[left] * (1.0 - fraction) + samples[right] * fraction))
    return output


def _trim_and_fade_samples(samples: list[int], sample_rate: int) -> list[int]:
    if not samples or sample_rate <= 0:
        return samples
    peak = max(abs(sample) for sample in samples)
    if peak <= 3:
        return samples
    gate = peak * 0.02
    start = 0
    while start < len(samples) and abs(samples[start]) < gate:
        start += 1
    end = len(samples) - 1
    while end > start and abs(samples[end]) < gate:
        end -= 1
    if end <= start:
        return samples
    padding = round(sample_rate * 0.005)
    start = max(0, start - padding)
    end = min(len(samples) - 1, end + padding)
    trimmed = samples[start:end + 1]
    fade = min(round(sample_rate * 0.008), len(trimmed) // 2)
    for index in range(fade):
        gain = 0.5 * (1.0 - math.cos(math.pi * index / fade))
        trimmed[index] = round(trimmed[index] * gain)
        reverse_index = len(trimmed) - 1 - index
        trimmed[reverse_index] = round(trimmed[reverse_index] * gain)
    return trimmed


def _join_phrase_samples(phrases: list[list[int]], sample_rate: int) -> list[int]:
    pause = [0] * round(sample_rate * 0.08)
    joined: list[int] = []
    for index, phrase in enumerate(phrases):
        if index:
            joined.extend(pause)
        joined.extend(phrase)
    return joined


def _write_pcm16_atomic(path: Path, samples: list[int], sample_rate: int) -> None:
    data = struct.pack(f"<{len(samples)}h", *samples)
    fmt = struct.pack("<HHIIHH", 1, 1, sample_rate, sample_rate * 2, 2, 16)
    body = b"fmt " + struct.pack("<I", len(fmt)) + fmt
    body += b"data" + struct.pack("<I", len(data)) + data
    content = b"RIFF" + struct.pack("<I", len(body) + 4) + b"WAVE" + body
    temporary = path.with_name(path.name + ".part")
    try:
        with temporary.open("wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        inspect_wav(temporary)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def postprocess_dialogue_wav(source: Path, destination: Path) -> WavInfo:
    """Trim silence and fade the boundaries of canonical Raven output."""
    sample_rate, samples = _read_pcm16_mono(source)
    if sample_rate != 24_000:
        raise StoryboardAudioError(
            [ValidationIssue(
                AudioErrorCode.INVALID_WAV,
                str(source),
                "Raven output must be mono at 24000 Hz",
            )]
        )
    _write_pcm16_atomic(
        destination, _trim_and_fade_samples(samples, sample_rate), sample_rate
    )
    return inspect_wav(destination)


def condition_reference_wav(source: Path, destination: Path) -> WavInfo:
    """Write a trimmed and conservatively normalized reference derivative."""
    sample_rate, _, samples = _read_pcm16(source)
    peak = max((abs(sample) for sample in samples), default=0)
    if peak <= 3:
        raise StoryboardAudioError(
            [ValidationIssue(
                AudioErrorCode.VOICE_INVALID,
                str(source),
                "reference audio is effectively silent",
            )]
        )
    clipped = sum(abs(sample) >= 32_700 for sample in samples)
    if clipped / len(samples) > 0.01:
        raise StoryboardAudioError(
            [ValidationIssue(
                AudioErrorCode.VOICE_INVALID,
                str(source),
                "reference audio is severely clipped",
            )]
        )
    gate = peak * 0.02
    start = 0
    while start < len(samples) and abs(samples[start]) < gate:
        start += 1
    end = len(samples) - 1
    while end > start and abs(samples[end]) < gate:
        end -= 1
    trimmed = samples[start:end + 1]
    magnitudes = sorted(abs(sample) for sample in trimmed)
    p99 = magnitudes[math.floor((len(magnitudes) - 1) * 0.99)]
    if p99 <= 3:
        raise StoryboardAudioError(
            [ValidationIssue(
                AudioErrorCode.VOICE_INVALID,
                str(source),
                "reference speech level is too low",
            )]
        )
    gain = max(1.0, min(12.0, (0.9 * 32_767) / p99))
    conditioned = [
        max(-32_768, min(32_767, round(sample * gain))) for sample in trimmed
    ]
    conditioned = _resample_linear(conditioned, sample_rate, 24_000)
    _write_pcm16_atomic(destination, conditioned, 24_000)
    return inspect_wav(destination)


def sidecar_matches(audio_path: Path, sidecar_path: Path, fingerprint: str) -> bool:
    """Return whether a complete WAV has a current synthesis sidecar."""
    if not audio_path.is_file() or not sidecar_path.is_file():
        return False
    try:
        sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
        if sidecar.get("schema_version") != SIDECAR_SCHEMA_VERSION:
            return False
        if sidecar.get("synthesis_fingerprint") != fingerprint:
            return False
        inspect_wav(audio_path)
    except (OSError, json.JSONDecodeError, AttributeError, StoryboardAudioError):
        return False
    return True