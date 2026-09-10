"""Structured, review-only sound candidate requests for storyboard shots."""

from __future__ import annotations

import json
import math
import os
import re
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from stable_audio_3_mlx import StableAudio3Error, generate_candidates


SUPPORTED_CANDIDATE_PROVIDER = "stable_audio_3_mlx"
EXTERNAL_AMBIENCE_PROVIDER = "external"
REQUEST_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]*")
COMMON_FIELDS = frozenset({"id", "kind", "provider", "prompt", "target_file"})
GENERATION_FIELDS = frozenset({
    "output_dir", "duration_seconds", "seed", "candidate_count"
})


class SoundRequestError(ValueError):
    pass


@dataclass(frozen=True)
class SoundRequest:
    shot_id: str
    request_id: str
    kind: str
    provider: str
    prompt: str
    target_file: Path
    output_dir: Path | None = None
    duration_seconds: float | None = None
    seed: int | None = None
    candidate_count: int | None = None

    @property
    def candidate_report(self) -> Path | None:
        return None if self.output_dir is None else self.output_dir / "report.json"


def _project_path(value: object, *, base: Path, project_dir: Path,
                  field: str, suffix: str | None = None) -> Path:
    if not isinstance(value, str) or not value:
        raise SoundRequestError(f"{field} must be a non-empty path")
    path = (base / value).resolve()
    if not path.is_relative_to(project_dir.resolve()):
        raise SoundRequestError(f"{field} must remain inside the storyboard project")
    if suffix is not None and path.suffix.lower() != suffix:
        raise SoundRequestError(f"{field} must end in {suffix}")
    return path


def sound_requests_for_shot(storyboard: Mapping[str, Any], shot_id: str, *,
                            base: Path, project_dir: Path) -> list[SoundRequest]:
    shot = next(
        (item for item in storyboard.get("shots", [])
         if isinstance(item, dict) and item.get("id") == shot_id),
        None,
    )
    if shot is None:
        raise SoundRequestError(f"unknown shot id: {shot_id}")
    values = shot.get("sound_requests", [])
    if not isinstance(values, list):
        raise SoundRequestError(f"shots.{shot_id}.sound_requests must be an array")

    requests = []
    seen_ids: set[str] = set()
    seen_paths: set[Path] = set()
    for index, value in enumerate(values):
        location = f"shots.{shot_id}.sound_requests[{index}]"
        if not isinstance(value, dict):
            raise SoundRequestError(f"{location} must be an object")
        request_id = value.get("id")
        if not isinstance(request_id, str) or not REQUEST_ID_PATTERN.fullmatch(request_id):
            raise SoundRequestError(f"{location}.id must use lowercase letters, digits, and hyphens")
        if request_id in seen_ids:
            raise SoundRequestError(f"duplicate sound request id: {request_id}")
        seen_ids.add(request_id)
        kind = value.get("kind")
        if kind not in {"foley", "ambience"}:
            raise SoundRequestError(f"{location}.kind must be foley or ambience")
        provider = value.get("provider")
        if provider not in {SUPPORTED_CANDIDATE_PROVIDER, EXTERNAL_AMBIENCE_PROVIDER}:
            raise SoundRequestError(f"{location}.provider is unsupported: {provider}")
        allowed_fields = COMMON_FIELDS | (
            GENERATION_FIELDS if provider == SUPPORTED_CANDIDATE_PROVIDER else set()
        )
        unknown = sorted(set(value) - allowed_fields)
        if unknown:
            raise SoundRequestError(
                f"{location} has unknown fields: {', '.join(unknown)}"
            )
        prompt = value.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip() or "\n" in prompt:
            raise SoundRequestError(f"{location}.prompt must be one non-empty line")
        target_file = _project_path(
            value.get("target_file"), base=base, project_dir=project_dir,
            field=f"{location}.target_file", suffix=".wav",
        )
        if target_file in seen_paths:
            raise SoundRequestError(f"duplicate sound request path: {target_file}")
        seen_paths.add(target_file)
        if provider == EXTERNAL_AMBIENCE_PROVIDER:
            requests.append(SoundRequest(
                shot_id, request_id, kind, provider, prompt.strip(), target_file
            ))
            continue

        output_dir = _project_path(
            value.get("output_dir"), base=base, project_dir=project_dir,
            field=f"{location}.output_dir",
        )
        if output_dir in seen_paths:
            raise SoundRequestError(f"duplicate sound request path: {output_dir}")
        seen_paths.add(output_dir)
        duration = value.get("duration_seconds")
        seed = value.get("seed")
        candidate_count = value.get("candidate_count", 3)
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) \
                or not math.isfinite(duration) or not 1 <= float(duration) <= 30:
            raise SoundRequestError(f"{location}.duration_seconds must be between 1 and 30")
        if isinstance(candidate_count, bool) or not isinstance(candidate_count, int) \
                or not 1 <= candidate_count <= 20:
            raise SoundRequestError(f"{location}.candidate_count must be between 1 and 20")
        if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0 \
                or seed + candidate_count - 1 > 2 ** 32 - 1:
            raise SoundRequestError(f"{location}.seed is outside the supported range")
        requests.append(SoundRequest(
            shot_id, request_id, kind, provider, prompt.strip(), target_file,
            output_dir, float(duration), seed, candidate_count,
        ))
    return requests


