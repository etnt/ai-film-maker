"""Settings actions: project-level model defaults."""

from __future__ import annotations

import json

from studio.shared import atomic_write_storyboard

SETTINGS_ACTIONS = frozenset({"update-settings"})

MODEL_KEYS = ("image", "video", "assist")


def validate_settings_action(server, action: str, *, settings=None) -> dict:
    if not isinstance(settings, dict):
        raise ValueError("settings must be an object")
    models = {}
    for key in MODEL_KEYS:
        value = settings.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 120:
            raise ValueError(f"settings.{key} must be a model slug")
        models[key] = value.strip()
    return {"models": models}


def execute_settings_action(server, job_id: str, action: str, plan: dict) -> tuple[str, str]:
    storyboard = json.loads(server.storyboard_path.read_text(encoding="utf-8"))
    project = storyboard.setdefault("project", {})
    project["models"] = plan["models"]
    atomic_write_storyboard(server.storyboard_path, storyboard)
    return "succeeded", "Settings saved."
