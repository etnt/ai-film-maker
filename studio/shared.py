"""Shared Studio helpers and constants."""

import html
import sys
import json
import os
import re
import shlex
import urllib.parse
from pathlib import Path

from reference_library import REFERENCE_ASPECT_RATIOS, reference_usages
from reference_motion import list_motion_candidates, list_reference_versions
from storyboard_audio import speech_delivery, speech_speaker



QUIET = False

def die(message: str, code: int = 1) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(code)

def log(message: str) -> None:
    if not QUIET:
        print(message, flush=True)

def deck_asset_url(path: Path, deck_dir: Path) -> str:
    return urllib.parse.quote(
        os.path.relpath(path.resolve(), deck_dir.resolve()).replace(os.sep, "/"),
        safe="/",
    )

def _studio_navigation(active: str) -> str:
    def link(label: str, href: str, name: str) -> str:
        current = ' aria-current="page"' if active == name else ""
        return f'<a href="{href}"{current}>{label}</a>'

    return (
        '<nav class="studio-nav" aria-label="Studio navigation">'
        '<div class="studio-nav-inner"><a class="studio-home" href="index.html">Studio</a>'
        '<div class="studio-nav-links">'
        f'{link("Production Path", "index.html", "production")}'
        f'{link("Shot Floor", "shots.html", "shots")}'
        f'{link("Images", "images.html", "images")}'
        f'{link("Assets", "assets.html", "assets")}'
        f'{link("Reference Library", "references.html", "references")}'
        f'{link("BOM", "bom.html", "bom")}'
        f'{link("Settings", "settings.html", "settings")}'
        '</div></div></nav>'
    )


def atomic_write_storyboard(path: Path, storyboard) -> None:
    temporary = path.with_name(path.name + ".part")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(storyboard, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def atomic_write_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".part")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def atomic_write_bytes(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".part")
    try:
        with temporary.open("wb") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise

REFERENCE_MOTION_PRESETS = (
    ("dolly-right", "Dolly right", """Five-second, 2K, 16:9 image-to-video.
The physical camera trucks substantially farther to the right across the scene over the full five seconds while smoothly yawing left to keep the main subject composed. Decisive continuous movement with strong natural 3D parallax between foreground, middle-ground, and background. Constant camera height and focal length. No orbit, zoom, people, object motion, or furniture redesign. Exact preservation of room layout, lighting, furniture count, and materials. Settle gently into a stable final view."""),
    ("dolly-left", "Dolly left", """Five-second, 2K, 16:9 image-to-video.
The physical camera trucks substantially farther to the left across the scene over the full five seconds while smoothly yawing right to keep the main subject composed. Decisive continuous movement with strong natural 3D parallax between foreground, middle-ground, and background. Constant camera height and focal length. No orbit, zoom, people, object motion, or furniture redesign. Exact preservation of room layout, lighting, furniture count, and materials. Settle gently into a stable final view."""),
    ("orbit-right", "Orbit right", """Five-second, 2K, 16:9 image-to-video.
The physical camera makes a substantial, decisive orbit to the right around the centered subject over the full five seconds, revealing a clearly different viewpoint with strong coherent parallax. Smooth continuous movement at constant camera height, distance, and focal length, settling gently into a stable final view. The subject remains completely motionless. No zoom, pose change, expression change, anatomy change, clothing change, or background redesign. Exact preservation of identity, proportions, materials, lighting, and all visible details."""),
    ("orbit-left", "Orbit left", """Five-second, 2K, 16:9 image-to-video.
The physical camera makes a substantial, decisive orbit to the left around the centered subject over the full five seconds, revealing a clearly different viewpoint with strong coherent parallax. Smooth continuous movement at constant camera height, distance, and focal length, settling gently into a stable final view. The subject remains completely motionless. No zoom, pose change, expression change, anatomy change, clothing change, or background redesign. Exact preservation of identity, proportions, materials, lighting, and all visible details."""),
    ("zoom-in", "Zoom in", """Five-second, 2K, 16:9 image-to-video.
The camera zooms in substantially on the centered subject over the full five seconds, magnifying the framing into a clearly tighter, closer view that reveals finer visible detail. Smooth continuous zoom at constant camera height and position with no parallax between foreground, middle-ground, and background, settling gently into a stable final view. The subject remains completely motionless. No orbit, dolly trucking, pan, pose change, expression change, anatomy change, clothing change, or background redesign. Exact preservation of identity, proportions, materials, lighting, and all visible details."""),
    ("zoom-out", "Zoom out", """Five-second, 2K, 16:9 image-to-video.
The camera zooms out substantially from the centered subject over the full five seconds, widening the framing to a clearly broader view that reveals more of the surrounding scene. Any newly revealed surroundings must remain coherent and consistent with the original scene's style, layout, lighting, and materials. Smooth continuous zoom at constant camera height and position with no parallax between foreground, middle-ground, and background, settling gently into a stable final view. The subject remains completely motionless. No orbit, dolly trucking, pan, people, object motion, pose change, or furniture redesign. Exact preservation of identity, proportions, materials, lighting, and all visible details."""),
)