def validate_sound_requests(storyboard: Mapping[str, Any], *, base: Path,
                            project_dir: Path,
                            selected: set[str] | None = None) -> int:
    shots = storyboard.get("shots", [])
    if not isinstance(shots, list):
        raise SoundRequestError("shots must be an array")
    shot_ids = [
        shot.get("id") for shot in shots
        if isinstance(shot, dict) and isinstance(shot.get("id"), str)
    ]
    if selected:
        missing = selected - set(shot_ids)
        if missing:
            raise SoundRequestError(f"unknown shot id: {sorted(missing)[0]}")
    total = 0
    for shot_id in shot_ids:
        if selected and shot_id not in selected:
            continue
        total += len(sound_requests_for_shot(
            storyboard, shot_id, base=base, project_dir=project_dir
        ))
    return total


def generate_sound_request(storyboard: Mapping[str, Any], shot_id: str,
                           request_id: str, *, base: Path,
                           project_dir: Path) -> Path:
    request = next(
        (item for item in sound_requests_for_shot(
            storyboard, shot_id, base=base, project_dir=project_dir
        ) if item.request_id == request_id),
        None,
    )
    if request is None:
        raise SoundRequestError(f"unknown sound request id for {shot_id}: {request_id}")
    if request.provider != SUPPORTED_CANDIDATE_PROVIDER or request.output_dir is None:
        raise SoundRequestError(
            f"{request.request_id} has no automatic candidate generator configured"
        )
    output_dir = request.output_dir
    seed = request.seed
    if request.candidate_report is not None and request.candidate_report.is_file():
        try:
            previous = json.loads(request.candidate_report.read_text(encoding="utf-8"))
            settings = previous["settings"]
            previous_seed = settings["base_seed"]
            previous_count = settings["candidate_count"]
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
            raise SoundRequestError(
                f"existing candidate report is invalid: {request.candidate_report}"
            ) from exc
        if isinstance(previous_seed, bool) or not isinstance(previous_seed, int) \
                or isinstance(previous_count, bool) or not isinstance(previous_count, int) \
                or previous_seed < 0 or previous_count < 1:
            raise SoundRequestError(
                f"existing candidate report has invalid seed settings: {request.candidate_report}"
            )
        seed = previous_seed + previous_count
    if seed is None or request.candidate_count is None \
            or seed + request.candidate_count - 1 > 2 ** 32 - 1:
        raise SoundRequestError("candidate seed range is exhausted")
    generation_dir = output_dir
    backup_dir: Path | None = None
    if output_dir.exists():
        token = secrets.token_hex(6)
        generation_dir = output_dir.with_name(f".{output_dir.name}-regenerate-{token}")
        backup_dir = output_dir.with_name(f".{output_dir.name}-backup-{token}")
    try:
        generate_candidates(
            prompt=request.prompt,
            output_dir=generation_dir,
            seed=seed,
            candidates=request.candidate_count,
            seconds=request.duration_seconds,
        )
        if backup_dir is not None:
            os.replace(output_dir, backup_dir)
            try:
                os.replace(generation_dir, output_dir)
            except BaseException:
                os.replace(backup_dir, output_dir)
                raise
            shutil.rmtree(backup_dir)
        return output_dir / "report.json"
    except StableAudio3Error as exc:
        raise SoundRequestError(str(exc)) from exc
    except OSError as exc:
        raise SoundRequestError(f"could not publish candidate set: {exc}") from exc
    finally:
        if generation_dir != output_dir and generation_dir.exists():
            shutil.rmtree(generation_dir)
        if backup_dir is not None and backup_dir.exists() and not output_dir.exists():
            os.replace(backup_dir, output_dir)
