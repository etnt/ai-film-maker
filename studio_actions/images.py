"""Image Library actions: create, upload, delete, motion, extraction."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import motion as motion_mod
from image_library import (
    ImageLibraryError, default_images_root, generation_allowlist, get_entry,
    register_upload, slugify, unique_id,
)

IMAGE_ACTIONS = frozenset({
    "create-image", "upload-image", "delete-image", "generate-motion",
    "extract-motion-frame", "clear-motion-scratch",
})

ASPECT_RATIOS = ("16:9", "3:4", "4:3", "1:1", "9:16")


def _load(server) -> dict:
    try:
        return json.loads(server.storyboard_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ImageLibraryError(f"could not read storyboard: {exc}") from exc


def _require_image(storyboard: dict, image_id: object) -> tuple[str, dict]:
    if not isinstance(image_id, str) or not image_id:
        raise ImageLibraryError("image_id is required")
    entry = get_entry(storyboard, image_id)
    if entry is None:
        raise ImageLibraryError(f"unknown image: {image_id}")
    return image_id, entry


def validate_image_action(server, action: str, *, image_id=None,
                    image_prompt=None, source_image=None,
                    reference_images=None, aspect_ratio=None, model=None,
                    caption=None, image_data=None, motion_file=None,
                    frame_timestamp=None, motion_prompt=None) -> dict:
    storyboard = _load(server)
    project_dir = server.storyboard_path.parent

    if action == "create-image":
        return _validate_create(
            server, storyboard, project_dir, image_id=image_id,
            image_prompt=image_prompt, source_image=source_image,
            reference_images=reference_images, aspect_ratio=aspect_ratio,
            model=model, caption=caption)
    if action == "upload-image":
        return _validate_upload(server, storyboard, project_dir,
                                image_id=image_id, caption=caption,
                                aspect_ratio=aspect_ratio,
                                image_data=image_data)
    if action == "delete-image":
        image_id, entry = _require_image(storyboard, image_id)
        file_path = (server.base / entry["file"]).resolve()
        return {"kind": "delete", "image_id": image_id, "file": file_path}
    if action == "generate-motion":
        return _validate_motion(server, storyboard, project_dir,
                                image_id=image_id,
                                motion_prompt=motion_prompt)
    if action == "extract-motion-frame":
        return _validate_extract(server, storyboard, project_dir,
                                 image_id=image_id, motion_file=motion_file,
                                 frame_timestamp=frame_timestamp)
    if action == "clear-motion-scratch":
        image_id, _entry = _require_image(storyboard, image_id)
        return {"kind": "clear-scratch", "image_id": image_id}
    raise ImageLibraryError(f"unknown image action: {action}")


def _validate_create(server, storyboard: dict, project_dir: Path, *,
                     image_id, image_prompt, source_image,
                     reference_images, aspect_ratio, model,
                     caption) -> dict:
    if not server.api_key:
        raise ImageLibraryError(
            "image generation requires an OpenRouter API key")
    if not isinstance(image_prompt, str) or not image_prompt.strip() \
            or len(image_prompt) > 20_000:
        raise ImageLibraryError(
            "image_prompt must contain 1 to 20000 characters")
    if aspect_ratio is not None and aspect_ratio not in ASPECT_RATIOS:
        raise ImageLibraryError("aspect_ratio is not supported")
    if model is not None and (not isinstance(model, str) or len(model) > 120):
        raise ImageLibraryError("model is invalid")
    allowlist = generation_allowlist(storyboard, server.base, project_dir)
    source = None
    if source_image is not None:
        if not isinstance(source_image, str) or source_image not in allowlist:
            raise ImageLibraryError("source image is not registered")
        source = allowlist[source_image]
    from asset_library import resolve_refs
    references: list[Path] = []
    if reference_images is not None:
        if not isinstance(reference_images, list) or not all(
                isinstance(item, str) for item in reference_images):
            raise ImageLibraryError(
                "reference_images must be a list of image paths")
        resolved, missing = resolve_refs(storyboard, reference_images)
        if missing:
            raise ImageLibraryError(
                "asset has no images to reference: " + ", ".join(missing))
        for item in resolved:
            path = allowlist.get(item)
            if path is None:
                raise ImageLibraryError(f"image is not registered: {item}")
            if path != source and path not in references:
                references.append(path)
    base_id = image_id if isinstance(image_id, str) and image_id \
        else slugify(image_prompt.strip()[:60])
    final_id = unique_id(storyboard, base_id)
    output = default_images_root(
        storyboard, server.base, project_dir) / f"{final_id}.png"
    selected_model = model if isinstance(model, str) and model else \
        (storyboard.get("project", {}).get("models", {}) or {}).get(
            "image", "openai/gpt-image-2")
    command = [sys.executable,
               str(Path(__file__).resolve().parents[1] / "generate_image.py")]
    for image_input in ([source] if source is not None else []) + references:
        command += ["-i", str(image_input)]
    command += ["-p", image_prompt.strip(), "-o", str(output),
                "-m", selected_model,
                "--aspect-ratio", aspect_ratio or "16:9"]
    return {
        "kind": "subprocess", "generator": "generate_image.py",
        "command": command, "output": output, "image_id": final_id,
        "caption": image_prompt.strip().splitlines()[0][:200],
        "aspect_ratio": aspect_ratio or "16:9",
    }



def _validate_upload(server, storyboard: dict, project_dir: Path, *,
                     image_id, caption, aspect_ratio, image_data) -> dict:
    from image_library import decode_image_data
    if not isinstance(image_id, str) or not image_id:
        raise ImageLibraryError("image_id is required")
    image_bytes, suffix = decode_image_data(image_data)
    if not isinstance(caption, str) or not caption.strip():
        raise ImageLibraryError("caption is required for uploads")
    final_id = unique_id(storyboard, image_id)
    output = default_images_root(
        storyboard, server.base, project_dir) / f"{final_id}{suffix}"
    if output.exists():
        raise ImageLibraryError(f"image file already exists: {output}")
    return {
        "kind": "write", "image_bytes": image_bytes, "output": output,
        "image_id": final_id, "caption": caption.strip()[:200],
        "aspect_ratio": aspect_ratio or "16:9",
    }


def _validate_motion(server, storyboard: dict, project_dir: Path, *,
                     image_id, motion_prompt) -> dict:
    if not server.api_key:
        raise ImageLibraryError(
            "motion generation requires an OpenRouter API key")
    image_id, entry = _require_image(storyboard, image_id)
    if not isinstance(motion_prompt, str) or not motion_prompt.strip() \
            or len(motion_prompt) > 8_000:
        raise ImageLibraryError(
            "motion prompt must contain 1 to 8000 characters")
    source = (server.base / entry["file"]).resolve()
    if not source.is_file():
        raise ImageLibraryError("image file is missing from disk")
    output = motion_mod.new_motion_clip(project_dir, image_id)
    aspect = entry.get("aspect_ratio", "16:9")
    command = motion_mod.motion_command(
        python=sys.executable,
        generator=Path(__file__).resolve().parents[1] / "generate_video.py",
        source=source, prompt=motion_prompt, output=output,
        aspect_ratio=aspect if aspect in ASPECT_RATIOS else "16:9",
    )
    return {"kind": "subprocess", "generator": "generate_video.py",
            "command": command, "output": output}


def _validate_extract(server, storyboard: dict, project_dir: Path, *,
                      image_id, motion_file, frame_timestamp) -> dict:
    image_id, _entry = _require_image(storyboard, image_id)
    base_id = unique_id(storyboard, f"{image_id}-frame")
    target = default_images_root(
        storyboard, server.base, project_dir) / f"{base_id}.png"
    return {
        "kind": "extract", "image_id": image_id,
        "motion_file": motion_file, "frame_timestamp": frame_timestamp,
        "target": target, "entry_id": base_id,
    }







def execute_image_action(server, job_id: str, action: str, plan: dict) -> tuple[str, str]:
    """Run the validated plan; records library entries where appropriate."""
    import os
    from image_library import add_entry, delete_entry
    from studio.shared import atomic_write_bytes, atomic_write_storyboard

    kind = plan["kind"]
    if kind == "subprocess":
        environment = dict(os.environ)
        if server.api_key:
            environment["OPENROUTER_API_KEY"] = server.api_key
        returncode, output = server.run_action_command(
            job_id, action, plan["command"], environment)
        if returncode != 0:
            return "failed", output
        noun = "Image" if action == "create-image" else "Motion clip"
        output = f"{noun} saved: {plan['output']}\n{output}"
    elif kind == "write":
        atomic_write_bytes(plan["output"], plan["image_bytes"])
        output = f"Image added: {plan['output']}"
    elif kind == "delete":
        if plan["file"].is_file():
            plan["file"].unlink()
        output = f"Image removed from library: {plan['image_id']}"
    elif kind == "extract":
        target = motion_mod.extract_frame(
            project_dir=server.storyboard_path.parent,
            image_id=plan["image_id"], motion_file=plan["motion_file"],
            timestamp=plan["frame_timestamp"], target=plan["target"])
        output = f"Frame saved: {target}"
    elif kind == "clear-scratch":
        removed = motion_mod.clear_scratch(
            server.storyboard_path.parent, plan["image_id"])
        output = f"Removed {removed} scratch motion clip(s)."
    else:
        return "failed", f"unknown plan kind: {kind}"

    storyboard = _load(server)
    records_entry = kind == "extract" or kind == "write" \
        or (kind == "subprocess" and action == "create-image")
    if kind == "delete":
        storyboard = delete_entry(storyboard, plan["image_id"])
    elif records_entry:
        storyboard = add_entry(
            storyboard,
            image_id=plan["entry_id"] if kind == "extract" else plan["image_id"],
            file=Path(plan["output"] if kind != "extract"
                      else plan["target"]).resolve().relative_to(
                server.base.resolve()).as_posix(),
            aspect_ratio=plan.get("aspect_ratio", "16:9"),
            caption=plan.get("caption"))
    if kind in {"subprocess", "write", "extract", "delete"}:
        atomic_write_storyboard(server.storyboard_path, storyboard)
    return "succeeded", output