REFERENCE_MOTION_CLIENT_SCRIPT = """<script>
document.querySelectorAll('.reference-motion-source').forEach((select) => {
    select.addEventListener('change', () => {
        const row = select.closest('.reference-row');
        const option = select.selectedOptions[0];
        const preview = row.querySelector('.reference-source-preview');
        const label = row.querySelector('.reference-preview-label');
        preview.src = option.dataset.previewUrl;
        preview.alt = `Selected reference source ${option.dataset.sourceLabel}`;
        label.textContent = `Viewing ${option.dataset.sourceLabel} / ${label.dataset.aspectRatio}`;
    });
});
document.querySelectorAll('.reference-motion-preset').forEach((select) => {
    select.addEventListener('change', () => {
        select.closest('.reference-motion-manager').querySelector('.reference-motion-prompt').value =
            select.selectedOptions[0].dataset.prompt;
    });
});
document.querySelectorAll('.reference-motion-clip').forEach((clip) => {
    const video = clip.querySelector('video');
    const slider = clip.querySelector('input[type="range"]');
    const output = clip.querySelector('output');
    const showTime = () => { output.value = `${Number(slider.value).toFixed(3)} s`; };
    video.addEventListener('loadedmetadata', () => {
        const finalVisibleFrame = Math.max(0, video.duration - (1 / 24));
        slider.max = finalVisibleFrame.toFixed(6);
        slider.value = finalVisibleFrame.toFixed(6);
        video.currentTime = finalVisibleFrame;
        showTime();
    });
    slider.addEventListener('input', () => {
        video.pause();
        video.currentTime = Number(slider.value);
        showTime();
    });
});
</script>"""

DEFAULT_IMAGE_MODEL = "openai/gpt-image-2"

DEFAULT_IMAGE_QUALITY = "medium"

ASSET_TYPES = {
    "character", "character_prop", "wardrobe", "location", "vehicle", "object",
}

ASSET_VISIBILITIES = {"featured", "visible", "partial", "occluded"}

ASSET_FIELDS = {
    "type", "name", "description", "owner", "attachment", "references",
    "constraints", "motion_constraints",
}

BINDING_FIELDS = {"asset", "visibility", "shot_notes"}

class VisualAssetError(ValueError):
    pass

def _asset_path(value: object, base: Path, context: str) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    path = (base / value).resolve()
    try:
        path.relative_to(base.resolve())
    except ValueError:
        raise VisualAssetError(f"{context}: path is outside storyboard base: {value}")
    return path

def read_prompt_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        die(f"cannot read prompt file {path}: {exc}")

def _deck_file_ready(base: Path, value: object) -> bool:
    return isinstance(value, str) and bool(value) and (base / value).is_file()

def _studio_shot_state(shot: dict, base: Path) -> dict[str, object]:
    dialogue = shot.get("dialogue", [])
    audio = shot.get("audio", {})
    dialogue_ready = sum(
        _deck_file_ready(base, line.get("output_file"))
        and (base / line["output_file"]).with_suffix(".json").is_file()
        for line in dialogue
    )
    layers = []
    if audio.get("ambience_file"):
        layers.append(audio["ambience_file"])
    layers.extend(
        entry.get("file") for entry in audio.get("sfx", []) if entry.get("file")
    )
    return {
        "image": _deck_file_ready(base, shot.get("start_image", {}).get("output_file")),
        "dialogue_ready": dialogue_ready,
        "dialogue_total": len(dialogue),
        "clip": _deck_file_ready(base, shot.get("video", {}).get("output_file")),
        "layers_ready": sum(_deck_file_ready(base, value) for value in layers),
        "layers_total": len(layers),
        "mix": _deck_file_ready(base, audio.get("mix_file")),
        "final": _deck_file_ready(base, audio.get("output_file")),
    }
