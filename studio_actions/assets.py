"""Asset actions: create, edit, images, and voice binding."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from asset_library import (
    AssetLibraryError, attach_image, bind_voice, bound_shots, create_asset,
    delete_asset, detach_image, get_asset, resolve_refs, unbind_voice,
    update_asset, validate_id,
)

ASSET_ACTIONS = frozenset({
    "create-asset", "update-asset", "delete-asset", "attach-image",
    "detach-image", "generate-asset-image", "upload-asset-image",
    "bind-voice", "unbind-voice", "test-voice",
})


def _wav_signature(data: bytes) -> bool:
    return data.startswith(b"RIFF") and data[8:12] == b"WAVE"


def _mp3_signature(data: bytes) -> bool:
    return data.startswith(b"ID3") or (
        len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0)


AUDIO_DATA_TYPES: dict[str, tuple[str, Any]] = {
    "audio/wav": (".wav", _wav_signature),
    "audio/wave": (".wav", _wav_signature),
    "audio/x-wav": (".wav", _wav_signature),
    "audio/mpeg": (".mp3", _mp3_signature),
    "audio/mp3": (".mp3", _mp3_signature),
}


def _load(server) -> dict:
    try:
        return json.loads(server.storyboard_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AssetLibraryError(f"could not read storyboard: {exc}") from exc


def validate_asset_action(server, action: str, *, asset_id=None, kind=None,
                    description=None, file=None, image_prompt=None,
                    aspect_ratio=None, model=None, caption=None,
                    image_data=None, voice_audio_data=None,
                    voice_text=None, image_id=None) -> dict:
    storyboard = _load(server)
    project_dir = server.storyboard_path.parent

    if action == "create-asset":
        if not isinstance(description, str) or not description.strip():
            raise AssetLibraryError("description is required")
        updated = create_asset(storyboard, asset_id=str(asset_id),
                               kind=str(kind), description=description.strip())
        return {"kind": "mutate", "storyboard": updated,
                "output_message": f"Asset created: {asset_id} ({kind})"}
    if action == "update-asset":
        updated = update_asset(storyboard, str(asset_id),
                               description=description if isinstance(description, str) else None)
        return {"kind": "mutate", "storyboard": updated,
                "output_message": f"Asset description saved: {asset_id}"}
    if action == "delete-asset":
        asset_id = validate_id(asset_id)
        users = bound_shots(storyboard, asset_id)
        if not get_asset(storyboard, asset_id):
            raise AssetLibraryError(f"unknown asset: {asset_id}")
        note = f" Bound by shots: {', '.join(users)}." if users else ""
        updated = delete_asset(storyboard, asset_id)
        return {"kind": "mutate", "storyboard": updated,
                "output_message": f"Asset removed: {asset_id}.{note}"}
    if action == "attach-image":
        updated = attach_image(storyboard, str(asset_id), str(file))
        return {"kind": "mutate", "storyboard": updated,
                "output_message": f"Image attached to {asset_id}: {file}"}
    if action == "detach-image":
        updated = detach_image(storyboard, str(asset_id), str(file))
        return {"kind": "mutate", "storyboard": updated,
                "output_message": f"Image detached from {asset_id}: {file}"}
    if action == "generate-asset-image":
        return _validate_generate_asset_image(
            server, storyboard, project_dir, asset_id=str(asset_id),
            image_prompt=image_prompt, aspect_ratio=aspect_ratio,
            model=model, caption=caption)
    if action == "upload-asset-image":
        return _validate_upload_asset_image(
            server, storyboard, project_dir, asset_id=str(asset_id),
            image_id=image_id if isinstance(image_id, str) else None,
            caption=caption, aspect_ratio=aspect_ratio,
            image_data=image_data)
    if action == "bind-voice":
        return _validate_bind_voice(server, storyboard, project_dir,
                                    asset_id=str(asset_id),
                                    voice_audio_data=voice_audio_data)
    if action == "unbind-voice":
        updated = unbind_voice(storyboard, str(asset_id))
        return {"kind": "mutate", "storyboard": updated,
                "output_message": f"Voice unbound from {asset_id}"}
    if action == "test-voice":
        return _validate_test_voice(server, storyboard,
                                    asset_id=str(asset_id),
                                    voice_text=voice_text)
    raise AssetLibraryError(f"unknown asset action: {action}")



def _validate_generate_asset_image(server, storyboard: dict,
                                   project_dir: Path, *, asset_id: str,
                                   image_prompt, aspect_ratio, model,
                                   caption) -> dict:
    from image_library import (
        default_images_root, generation_allowlist, slugify, unique_id,
    )
    if not server.api_key:
        raise AssetLibraryError(
            "image generation requires an OpenRouter API key")
    if get_asset(storyboard, asset_id) is None:
        raise AssetLibraryError(f"unknown asset: {asset_id}")
    if not isinstance(image_prompt, str) or not image_prompt.strip() \
            or len(image_prompt) > 20_000:
        raise AssetLibraryError(
            "image_prompt must contain 1 to 20000 characters")
    if aspect_ratio is not None and aspect_ratio not in (
            "16:9", "3:4", "4:3", "1:1", "9:16"):
        raise AssetLibraryError("aspect_ratio is not supported")
    identity_files, _missing = resolve_refs(storyboard, [f"@{asset_id}"])
    allowlist = generation_allowlist(storyboard, server.base, project_dir)
    references: list[Path] = []
    for file_value in identity_files:
        path = allowlist.get(file_value)
        if path is not None and path not in references:
            references.append(path)
    base_id = unique_id(storyboard, slugify(
        f"{asset_id}-{image_prompt.strip()[:40]}"))
    output = default_images_root(
        storyboard, server.base, project_dir) / f"{base_id}.png"
    selected_model = model if isinstance(model, str) and model else \
        (storyboard.get("project", {}).get("models", {}) or {}).get(
            "image", "openai/gpt-image-2")
    command = [sys.executable,
               str(Path(__file__).resolve().parents[1] / "generate_image.py")]
    for image_input in references:
        command += ["-i", str(image_input)]
    command += ["-p", image_prompt.strip(), "-o", str(output),
                "-m", selected_model,
                "--aspect-ratio", aspect_ratio or "16:9"]
    return {
        "kind": "subprocess", "command": command, "output": output,
        "image_id": base_id,
        "caption": image_prompt.strip().splitlines()[0][:200],
        "aspect_ratio": aspect_ratio or "16:9",
        "attach_to_asset": asset_id,
    }


def _validate_upload_asset_image(server, storyboard: dict,
                                 project_dir: Path, *, asset_id: str,
                                 image_id, caption, aspect_ratio,
                                 image_data) -> dict:
    from image_library import decode_image_data, default_images_root, unique_id
    if get_asset(storyboard, asset_id) is None:
        raise AssetLibraryError(f"unknown asset: {asset_id}")
    image_bytes, suffix = decode_image_data(image_data)
    if not isinstance(caption, str) or not caption.strip():
        raise AssetLibraryError("caption is required for uploads")
    final_id = unique_id(storyboard, image_id or f"{asset_id}-image")
    output = default_images_root(
        storyboard, server.base, project_dir) / f"{final_id}{suffix}"
    if output.exists():
        raise AssetLibraryError(f"image file already exists: {output}")
    return {
        "kind": "write", "image_bytes": image_bytes, "output": output,
        "image_id": final_id, "caption": caption.strip()[:200],
        "aspect_ratio": aspect_ratio or "16:9",
        "attach_to_asset": asset_id,
    }




def _validate_bind_voice(server, storyboard: dict, project_dir: Path, *,
                         asset_id: str, voice_audio_data) -> dict:
    asset = get_asset(storyboard, asset_id)
    if asset is None:
        raise AssetLibraryError(f"unknown asset: {asset_id}")
    if asset.get("kind") != "character":
        raise AssetLibraryError("only characters can carry a voice")
    audio_bytes, suffix = _decode_voice(voice_audio_data)
    voices_root = project_dir / "voices"
    voices_root.mkdir(parents=True, exist_ok=True)
    audio_path = voices_root / f"{asset_id}{suffix}"
    if audio_path.exists():
        audio_path = voices_root / \
            f"{asset_id}-{len(list(voices_root.glob(asset_id + '-*')))}{suffix}"
    return {
        "kind": "voice", "audio_bytes": audio_bytes, "audio_path": audio_path,
        "asset_id": asset_id,
    }


def _decode_voice(value):
    import base64
    import binascii
    import re
    if not isinstance(value, str):
        raise AssetLibraryError("voice audio must be a string")
    match = re.fullmatch(r"data:([^;,]+);base64,([A-Za-z0-9+/=]+)", value)
    if match is None or match.group(1) not in AUDIO_DATA_TYPES:
        raise AssetLibraryError("voice reference must be WAV or MP3 audio")
    try:
        audio_bytes = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AssetLibraryError("voice audio data is invalid") from exc
    if not audio_bytes or len(audio_bytes) > 32 * 1024 * 1024:
        raise AssetLibraryError("voice reference must be between 1 byte and 32 MB")
    suffix, signature_matches = AUDIO_DATA_TYPES[match.group(1)]
    if not signature_matches(audio_bytes):
        raise AssetLibraryError("voice audio data does not match its media type")
    return audio_bytes, suffix


def _validate_test_voice(server, storyboard: dict, *, asset_id: str,
                         voice_text) -> dict:
    asset = get_asset(storyboard, asset_id)
    if asset is None:
        raise AssetLibraryError(f"unknown asset: {asset_id}")
    voice = asset.get("voice", {}) if isinstance(asset.get("voice"), dict) else {}
    reference_audio = voice.get("reference_audio", "")
    if not reference_audio:
        raise AssetLibraryError(
            f"{asset_id} has no voice bound; upload a reference audio first")
    if not isinstance(voice_text, str) or not voice_text.strip():
        raise AssetLibraryError("voice_text must contain the line to synthesize")
    source = (server.base / reference_audio).resolve()
    if not source.is_file():
        raise AssetLibraryError("voice reference audio is missing from disk")
    output = server.storyboard_path.parent / "voices" / f"test-{asset_id}.wav"
    command = [sys.executable,
               str(Path(__file__).resolve().parents[1] / "generate_voice.py"),
               "--voice", str(source), "--text", voice_text.strip(),
               "--output", str(output)]
    return {"kind": "subprocess", "command": command, "output": output,
            "test_audio": output}


def execute_asset_action(server, job_id: str, action: str, plan: dict) -> tuple[str, str]:
    """Run the validated plan; attaches generated images to the asset."""
    import os
    from image_library import add_entry
    from studio.shared import atomic_write_bytes, atomic_write_storyboard

    kind = plan["kind"]
    if kind == "mutate":
        atomic_write_storyboard(server.storyboard_path, plan["storyboard"])
        return "succeeded", plan["output_message"]
    if kind == "subprocess":
        environment = dict(os.environ)
        if server.api_key:
            environment["OPENROUTER_API_KEY"] = server.api_key
        returncode, output = server.run_action_command(
            job_id, action, plan["command"], environment)
        if returncode != 0:
            return "failed", output
        output = f"Saved: {plan['output']}\n{output}"
    elif kind == "write":
        atomic_write_bytes(plan["output"], plan["image_bytes"])
        output = f"Image added: {plan['output']}"
    elif kind == "voice":
        atomic_write_bytes(plan["audio_path"], plan["audio_bytes"])
        reference_audio = plan["audio_path"].resolve().relative_to(
            server.base.resolve()).as_posix()
        storyboard = _load(server)
        storyboard = bind_voice(
            storyboard, plan["asset_id"], provider="pocket_tts_raven",
            reference_audio=reference_audio)
        atomic_write_storyboard(server.storyboard_path, storyboard)
        return "succeeded", f"Voice bound to {plan['asset_id']}: {reference_audio}"
    else:
        return "failed", f"unknown plan kind: {kind}"

    storyboard = _load(server)
    attaches_image = action in {"generate-asset-image", "upload-asset-image"}
    if attaches_image:
        file_value = Path(plan["output"]).resolve().relative_to(
            server.base.resolve()).as_posix()
        storyboard = attach_image(storyboard, plan["attach_to_asset"], file_value)
        storyboard = add_entry(
            storyboard, image_id=plan["image_id"], file=file_value,
            aspect_ratio=plan.get("aspect_ratio", "16:9"),
            caption=plan.get("caption"))
        output = f"Image saved and attached to {plan['attach_to_asset']}: " \
                 f"{plan['output']}\n{output}"
    atomic_write_storyboard(server.storyboard_path, storyboard)
    return "succeeded", output
