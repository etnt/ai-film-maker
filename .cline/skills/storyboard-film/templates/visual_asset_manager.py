"""Candidate inventory and explicit approval for storyboard visual assets."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


CANDIDATE_REPORT_SCHEMA_VERSION = 1
APPROVAL_SCHEMA_VERSION = 1
ASSET_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
CANDIDATE_FILE_PATTERN = re.compile(
    r"candidate-[0-9]{8}T[0-9]{6}Z\.(?:png|jpe?g|webp)"
)


class VisualAssetManagerError(ValueError):
    """Raised when a visual asset candidate cannot be trusted or promoted."""


@dataclass(frozen=True)
class VisualAssetCandidate:
    path: Path
    report_path: Path
    asset_id: str
    reference_id: str
    created_at: str
    sha256: str
    size: int


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _asset_id(value: str) -> str:
    if not isinstance(value, str) or not ASSET_ID_PATTERN.fullmatch(value):
        raise VisualAssetManagerError("asset ID is invalid")
    return value


def _inside(path: Path, root: Path, label: str) -> Path:
    resolved = path.resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError as exc:
        raise VisualAssetManagerError(f"{label} is outside the project") from exc
    return resolved


def candidate_directory(project_dir: Path, asset_id: str) -> Path:
    return project_dir.resolve() / "images" / "candidates" / "assets" / _asset_id(asset_id)


def _load_candidate(report_path: Path, asset_id: str) -> VisualAssetCandidate:
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise VisualAssetManagerError(f"candidate report is invalid: {exc}") from exc
    expected = {
        "schema_version", "asset_id", "reference_id", "created_at",
        "prompt_file", "model", "candidate",
    }
    if not isinstance(report, dict) or set(report) != expected:
        raise VisualAssetManagerError("candidate report fields are invalid")
    if report["schema_version"] != CANDIDATE_REPORT_SCHEMA_VERSION:
        raise VisualAssetManagerError("candidate report schema is unsupported")
    if report["asset_id"] != asset_id:
        raise VisualAssetManagerError("candidate report asset ID does not match")
    if not isinstance(report["reference_id"], str) or not report["reference_id"]:
        raise VisualAssetManagerError("candidate report reference ID is invalid")
    if not isinstance(report["created_at"], str) or not report["created_at"]:
        raise VisualAssetManagerError("candidate report creation time is invalid")
    candidate = report["candidate"]
    if not isinstance(candidate, dict) or set(candidate) != {"file", "sha256", "size"}:
        raise VisualAssetManagerError("candidate report media is invalid")
    filename = candidate["file"]
    if not isinstance(filename, str) or not CANDIDATE_FILE_PATTERN.fullmatch(filename):
        raise VisualAssetManagerError("candidate filename is invalid")
    path = report_path.parent / filename
    if not path.is_file():
        raise VisualAssetManagerError("candidate image does not exist")
    if not isinstance(candidate["size"], int) or isinstance(candidate["size"], bool):
        raise VisualAssetManagerError("candidate size is invalid")
    if path.stat().st_size != candidate["size"] \
            or sha256_file(path) != candidate["sha256"]:
        raise VisualAssetManagerError("candidate checksum or size does not match report")
    return VisualAssetCandidate(
        path=path.resolve(),
        report_path=report_path.resolve(),
        asset_id=asset_id,
        reference_id=report["reference_id"],
        created_at=report["created_at"],
        sha256=candidate["sha256"],
        size=candidate["size"],
    )


def list_visual_asset_candidates(project_dir: Path,
                                 asset_id: str) -> list[VisualAssetCandidate]:
    directory = candidate_directory(project_dir, asset_id)
    if not directory.is_dir():
        return []
    candidates = []
    for report_path in sorted(directory.glob("candidate-*.json"), reverse=True):
        try:
            candidates.append(_load_candidate(report_path, asset_id))
        except VisualAssetManagerError:
            continue
    return candidates


def approve_visual_asset_candidate(*, project_dir: Path, asset_id: str,
                                   reference_id: str, candidate_file: str,
                                   canonical: Path, reviewer: str) -> Path:
    project_dir = project_dir.resolve()
    asset_id = _asset_id(asset_id)
    if not isinstance(candidate_file, str) \
            or not CANDIDATE_FILE_PATTERN.fullmatch(candidate_file):
        raise VisualAssetManagerError("candidate filename is invalid")
    reviewer = reviewer.strip() if isinstance(reviewer, str) else ""
    if not reviewer or "\n" in reviewer or len(reviewer) > 100:
        raise VisualAssetManagerError(
            "reviewer must be one non-empty line of at most 100 characters"
        )
    directory = candidate_directory(project_dir, asset_id)
    report_path = directory / Path(candidate_file).with_suffix(".json").name
    candidate = _load_candidate(report_path, asset_id)
    if candidate.reference_id != reference_id:
        raise VisualAssetManagerError(
            "candidate reference ID does not match approval target"
        )
    canonical = _inside(canonical, project_dir, "canonical image")
    canonical.parent.mkdir(parents=True, exist_ok=True)
    sidecar = canonical.with_suffix(".asset.json")
    versions = project_dir / "images" / "versions" / "assets" / asset_id
    versions.mkdir(parents=True, exist_ok=True)
    previous_version = None
    previous_sha256 = None
    if canonical.is_file():
        previous_sha256 = sha256_file(canonical)
        previous_version = versions / f"{previous_sha256[:16]}-{canonical.name}"
        if not previous_version.exists():
            shutil.copy2(canonical, previous_version)

    approved_at = datetime.now(timezone.utc).isoformat()
    provenance = {
        "schema_version": APPROVAL_SCHEMA_VERSION,
        "asset_id": asset_id,
        "reference_id": candidate.reference_id,
        "approved_at": approved_at,
        "reviewer": reviewer,
        "candidate_file": candidate.path.relative_to(project_dir).as_posix(),
        "candidate_report": candidate.report_path.relative_to(project_dir).as_posix(),
        "candidate_sha256": candidate.sha256,
        "canonical_file": canonical.relative_to(project_dir).as_posix(),
        "previous_sha256": previous_sha256,
        "previous_version": (
            previous_version.relative_to(project_dir).as_posix()
            if previous_version is not None else None
        ),
    }
    staging = Path(tempfile.mkdtemp(prefix=f".{canonical.stem}-approve-",
                                   dir=canonical.parent))
    staged_image = staging / canonical.name
    staged_sidecar = staging / sidecar.name
    old_image = staging / "old-image"
    old_sidecar = staging / "old-sidecar"
    try:
        shutil.copy2(candidate.path, staged_image)
        staged_sidecar.write_text(
            json.dumps(provenance, indent=2) + "\n", encoding="utf-8"
        )
        if canonical.exists():
            shutil.copy2(canonical, old_image)
        if sidecar.exists():
            shutil.copy2(sidecar, old_sidecar)
        os.replace(staged_image, canonical)
        try:
            os.replace(staged_sidecar, sidecar)
        except Exception:
            if old_image.exists():
                os.replace(old_image, canonical)
            else:
                canonical.unlink(missing_ok=True)
            raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return sidecar
