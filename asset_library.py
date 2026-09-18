"""Assets: ``project.assets`` entries (characters and items) and mutations.

An asset is the referable identity primitive: characters carry a
description, image references, and (optionally) a voice configuration;
items carry a description and image references. Images are Image Library
files referenced by path; assets are referenced from other surfaces as
``@<asset-id>``.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any, Mapping

from studio.shared import atomic_write_bytes

ASSET_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}")
ASSET_KINDS = ("character", "item")


class AssetLibraryError(ValueError):
    pass


def _assets(storyboard: Mapping[str, Any]) -> dict[str, Any]:
    project = storyboard.get("project", {})
    assets = project.get("assets", {}) if isinstance(project, dict) else {}
    return assets if isinstance(assets, dict) else {}


def get_asset(storyboard: Mapping[str, Any], asset_id: str) -> dict[str, Any] | None:
    asset = _assets(storyboard).get(asset_id)
    return asset if isinstance(asset, dict) else None


def validate_id(asset_id: object) -> str:
    if not isinstance(asset_id, str) or not ASSET_ID_PATTERN.fullmatch(asset_id):
        raise AssetLibraryError(
            "asset id must use letters, digits, underscores, or hyphens "
            "(1-80 characters)"
        )
    return asset_id


def validate_kind(kind: object) -> str:
    if kind not in ASSET_KINDS:
        raise AssetLibraryError("asset kind must be 'character' or 'item'")
    return kind


def create_asset(storyboard: Mapping[str, Any], *, asset_id: str,
                 kind: str, description: str = "") -> dict[str, Any]:
    asset_id = validate_id(asset_id)
    validate_kind(kind)
    if asset_id in _assets(storyboard):
        raise AssetLibraryError(f"asset already exists: {asset_id}")
    updated = copy.deepcopy(dict(storyboard))
    project = updated.setdefault("project", {})
    assets = project.setdefault("assets", {})
    if not isinstance(assets, dict):
        raise AssetLibraryError("project.assets must be an object")
    assets[asset_id] = {"kind": kind, "description": description, "images": []}
    return updated


def update_asset(storyboard: Mapping[str, Any], asset_id: str, *,
                 description: str | None = None) -> dict[str, Any]:
    asset_id = validate_id(asset_id)
    asset = get_asset(storyboard, asset_id)
    if asset is None:
        raise AssetLibraryError(f"unknown asset: {asset_id}")
    updated = copy.deepcopy(dict(storyboard))
    target = updated["project"]["assets"][asset_id]
    if description is not None:
        if not isinstance(description, str) or len(description) > 20_000:
            raise AssetLibraryError("description must be 1 to 20000 characters")
        target["description"] = description
    return updated


def delete_asset(storyboard: Mapping[str, Any], asset_id: str) -> dict[str, Any]:
    asset_id = validate_id(asset_id)
    if get_asset(storyboard, asset_id) is None:
        raise AssetLibraryError(f"unknown asset: {asset_id}")
    updated = copy.deepcopy(dict(storyboard))
    del updated["project"]["assets"][asset_id]
    return updated



def attach_image(storyboard: Mapping[str, Any], asset_id: str,
                 file: str) -> dict[str, Any]:
    asset_id = validate_id(asset_id)
    asset = get_asset(storyboard, asset_id)
    if asset is None:
        raise AssetLibraryError(f"unknown asset: {asset_id}")
    if not isinstance(file, str) or not file:
        raise AssetLibraryError("attach-image requires a file path")
    updated = copy.deepcopy(dict(storyboard))
    images = updated["project"]["assets"][asset_id].setdefault("images", [])
    if file not in images:
        images.append(file)
    return updated


def detach_image(storyboard: Mapping[str, Any], asset_id: str,
                 file: str) -> dict[str, Any]:
    asset_id = validate_id(asset_id)
    asset = get_asset(storyboard, asset_id)
    if asset is None:
        raise AssetLibraryError(f"unknown asset: {asset_id}")
    updated = copy.deepcopy(dict(storyboard))
    images = updated["project"]["assets"][asset_id].setdefault("images", [])
    if file not in images:
        raise AssetLibraryError("image is not attached to this asset")
    images.remove(file)
    return updated


def bind_voice(storyboard: Mapping[str, Any], asset_id: str, *,
               provider: str, reference_audio: str,
               settings: dict | None = None) -> dict[str, Any]:
    asset_id = validate_id(asset_id)
    asset = get_asset(storyboard, asset_id)
    if asset is None:
        raise AssetLibraryError(f"unknown asset: {asset_id}")
    if asset.get("kind") != "character":
        raise AssetLibraryError("only characters can carry a voice")
    updated = copy.deepcopy(dict(storyboard))
    updated["project"]["assets"][asset_id]["voice"] = {
        "provider": provider,
        "reference_audio": reference_audio,
        "settings": settings or {},
    }
    return updated


def unbind_voice(storyboard: Mapping[str, Any], asset_id: str) -> dict[str, Any]:
    asset_id = validate_id(asset_id)
    asset = get_asset(storyboard, asset_id)
    if asset is None:
        raise AssetLibraryError(f"unknown asset: {asset_id}")
    updated = copy.deepcopy(dict(storyboard))
    updated["project"]["assets"][asset_id].pop("voice", None)
    return updated


def bound_shots(storyboard: Mapping[str, Any], asset_id: str) -> list[str]:
    users = []
    for shot in storyboard.get("shots", []) or []:
        if not isinstance(shot, dict):
            continue
        start_image = shot.get("start_image", {})
        bindings = start_image.get("assets", []) \
            if isinstance(start_image, dict) else []
        for binding in bindings:
            if isinstance(binding, dict) and binding.get("asset") == asset_id:
                users.append(str(shot.get("id", "?")))
                break
    return sorted(set(users))


def resolve_refs(storyboard: Mapping[str, Any],
                 values: list[str]) -> tuple[list[str], list[str]]:
    """Resolve ``@asset-id`` tokens to the asset's first image.

    Returns (resolved_files, unresolved_asset_ids).
    """
    resolved: list[str] = []
    missing: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        if value.startswith("@"):
            asset = get_asset(storyboard, value[1:])
            images = asset.get("images", []) if isinstance(asset, dict) else []
            if not images:
                missing.append(value)
                continue
            if images[0] not in resolved:
                resolved.append(images[0])
        elif value not in resolved:
            resolved.append(value)
    return resolved, missing

