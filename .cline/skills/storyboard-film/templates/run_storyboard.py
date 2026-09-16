#!/usr/bin/env python3
"""
run_storyboard.py — Automate a film storyboard defined in storyboard.json.

For every shot it:
  1. Ensures the reference anchor images exist (character/set sheets); if
     missing, generates them via the OpenRouter Image API from their prompts.
  2. Ensures the shot's start image exists; if missing, generates it with the
     shot's image prompt plus any configured reference images (identity
     locking) passed as input_references.
  3. Invokes generate_video.py (image-to-video) with the shot's video prompt
     and parameters, producing the shot's clip.

Authentication:
  Set the OPENROUTER_API_KEY environment variable, or pass --api-key.

Examples:
  python3 run_storyboard.py --dry-run            # preview, zero cost
  python3 run_storyboard.py --play               # table read-through: print
                                                 #   the storyboard shot by shot
    python3 run_storyboard.py --create-deck        # browsable HTML shot deck
    python3 run_storyboard.py --validate-audio     # offline audio/schema checks
  python3 run_storyboard.py --refs-only          # only reference anchors
  python3 run_storyboard.py --images-only        # anchors + shot stills
  python3 run_storyboard.py                      # anchors + stills + clips
  python3 run_storyboard.py --shots shot-04,shot-05
  python3 run_storyboard.py --force-images
  python3 run_storyboard.py --video-model minimax/hailuo-3 --video-resolution 2K
    python3 run_storyboard.py --image-model openai/gpt-image-2

Requires only the Python standard library (no external packages).
Paths in storyboard.json are relative to the base directory, which defaults
to the parent of the storyboard's project directory (i.e. the grandparent of
storyboard.json — the repository root in the standard layout). Override with
--base-dir. The script itself can live anywhere.
"""

import argparse
import base64
import html
import json
import mimetypes
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from reference_library import REFERENCE_ASPECT_RATIOS, reference_usages
from reference_motion import list_motion_candidates, list_reference_versions
from storyboard_audio import (
    StoryboardAudioError,
    generate_dialogue_audio,
    raven_profile_for_storyboard,
    speech_delivery,
    speech_speaker,
    validate_storyboard_audio,
)
from storyboard_media import build_shot_mix, mux_shot_video
from storyboard_review import serve_review_deck
from storyboard_sound import (
    SoundRequestError,
    generate_sound_request,
    validate_sound_requests,
)
from voice_providers.pocket_tts_raven import (
    PocketTtsRavenProvider,
    load_raven_installation,
)
from visual_asset_manager import (
    CANDIDATE_REPORT_SCHEMA_VERSION,
    list_visual_asset_candidates,
    sha256_file,
)

IMAGES_API_URL = "https://openrouter.ai/api/v1/images"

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
DEFAULT_IMAGE_MODEL = "openai/gpt-image-2"
DEFAULT_IMAGE_QUALITY = "medium"
DEFAULT_VIDEO_MODEL = "minimax/hailuo-3"
VIDEO_INPUT_REFERENCE_MODELS = frozenset({"minimax/hailuo-3"})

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


@dataclass(frozen=True)
class ResolvedAssetBindings:
    references: list[dict]
    still_block: str
    motion_block: str


QUIET = False


def die(message: str, code: int = 1) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(code)


def log(message: str) -> None:
    if not QUIET:
        print(message, flush=True)


def load_storyboard(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        die(f"cannot read storyboard {path}: {exc}")


def read_prompt_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        die(f"cannot read prompt file {path}: {exc}")


def deck_asset_url(path: Path, deck_dir: Path) -> str:
    return urllib.parse.quote(
        os.path.relpath(path.resolve(), deck_dir.resolve()).replace(os.sep, "/"),
        safe="/",
    )


def deck_timing_controls(kind: str, layer_id: str, start: object, end: object,
                         gain: object, duration: float, source: dict,
                         *, prefix: str = "") -> str:
    escaped_kind = html.escape(kind, quote=True)
    escaped_id = html.escape(layer_id, quote=True)
    end_value = "" if end is None else f"{float(end):g}"
    acoustic_controls = []
    for field, label, minimum, maximum, low, high, description in (
        ("room_size", "Room size", 0, 100, "Dry", "Large hall", "Reflection timing and tail"),
        ("reverb_amount", "Reverb amount", 0, 100, "Dry", "Full wet", "Audible balance of direct sound and reflections"),
        ("distance", "Distance", 0, 100, "Close", "Far", "Air absorption and proximity"),
        ("position", "Position", -100, 100, "Left", "Right", "Stereo placement"),
        ("wall_material", "Wall material", 0, 100, "Soft", "Hard", "Reflected high-frequency damping"),
    ):
        default = 50 if field == "reverb_amount" \
            and float(source.get(f"{prefix}room_size", 0)) > 0 else 0
        value = float(source.get(f"{prefix}{field}", default))
        acoustic_controls.append(
            f'<label title="{description}">{label}'
            f'<div class="acoustic-control"><span>{low}</span>'
            f'<input class="acoustic-slider" data-field="{field}" type="range" '
            f'min="{minimum}" max="{maximum}" step="1" value="{value:g}">'
            f'<span>{high}</span><output>{value:g}</output></div></label>'
        )
    return (
        f'<div class="layer-controls" data-layer-kind="{escaped_kind}" '
        f'data-layer-id="{escaped_id}">'
        '<label>Gain <span class="unit">dB</span>'
        '<div class="gain-control">'
        f'<input class="gain-slider" type="range" min="-60" max="12" step="0.5" value="{float(gain):g}">'
        f'<input class="gain-number" data-field="gain_db" type="number" min="-60" max="12" step="0.5" value="{float(gain):g}">'
        '</div></label>'
        f'<label>Start <span class="unit">seconds</span><input data-field="start_seconds" '
        f'type="number" min="0" max="{duration:g}" step="0.05" value="{float(start):g}"></label>'
        f'<label>End <span class="unit">seconds</span><input data-field="end_seconds" '
        f'type="number" min="0" max="{duration:g}" step="0.05" value="{end_value}" '
        'placeholder="natural"></label>'
        f'<div class="acoustic-controls">{"".join(acoustic_controls)}</div></div>'
    )


def deck_review_script(shot_id: str, review_token: str | None) -> str:
    if review_token is None:
        return ""
    shot_json = json.dumps(shot_id)
    token_json = json.dumps(review_token)
    return f"""<script>
const shotId = {shot_json};
const reviewToken = {token_json};
const shotActionButtons = [...document.querySelectorAll('.shot-action-button')];
const shotActionStatus = document.querySelector('#shot-action-status');
const shotActionOutput = document.querySelector('#shot-action-output');
const shotActionRefresh = document.querySelector('#shot-action-refresh');
const videoDescriptionForm = document.querySelector('#video-description-form');
const videoDescriptionStatus = document.querySelector('#video-description-status');
const saveVideoDescription = document.querySelector('#save-video-description');
let shotActionPollTimer;

async function readReviewJson(response) {{
    const body = await response.text();
    try {{
        return JSON.parse(body);
    }} catch (error) {{
        const kind = body.trimStart().startsWith('<') ? 'HTML' : 'non-JSON data';
        throw new Error(
            `Review server returned ${{kind}} (HTTP ${{response.status}}). ` +
            'Reload this page from the active review-server URL.'
        );
    }}
}}

function presentShotJob(job) {{
    const running = job.status === 'running';
    shotActionButtons.forEach((button) => {{
        button.disabled = running || button.dataset.blocked === 'true';
    }});
    if (saveVideoDescription) saveVideoDescription.disabled = running;
    if (videoDescriptionStatus && job.action === 'update-video-prompt') {{
        videoDescriptionStatus.textContent = running ? 'Saving...' :
            job.status === 'succeeded' ? 'Saved.' : job.output || 'Save failed.';
    }}
    if (!shotActionStatus) return;
    if (job.status === 'idle') {{
        shotActionStatus.textContent = 'Ready.';
        shotActionStatus.className = 'shot-action-status';
        return;
    }}
    const sound = job.sound_id ? ` / ${{job.sound_id}}` : '';
    const label = job.shot_id ? `${{job.action.replaceAll('-', ' ')}} / ${{job.shot_id}}${{sound}}` :
        job.action.replaceAll('-', ' ');
    shotActionStatus.textContent = running ? `${{label}} is running...` :
        job.status === 'succeeded' ? `${{label}} completed.` : `${{label}} failed.`;
    shotActionStatus.className = `shot-action-status ${{job.status}}`;
    if (shotActionOutput && job.output) {{
        shotActionOutput.hidden = false;
        shotActionOutput.textContent = job.output;
    }}
    if (shotActionRefresh) shotActionRefresh.hidden = job.status !== 'succeeded';
}}

function presentReviewServerError(error) {{
    shotActionButtons.forEach((button) => {{ button.disabled = true; }});
    if (saveVideoDescription) saveVideoDescription.disabled = true;
    if (!shotActionStatus) return;
    shotActionStatus.textContent =
        `Review server unavailable. Reopen this page from the active review-server URL. (${{error.message}})`;
    shotActionStatus.className = 'shot-action-status failed';
}}

async function fetchShotActionStatus(refreshOnSuccess = false) {{
    const response = await fetch('/api/actions/current', {{
        headers: {{'X-Review-Token': reviewToken}},
    }});
    const job = await readReviewJson(response);
    if (!response.ok) throw new Error(job.error || `HTTP ${{response.status}}`);
    presentShotJob(job);
    if (job.status === 'running') {{
        shotActionPollTimer = setTimeout(
            () => fetchShotActionStatus(refreshOnSuccess), 1000
        );
    }} else if (refreshOnSuccess && job.status === 'succeeded') {{
        location.reload();
    }}
}}

shotActionButtons.forEach((button) => button.addEventListener('click', async () => {{
    const payload = {{
        action: button.dataset.action,
        shot_id: shotId,
        ...(button.dataset.soundId ? {{sound_id: button.dataset.soundId}} : {{}}),
    }};
    if (['render-clips', 'dry-run-clips'].includes(button.dataset.action)) {{
        const controls = button.closest('.video-render-control');
        payload.video_model = controls.querySelector('.video-model-select').value;
        payload.video_input_mode = controls.querySelector('.video-input-mode-select').value;
    }}
    if (button.dataset.action === 'update-video-end-image') {{
        const controls = button.closest('.video-render-control');
        payload.end_image = controls.querySelector('.video-end-image-select').value;
    }}
    if (button.dataset.action === 'update-video-start-image') {{
        const controls = button.closest('.video-render-control');
        payload.start_image = controls.querySelector('.video-start-image-select').value;
    }}
    if (button.dataset.action === 'approve-sound-candidate') {{
        const candidate = button.closest('.sound-candidate');
        const request = button.closest('.sound-request');
        const reviewer = request.querySelector('.sound-reviewer').value.trim();
        if (!reviewer) {{
            shotActionStatus.textContent = 'Enter the reviewer name before approval.';
            shotActionStatus.className = 'shot-action-status failed';
            return;
        }}
        payload.candidate_file = button.dataset.candidateFile;
        payload.trim_start = Number(candidate.querySelector('.candidate-trim-start').value);
        payload.trim_end = Number(candidate.querySelector('.candidate-trim-end').value);
        payload.reviewer = reviewer;
    }}
    const confirmation = button.dataset.confirmMessage ||
        `${{button.textContent}} may use paid generation APIs. Continue?`;
    if (button.dataset.confirm === 'true' && !confirm(confirmation)) return;
    clearTimeout(shotActionPollTimer);
    shotActionButtons.forEach((item) => {{ item.disabled = true; }});
    shotActionStatus.textContent = `Starting ${{button.textContent.toLowerCase()}}...`;
    shotActionStatus.className = 'shot-action-status running';
    shotActionOutput.hidden = true;
    try {{
        const response = await fetch('/api/actions', {{
            method: 'POST',
            headers: {{'Content-Type': 'application/json', 'X-Review-Token': reviewToken}},
            body: JSON.stringify(payload),
        }});
        const job = await readReviewJson(response);
        if (!response.ok) throw new Error(job.error || `HTTP ${{response.status}}`);
        presentShotJob(job);
        const refreshOnSuccess = button.dataset.action !== 'dry-run-clips';
        shotActionPollTimer = setTimeout(
            () => fetchShotActionStatus(refreshOnSuccess), 500
        );
    }} catch (error) {{
        if (error instanceof TypeError) {{
            presentReviewServerError(error);
            return;
        }}
        shotActionStatus.textContent = error.message;
        shotActionStatus.className = 'shot-action-status failed';
        shotActionButtons.forEach((item) => {{
            item.disabled = item.dataset.blocked === 'true';
        }});
    }}
}}));
if (shotActionRefresh) shotActionRefresh.addEventListener('click', () => location.reload());
if (videoDescriptionForm) {{
    videoDescriptionForm.addEventListener('submit', async (event) => {{
        event.preventDefault();
        clearTimeout(shotActionPollTimer);
        saveVideoDescription.disabled = true;
        videoDescriptionStatus.textContent = 'Saving...';
        try {{
            const response = await fetch('/api/actions', {{
                method: 'POST',
                headers: {{'Content-Type': 'application/json', 'X-Review-Token': reviewToken}},
                body: JSON.stringify({{
                    action: 'update-video-prompt',
                    shot_id: shotId,
                    video_prompt: videoDescriptionForm.elements.video_prompt.value,
                }}),
            }});
            const job = await readReviewJson(response);
            if (!response.ok) throw new Error(job.error || `HTTP ${{response.status}}`);
            videoDescriptionStatus.textContent = 'Saving video description...';
            shotActionPollTimer = setTimeout(() => fetchShotActionStatus(true), 250);
        }} catch (error) {{
            videoDescriptionStatus.textContent = error.message;
            saveVideoDescription.disabled = false;
        }}
    }});
}}
if (shotActionButtons.length || videoDescriptionForm) {{
    fetchShotActionStatus().catch(presentReviewServerError);
}}
document.querySelectorAll('.gain-control').forEach((control) => {{
    const slider = control.querySelector('.gain-slider');
    const number = control.querySelector('.gain-number');
    slider.addEventListener('input', () => {{ number.value = slider.value; }});
    number.addEventListener('input', () => {{ slider.value = number.value; }});
}});
document.querySelectorAll('.acoustic-control').forEach((control) => {{
    const slider = control.querySelector('.acoustic-slider');
    const output = control.querySelector('output');
    slider.addEventListener('input', () => {{ output.value = slider.value; }});
}});
const renderMixButton = document.querySelector('#render-mix');
const rawVideoMute = document.querySelector('#raw-video-muted');
const rawVideo = document.querySelector('#raw-video');
if (rawVideoMute && rawVideo) {{
    rawVideo.muted = rawVideoMute.checked;
    rawVideoMute.addEventListener('change', () => {{
        rawVideo.muted = rawVideoMute.checked;
    }});
}}
if (renderMixButton) renderMixButton.addEventListener('click', async () => {{
    const button = renderMixButton;
    const status = document.querySelector('#render-status');
    const payload = {{dialogue: [], sfx: []}};
    document.querySelectorAll('[data-layer-kind]').forEach((layer) => {{
        const values = {{}};
        layer.querySelectorAll('[data-field]').forEach((input) => {{
            values[input.dataset.field] = input.value === '' ? null : Number(input.value);
        }});
        const kind = layer.dataset.layerKind;
        if (kind === 'ambience') {{
            payload.ambience = values;
        }} else {{
            payload[kind].push({{id: layer.dataset.layerId, ...values}});
        }}
    }});
    button.disabled = true;
    status.textContent = 'Rendering mix and final video...';
    status.className = 'render-status working';
    try {{
        const response = await fetch(`/api/shots/${{encodeURIComponent(shotId)}}/remix`, {{
            method: 'POST',
            headers: {{'Content-Type': 'application/json', 'X-Review-Token': reviewToken}},
            body: JSON.stringify(payload),
        }});
        const result = await readReviewJson(response);
        if (!response.ok) throw new Error(result.error || `HTTP ${{response.status}}`);
        const video = document.querySelector('#final-video');
        if (video && result.final_url) {{
            video.src = `${{result.final_url}}?review=${{Date.now()}}`;
            video.load();
        }} else if (result.final_url) {{
            location.reload();
        }}
        status.textContent = 'Rendered and saved.';
        status.className = 'render-status success';
    }} catch (error) {{
        status.textContent = error.message;
        status.className = 'render-status error';
    }} finally {{
        button.disabled = false;
    }}
}});
</script>"""


def deck_audio_section(storyboard: dict, shot: dict, base: Path,
                       deck_dir: Path, review_token: str | None = None) -> str:
    dialogue = shot.get("dialogue", [])
    voices = storyboard.get("project", {}).get("voices", {})
    lines = []
    audio_inputs_ready = True
    duration = float(shot.get("video", {}).get("duration", 0))
    for line in dialogue:
        output = (base / line["output_file"]).resolve()
        cached = output.is_file() and output.with_suffix(".json").is_file()
        audio_inputs_ready = audio_inputs_ready and cached
        speaker = speech_speaker(line) or "Unknown"
        delivery = speech_delivery(line)
        voice_id = voices.get(speaker, {}).get("voice_id", "unassigned")
        player = (f'<audio controls preload="metadata" '
                  f'src="{deck_asset_url(output, deck_dir)}"></audio>'
                  if output.is_file() else "")
        lines.append(
            '<li class="dialogue-line">'
            f'<div class="line-meta"><strong>{html.escape(speaker)}</strong>'
            f'<span>{html.escape(delivery.replace("_", " "))}</span>'
            f'<span>{html.escape(str(voice_id))}</span>'
            f'<span>{float(line.get("start_seconds", 0)):g} s</span></div>'
            f'<p>{html.escape(str(line.get("text", "")))}</p>'
            f'<div class="asset-status">Dialogue {"cached" if cached else "missing"}</div>'
            f'{player}'
            f'{deck_timing_controls("dialogue", str(line.get("id", "")), line.get("start_seconds", 0), line.get("end_seconds"), line.get("gain_db", 0), duration, line)}'
            '</li>'
        )

    audio = shot.get("audio", {})
    ambience_value = audio.get("ambience_file")
    if isinstance(ambience_value, str):
        ambience = (base / ambience_value).resolve()
        audio_inputs_ready = audio_inputs_ready and ambience.is_file()
        player = (f'<audio controls preload="metadata" '
                  f'src="{deck_asset_url(ambience, deck_dir)}"></audio>'
                  if ambience.is_file() else "")
        lines.append(
            '<li class="audio-layer"><div class="line-meta"><strong>Ambience</strong>'
            f'<span>{html.escape(Path(ambience_value).name)}</span></div>{player}'
            f'{deck_timing_controls("ambience", "ambience", audio.get("ambience_start_seconds", 0), audio.get("ambience_end_seconds", duration), audio.get("ambience_gain_db", 0), duration, audio, prefix="ambience_")}'
            '</li>'
        )
    for entry in audio.get("sfx", []):
        source = (base / entry["file"]).resolve()
        audio_inputs_ready = audio_inputs_ready and source.is_file()
        player = (f'<audio controls preload="metadata" '
                  f'src="{deck_asset_url(source, deck_dir)}"></audio>'
                  if source.is_file() else "")
        lines.append(
            '<li class="audio-layer"><div class="line-meta">'
            f'<strong>{html.escape(str(entry.get("id", "SFX")))}</strong>'
            f'<span>{html.escape(Path(entry["file"]).name)}</span></div>{player}'
            f'{deck_timing_controls("sfx", str(entry.get("id", "")), entry.get("start_seconds", 0), entry.get("end_seconds"), entry.get("gain_db", 0), duration, entry)}'
            '</li>'
        )
    mix_value = audio.get("mix_file")
    final_value = audio.get("output_file")
    mix = (base / mix_value).resolve() if isinstance(mix_value, str) else None
    final = (base / final_value).resolve() if isinstance(final_value, str) else None
    mix_ready = bool(mix and mix.is_file())
    final_ready = bool(final and final.is_file())
    raw_video_value = shot.get("video", {}).get("output_file")
    raw_video = (
        (base / raw_video_value).resolve()
        if isinstance(raw_video_value, str) else None
    )
    raw_video_ready = bool(raw_video and raw_video.is_file())
    mix_player = (f'<audio controls preload="metadata" '
                  f'src="{deck_asset_url(mix, deck_dir)}"></audio>'
                  if mix_ready and mix is not None else "")
    raw_video_player = (
        '<div class="clip-review"><h3>Raw clip</h3>'
        '<label class="raw-video-mute"><input id="raw-video-muted" '
        'type="checkbox" checked> Mute raw video</label>'
        f'<video id="raw-video" controls muted preload="metadata" '
        f'src="{deck_asset_url(raw_video, deck_dir)}"></video></div>'
        if raw_video_ready and raw_video is not None else ""
    )
    final_player = (
        '<div class="clip-review"><h3>Final clip</h3>'
        f'<video id="final-video" controls preload="metadata" '
        f'src="{deck_asset_url(final, deck_dir)}"></video></div>'
        if final_ready and final is not None else ""
    )
    render_blockers = []
    if not audio_inputs_ready:
        render_blockers.append("complete the audio sources")
    if not raw_video_ready:
        render_blockers.append("render the raw video")
    render_disabled = ""
    render_status = "Adjust layers, then render."
    if render_blockers:
        render_status = "First " + " and ".join(render_blockers) + "."
        render_disabled = (
            f' disabled title="{html.escape(render_status, quote=True)}"'
        )
    review_controls = (
        f'<div class="render-actions"><button id="render-mix" type="button"'
        f'{render_disabled}>Render mix</button>'
        f'<span id="render-status" class="render-status" aria-live="polite">'
        f'{html.escape(render_status)}</span></div>'
        if review_token is not None else ""
    )
    if not lines and not mix_ready and not final_ready and not raw_video_ready:
        return ""
    return (
        '<section class="audio-review"><h2>Dialogue &amp; audio</h2>'
        f'<ul>{"".join(lines)}</ul>'
        '<div class="media-status">'
        f'<span>Raw clip {"ready" if raw_video_ready else "missing"}</span>'
        f'<span>Mix {"ready" if mix_ready else "missing"}</span>'
        f'<span>Final clip {"ready" if final_ready else "missing"}</span>'
        f'</div>{mix_player}{review_controls}{raw_video_player}{final_player}</section>'
    )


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


def deck_help(topic: str, description: str,
              terms: tuple[tuple[str, str], ...] = ()) -> str:
    term_markup = "".join(
        f'<dt>{html.escape(term)}</dt><dd>{html.escape(explanation)}</dd>'
        for term, explanation in terms
    )
    details = f'<dl>{term_markup}</dl>' if term_markup else ""
    return (
        '<details class="help-popover">'
        f'<summary aria-label="About {html.escape(topic, quote=True)}" '
        f'title="About {html.escape(topic, quote=True)}">&#9432;</summary>'
        '<div class="help-popover-panel" role="note">'
        f'<strong>{html.escape(topic.title())}</strong>'
        f'<p>{html.escape(description)}</p>{details}</div></details>'
    )


def deck_shot_actions(shot: dict, state: dict[str, object],
                      previous_shot: dict | None,
                      review_token: str | None, base: Path,
                      deck_dir: Path) -> str:
    if review_token is None:
        return ""
    audio = shot.get("audio", {})
    actions = []

    def button_markup(action: str, label: str, confirm: bool = False,
                      blocked: str | None = None,
                      sound_id: str | None = None,
                      candidate_file: str | None = None,
                      confirm_message: str | None = None) -> str:
        blocked_attributes = (
            f' data-blocked="true" disabled title="{html.escape(blocked, quote=True)}"'
            if blocked else ' data-blocked="false" disabled'
        )
        sound_attribute = (
            f' data-sound-id="{html.escape(sound_id, quote=True)}"'
            if sound_id else ""
        )
        candidate_attribute = (
            f' data-candidate-file="{html.escape(candidate_file, quote=True)}"'
            if candidate_file else ""
        )
        confirm_attribute = (
            f' data-confirm-message="{html.escape(confirm_message, quote=True)}"'
            if confirm_message else ""
        )
        return (
            f'<button class="shot-action-button" type="button" '
            f'data-action="{action}" data-confirm="{str(confirm).lower()}"'
            f'{sound_attribute}{candidate_attribute}{confirm_attribute}'
            f'{blocked_attributes}>'
            f'{html.escape(label)}</button>'
        )

    def button(action: str, label: str, confirm: bool = False,
               blocked: str | None = None) -> None:
        actions.append(button_markup(action, label, confirm, blocked))

    sound_rows = []
    for request in shot.get("sound_requests", []):
        if not isinstance(request, dict):
            continue
        request_id = request.get("id")
        prompt = request.get("prompt")
        target_value = request.get("target_file")
        if not all(isinstance(value, str) and value for value in (
                request_id, prompt, target_value)):
            continue
        target = (base / target_value).resolve()
        target_ready = target.is_file() and target.with_suffix(".json").is_file()
        provider = request.get("provider")
        output_value = request.get("output_dir")
        output_dir = (
            (base / output_value).resolve()
            if isinstance(output_value, str) and output_value else None
        )
        report = output_dir / "report.json" if output_dir is not None else None
        candidate_ready = bool(report and report.is_file())
        links = []
        if candidate_ready and report is not None:
            links.append(
                f'<a href="{deck_asset_url(report, deck_dir)}">Candidate report</a>'
            )
        if target_ready:
            status = "Approved WAV ready; add it to the shot audio mix"
            control = ""
        elif candidate_ready:
            status = "Candidates ready for listening review and approval"
            duration_value = request.get("duration_seconds", 0)
            candidate_duration = float(duration_value) \
                if isinstance(duration_value, (int, float)) else 0.0
            candidates = []
            for candidate in sorted(output_dir.glob("candidate-*.wav")):
                candidate_name = candidate.name
                approve = button_markup(
                    "approve-sound-candidate", "Approve", confirm=True,
                    sound_id=request_id, candidate_file=candidate_name,
                    confirm_message=(
                        f"Publish {candidate_name} as the production WAV?"
                    ),
                )
                candidates.append(
                    '<div class="sound-candidate">'
                    f'<div><strong>{html.escape(candidate.stem)}</strong>'
                    f'<audio controls preload="metadata" '
                    f'src="{deck_asset_url(candidate, deck_dir)}"></audio></div>'
                    '<div class="candidate-controls">'
                    f'<label>Trim start <input class="candidate-trim-start" '
                    f'type="number" min="0" max="{candidate_duration:g}" '
                    f'step="0.05" value="0"></label>'
                    f'<label>Trim end <input class="candidate-trim-end" '
                    f'type="number" min="0" max="{candidate_duration:g}" '
                    f'step="0.05" value="{candidate_duration:g}"></label>'
                    f'{approve}</div></div>'
                )
            regenerate = button_markup(
                "generate-sound-candidates", "Generate new candidates", confirm=True,
                sound_id=request_id,
                confirm_message=(
                    "Replace this candidate set with newly seeded candidates? "
                    "The current set is retained if generation fails."
                ),
            )
            control = (
                '<div class="candidate-review">'
                '<label class="reviewer-field">Reviewer '
                '<input class="sound-reviewer" type="text" maxlength="100" '
                'autocomplete="name" placeholder="Your name"></label>'
                f'{"".join(candidates)}<div class="candidate-regenerate">'
                f'{regenerate}</div></div>'
            )
        elif provider == "stable_audio_3_mlx":
            status = "Candidate set missing"
            control = button_markup(
                "generate-sound-candidates",
                "Generate candidates",
                sound_id=request_id,
            )
        else:
            status = "No automatic candidate generator configured"
            control = button_markup(
                "generate-sound-candidates",
                "Provide reviewed WAV",
                blocked="Add a reviewed source at the request's target file",
                sound_id=request_id,
            )
        sound_rows.append(
            '<li class="sound-request">'
            f'<div><strong>{html.escape(request_id)}</strong>'
            f'<span>{html.escape(str(request.get("kind", "sound")))}</span></div>'
            f'<p>{html.escape(prompt)}</p>'
            f'<div class="sound-request-status">{html.escape(status)}</div>'
            f'<div class="sound-request-links">{" ".join(links)}</div>{control}</li>'
        )

    dialogue_ready = int(state["dialogue_ready"]) == int(state["dialogue_total"])
    layers_ready = int(state["layers_ready"]) == int(state["layers_total"])
    audio_ready = dialogue_ready and layers_ready
    if previous_shot is not None:
        previous_video = previous_shot.get("video", {}).get("output_file")
        previous_final = previous_shot.get("audio", {}).get("output_file")
        previous_ready = (
            _deck_file_ready(base, previous_video)
            or _deck_file_ready(base, previous_final)
        )
        if previous_ready and shot.get("start_image", {}).get("output_file"):
            actions.append(button_markup(
                "use-previous-final-frame",
                "Use previous final frame",
                confirm=True,
                confirm_message=(
                    "Replace this shot's start image with the last frame of "
                    f"{previous_shot.get('id', 'the previous shot')}? Existing "
                    "video renders will not be changed."
                ),
            ))
    if int(state["dialogue_ready"]) < int(state["dialogue_total"]):
        button("generate-dialogue", "Generate voice")
    if shot.get("video", {}).get("output_file"):
        video_cfg = shot.get("video", {})
        configured_model = video_cfg.get("model")
        configured_duration = video_cfg.get("duration")
        video_models = (
            ("minimax/hailuo-3", "Hailuo 3", range(5, 16)),
            ("kwaivgi/kling-v3.0-std", "Kling 3.0 Standard", range(3, 16)),
            ("google/veo-3.1-fast", "Veo 3.1 Fast", (4, 6, 8)),
        )
        options = []
        for model, label, durations in video_models:
            compatible = configured_duration in durations
            duration_note = "" if compatible else (
                f" - requires {', '.join(str(value) for value in durations)}s"
            )
            options.append(
                f'<option value="{html.escape(model, quote=True)}"'
                f'{" selected" if model == configured_model and compatible else ""}'
                f'{" disabled" if not compatible else ""}>'
                f'{html.escape(label)} ({html.escape(model)})'
                f'{html.escape(duration_note)}</option>'
            )
        configured_start_image = video_cfg.get("start_image", "")
        configured_end_image = video_cfg.get("end_image", "")
        image_root = deck_dir.parent / "images"
        image_paths = sorted(
            path for path in image_root.rglob("*")
            if path.is_file() and path.suffix.lower() in {
                ".avif", ".gif", ".jpeg", ".jpg", ".png", ".webp"
            }
        ) if image_root.is_dir() else []
        image_values = {
            path.resolve().relative_to(base.resolve()).as_posix(): path
            for path in image_paths
            if path.resolve().is_relative_to(base.resolve())
        }
        start_image_options = []
        if not configured_start_image:
            start_image_options.append(
                '<option value="" selected disabled>Choose a start image</option>'
            )
        elif configured_start_image not in image_values:
            start_image_options.append(
                f'<option value="{html.escape(str(configured_start_image), quote=True)}" selected>'
                f'{html.escape(str(configured_start_image))} (missing)</option>'
            )
        end_image_options = [
            f'<option value=""{" selected" if not configured_end_image else ""}>'
            'No end image</option>'
        ]
        if configured_end_image and configured_end_image not in image_values:
            end_image_options.append(
                f'<option value="{html.escape(str(configured_end_image), quote=True)}" selected>'
                f'{html.escape(str(configured_end_image))} (missing)</option>'
            )
        for image_value, image_path in image_values.items():
            image_label = image_path.relative_to(deck_dir.parent).as_posix()
            start_image_options.append(
                f'<option value="{html.escape(image_value, quote=True)}"'
                f'{" selected" if image_value == configured_start_image else ""}>'
                f'{html.escape(image_label)}</option>'
            )
            end_image_options.append(
                f'<option value="{html.escape(image_value, quote=True)}"'
                f'{" selected" if image_value == configured_end_image else ""}>'
                f'{html.escape(image_label)}</option>'
            )
        model_help = deck_help(
            "video models",
            "Chooses the generator used for this shot. Unavailable options do not support the shot's configured duration.",
        )
        input_mode_help = deck_help(
            "input modes",
            "Controls how images constrain the generated motion.",
            (
                ("Exact first frame", "Uses the shot image as the exact opening frame, then generates forward."),
                ("Visual references", "Uses the shot image and bound assets as visual guidance, but does not lock the opening frame. Available only on supported models."),
                ("Reverse frame pair", "Generates from the chosen end image back to the start image, then reverses the result. This can make an exact final composition easier to reach."),
            ),
        )
        start_image_help = deck_help(
            "start images",
            "Selects the forward opening frame. In Reverse frame pair mode, the generator receives it as the last frame before Studio reverses the video.",
        )
        end_image_help = deck_help(
            "end images",
            "Selects the forward final frame used by Reverse frame pair. Save end image stores the selection without rendering.",
        )
        render_help = deck_help(
            "render commands",
            "Render video runs the paid generation request. Dry run prints the exact commands without generating or replacing media.",
        )
        actions.append(
            '<div class="video-render-control"><div class="video-control-field">'
            f'<span class="video-control-label"><label for="video-model">Video model</label> {model_help}</span>'
            f'<select id="video-model" class="video-model-select">{"".join(options)}</select></div>'
            '<div class="video-control-field">'
            f'<span class="video-control-label"><label for="video-input-mode">Input mode</label> {input_mode_help}</span>'
            '<select id="video-input-mode" class="video-input-mode-select">'
            f'<option value="first_frame"{" selected" if shot.get("video", {}).get("input_mode", "first_frame") == "first_frame" else ""}>'
            'Exact first frame</option>'
            f'<option value="references"{" selected" if shot.get("video", {}).get("input_mode") == "references" else ""}>'
            'Visual references</option>'
            f'<option value="reverse_frame_pair"{" selected" if shot.get("video", {}).get("input_mode") == "reverse_frame_pair" else ""}'
            f'{"" if shot.get("video", {}).get("end_image") else " disabled"}>'
            'Reverse frame pair</option></select></div>'
            '<div class="video-control-field">'
            f'<span class="video-control-label"><label for="video-start-image">Start image</label> {start_image_help}</span>'
            '<select id="video-start-image" class="video-start-image-select">'
            f'{"".join(start_image_options)}</select></div>'
            f'{button_markup("update-video-start-image", "Save start image")}'
            '<div class="video-control-field">'
            f'<span class="video-control-label"><label for="video-end-image">End image</label> {end_image_help}</span>'
            '<select id="video-end-image" class="video-end-image-select">'
            f'{"".join(end_image_options)}</select></div>'
            f'{button_markup("update-video-end-image", "Save end image")}'
            f'{button_markup(
                "render-clips",
                "Regenerate raw clip" if state["clip"] else "Render video",
                confirm=True,
                confirm_message=(
                    "Replace the existing raw clip with a newly generated video? "
                    "This may use a paid generation API."
                    if state["clip"] else None
                ),
            )}'
            f'{button_markup("dry-run-clips", "Dry run")}{render_help}</div>'
        )
    if not state["mix"] and audio.get("mix_file"):
        button(
            "build-mixes", "Build audio mix",
            blocked=None if audio_ready else "Generate voice and provide reviewed sound layers first",
        )
    if not state["final"] and audio.get("output_file"):
        final_blockers = []
        if not state["clip"]:
            final_blockers.append("render the raw video")
        if not audio_ready:
            final_blockers.append("complete the audio sources")
        button(
            "build-finals", "Build final clip",
            blocked=("First " + " and ".join(final_blockers)) if final_blockers else None,
        )
    if not actions and not sound_rows:
        return ""
    sounds = (
        '<div class="sound-requests"><h3>Sound requests</h3>'
        '<p>Candidate sets stay outside the production mix until a reviewed '
        'WAV is explicitly approved.</p>'
        f'<ul>{"".join(sound_rows)}</ul></div>'
        if sound_rows else ""
    )
    return (
        '<section class="shot-actions" aria-labelledby="shot-actions-title">'
        '<div><div class="section-title-row"><h2 id="shot-actions-title">Shot actions</h2>'
        f'{deck_help("shot actions", "Runs generation and assembly tasks for this shot only. Completed outputs are reused unless an action explicitly says it will replace them.")}'
        '</div>'
        '<p>Run this shot only. Existing outputs are reused unless you choose to regenerate them.</p></div>'
        f'{sounds}<div class="shot-action-buttons">{"".join(actions)}</div>'
        '<span id="shot-action-status" class="shot-action-status" aria-live="polite">'
        'Connecting to review server...</span><button id="shot-action-refresh" type="button" hidden>'
        'Refresh shot</button><pre id="shot-action-output" hidden></pre></section>'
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
        f'{link("Reference Library", "references.html", "references")}'
        f'{link("BOM", "bom.html", "bom")}'
        '</div></div></nav>'
    )


def _studio_bom_panel(storyboard: dict, base: Path, deck_dir: Path) -> str:
    bom_path = deck_dir.parent / "bom.md"
    bom_data_path = deck_dir.parent / "bom.json"
    if not bom_path.is_file() and not bom_data_path.is_file():
        return ""
    try:
        bom = bom_path.read_text(encoding="utf-8") if bom_path.is_file() else ""
    except OSError:
        bom = ""

    def clean_cell(value: str) -> str:
        return re.sub(r"[`*]", "", value).strip()

    recommended = "Not specified"
    budget = "Not specified"
    serial_time = "Not specified"
    for line in bom.splitlines():
        cells = [clean_cell(cell) for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and "Workhorse" in cells[0]:
            recommended = cells[-1]
        elif len(cells) >= 2 and cells[0].startswith("Budget"):
            budget = cells[-1]
        elif len(cells) >= 2 and cells[0] == "Wall clock, serial":
            serial_time = cells[-1]

    verified = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", bom)
    verified_text = verified.group(1) if verified else "Date not recorded"
    try:
        bom_data = json.loads(bom_data_path.read_text(encoding="utf-8"))
        estimates = bom_data["estimates"]
        json_values = (
            estimates["recommended"]["total_usd"],
            estimates["budget"]["total_usd"],
            estimates["serial_time"]["min_minutes"],
            estimates["serial_time"]["max_minutes"],
            estimates["serial_time"]["typical_minutes"],
            bom_data["pricing_verified"],
        )
        if (
            bom_data.get("schema_version") == 1
            and all(
                isinstance(value, (int, float)) and not isinstance(value, bool)
                for value in json_values[:-1]
            )
            and isinstance(json_values[-1], str)
            and re.fullmatch(r"20\d{2}-\d{2}-\d{2}", json_values[-1])
        ):
            recommended = f"≈ ${json_values[0]:.2f}"
            budget = f"≈ ${json_values[1]:.2f}"
            serial_time = (
                f"≈ {json_values[2]:g}–{json_values[3]:g} min "
                f"(typ. ~{json_values[4]:g} min)"
            )
            verified_text = json_values[-1]
    except (OSError, json.JSONDecodeError, KeyError, TypeError, AttributeError):
        pass

    actual_cost = 0.0
    actual_count = 0
    for shot in storyboard.get("shots", []):
        output = shot.get("video", {}).get("output_file")
        if not isinstance(output, str):
            continue
        sidecar = Path(str(base / output) + ".json")
        try:
            metadata = json.loads(sidecar.read_text(encoding="utf-8"))
            cost = metadata.get("usage", {}).get("cost")
            if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                actual_cost += float(cost)
                actual_count += 1
        except (OSError, json.JSONDecodeError, AttributeError):
            continue

    actual = (
        f"${actual_cost:.2f} across {actual_count} recorded clip"
        f'{"s" if actual_count != 1 else ""}'
        if actual_count else "No recorded generation charges yet"
    )
    document_path = bom_path if bom_path.is_file() else bom_data_path
    bom_url = deck_asset_url(document_path, deck_dir)
    link_label = "Open full BOM" if bom_path.is_file() else "Open BOM data"
    return (
        '<section class="budget-desk" aria-labelledby="budget-title">'
        '<div class="section-head"><div><div class="eyebrow">Planning &amp; spend</div>'
        '<h2 id="budget-title">Budget desk</h2></div>'
        f'<a class="document-link" href="{bom_url}" target="_blank" rel="noopener">'
        f'{link_label} <span>&#8599;</span></a></div>'
        '<div class="budget-grid">'
        f'<div><span>Recommended estimate</span><strong>{html.escape(recommended)}</strong></div>'
        f'<div><span>Budget estimate</span><strong>{html.escape(budget)}</strong></div>'
        f'<div><span>Serial production time</span><strong>{html.escape(serial_time)}</strong></div>'
        f'<div><span>Recorded API spend</span><strong>{html.escape(actual)}</strong></div>'
        '</div>'
        f'<p class="budget-note">Pricing verified {html.escape(verified_text)}. '
        'Estimates include the BOM retake allowance; recorded spend uses available '
        '<code>usage.cost</code> sidecars and may be incomplete.</p></section>'
    )


def _studio_bom_details(deck_dir: Path) -> str:
    try:
        data = json.loads((deck_dir.parent / "bom.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        return ""

    def text(value: object) -> str:
        return html.escape(str(value))

    def money(value: object) -> str:
        return f"${value:.2f}" if isinstance(value, (int, float)) else "Not specified"

    sections = []
    project = data.get("project")
    if isinstance(project, dict):
        stats = (
            ("Shots", project.get("shot_count")),
            ("Screen time", f'{project.get("video_duration_seconds")} s'),
            ("Reference anchors", project.get("reference_anchor_count")),
        )
        sections.append(
            '<section class="bom-section"><div class="section-head"><div>'
            '<div class="eyebrow">Production scope</div><h2>Project inventory</h2>'
            '</div></div><div class="detail-grid">' + "".join(
                f'<div><span>{label}</span><strong>{text(value)}</strong></div>'
                for label, value in stats if value is not None
            ) + '</div></section>'
        )

    models = data.get("models")
    if isinstance(models, dict):
        cards = []
        for role, model in models.items():
            if not isinstance(model, dict):
                continue
            facts = []
            for key in ("quality", "resolution", "aspect_ratio", "audio"):
                if key in model:
                    facts.append(f'{key.replace("_", " ").title()}: {text(model[key])}')
            if "estimated_unit_cost_usd" in model:
                facts.append(f'Estimated unit cost: {money(model["estimated_unit_cost_usd"])}')
            if "duration_cost_usd_per_second" in model:
                facts.append(f'Runtime: {money(model["duration_cost_usd_per_second"])} / second')
            if "first_frame_cost_usd" in model:
                facts.append(f'First frame: {money(model["first_frame_cost_usd"])}')
            note = model.get("pricing_note")
            cards.append(
                '<article class="model-card">'
                f'<span>{text(role.replace("_", " "))}</span><h3>{text(model.get("id", "Not specified"))}</h3>'
                f'<p>{"<br>".join(facts)}</p>'
                f'{f"<small>{text(note)}</small>" if note else ""}</article>'
            )
        if cards:
            sections.append(
                '<section class="bom-section"><div class="section-head"><div>'
                '<div class="eyebrow">Generation setup</div><h2>Models and pricing</h2>'
                f'</div></div><div class="model-grid">{"".join(cards)}</div></section>'
            )

    line_items = data.get("line_items")
    if isinstance(line_items, list) and line_items:
        rows = []
        for item in line_items:
            if not isinstance(item, dict):
                continue
            video_costs = item.get("video_cost_usd", {})
            video_cost = next(iter(video_costs.values()), None) if isinstance(video_costs, dict) else None
            rows.append(
                '<tr>'
                f'<td><a href="{urllib.parse.quote(str(item.get("shot_id", "")))}.html">{text(item.get("shot_id", ""))}</a></td>'
                f'<td>{text(item.get("title", ""))}</td>'
                f'<td>{text(item.get("duration_seconds", ""))} s</td>'
                f'<td>{money(item.get("image_cost_usd"))}</td><td>{money(video_cost)}</td>'
                '</tr>'
            )
        sections.append(
            '<section class="bom-section"><div class="section-head"><div>'
            '<div class="eyebrow">Per-shot estimate</div><h2>Line items</h2></div></div>'
            '<div class="table-scroll"><table><thead><tr><th>Shot</th><th>Title</th>'
            f'<th>Duration</th><th>Image</th><th>Video</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div></section>'
        )

    totals = data.get("totals")
    if isinstance(totals, dict):
        video_totals = totals.get("video_cost_usd", {})
        video_total = next(iter(video_totals.values()), None) if isinstance(video_totals, dict) else None
        values = (
            ("Shot images", totals.get("shot_images_cost_usd")),
            ("Reference anchors", totals.get("reference_anchors_cost_usd")),
            ("All images", totals.get("images_cost_usd")),
            ("Video", video_total),
        )
        sections.append(
            '<section class="bom-section"><div class="section-head"><div>'
            '<div class="eyebrow">Base generation</div><h2>Cost totals</h2></div></div>'
            '<div class="detail-grid">' + "".join(
                f'<div><span>{label}</span><strong>{money(value)}</strong></div>'
                for label, value in values
            ) + '</div></section>'
        )

    estimates = data.get("estimates")
    concurrent = estimates.get("concurrent_time") if isinstance(estimates, dict) else None
    if isinstance(concurrent, dict):
        sections.append(
            '<section class="bom-section"><div class="section-head"><div>'
            '<div class="eyebrow">Parallel execution</div><h2>Concurrent production</h2></div></div>'
            f'<p class="prose">Running {text(concurrent.get("jobs", "multiple"))} jobs at a time '
            f'is estimated at {text(concurrent.get("min_minutes", "?"))}–'
            f'{text(concurrent.get("max_minutes", "?"))} minutes.</p></section>'
        )

    exclusions = data.get("exclusions")
    if isinstance(exclusions, list) and exclusions:
        sections.append(
            '<section class="bom-section"><div class="section-head"><div>'
            '<div class="eyebrow">Not included</div><h2>Scope exclusions</h2></div></div><ul class="exclusions">'
            + "".join(f'<li>{text(item)}</li>' for item in exclusions) + '</ul></section>'
        )
    return "".join(sections)


def create_studio_bom_page(storyboard: dict, base: Path, deck_dir: Path) -> Path:
    project = storyboard.get("project", {})
    title = html.escape(str(project.get("title", "Storyboard")))
    panel = _studio_bom_panel(storyboard, base, deck_dir)
    details = _studio_bom_details(deck_dir)
    if not panel:
        panel = (
            '<section class="empty"><h2>No BOM available</h2>'
            '<p>Add <code>bom.md</code> or <code>bom.json</code> to the project, '
            'then regenerate the Studio deck.</p></section>'
        )
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>BOM / {title}</title>
<style>
:root {{ color-scheme:dark; --ink:#e8f1ff; --dim:#84a8c3; --line:#244664; --cyan:#61d0e6; }}
* {{ box-sizing:border-box; }} body {{ margin:0; min-height:100vh; color:var(--ink); background:#061426; background-image:linear-gradient(135deg,#0b2744 0%,#061426 58%,#020914 100%); font:15px/1.5 "Avenir Next",Avenir,sans-serif; }}
a {{ color:inherit; }} .studio-nav {{ position:sticky; top:0; z-index:20; border-bottom:1px solid var(--line); background:#04111ef2; backdrop-filter:blur(12px); }}
.studio-nav-inner {{ display:flex; width:min(1240px,calc(100% - 40px)); min-height:54px; margin:auto; align-items:stretch; justify-content:space-between; gap:28px; }}
.studio-home,.studio-nav-links a {{ display:flex; align-items:center; color:var(--ink); font-size:.74rem; font-weight:800; text-decoration:none; text-transform:uppercase; }} .studio-home {{ color:var(--cyan); }}
.studio-nav-links {{ display:flex; align-items:stretch; gap:28px; }} .studio-nav-links a {{ border-bottom:2px solid transparent; }} .studio-nav-links a:hover,.studio-nav-links a:focus-visible,.studio-nav-links a[aria-current="page"] {{ color:var(--cyan); border-bottom-color:var(--cyan); }}
header,main,footer {{ width:min(1240px,calc(100% - 40px)); margin:auto; }} header {{ padding:42px 0 24px; border-bottom:1px solid var(--line); }} .eyebrow {{ color:var(--cyan); font-size:.72rem; font-weight:800; text-transform:uppercase; }} h1,h2 {{ font-family:Georgia,serif; font-weight:600; }} h1 {{ margin:4px 0; font-size:clamp(2rem,5vw,4.4rem); }} main {{ padding:34px 0 64px; }}
.budget-desk {{ padding:24px 0; border-top:1px solid var(--line); border-bottom:1px solid var(--line); }} .section-head {{ display:flex; align-items:center; justify-content:space-between; gap:24px; margin-bottom:18px; }} .section-head h2 {{ margin:4px 0; }}
.document-link {{ color:var(--cyan); font-size:.76rem; font-weight:800; text-decoration:none; text-transform:uppercase; }} .budget-grid {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); border-top:1px solid var(--line); border-left:1px solid var(--line); }}
.budget-grid>div {{ min-height:116px; padding:20px; border-right:1px solid var(--line); border-bottom:1px solid var(--line); background:#081d31; }} .budget-grid span {{ display:block; color:var(--dim); font-size:.7rem; text-transform:uppercase; }} .budget-grid strong {{ display:block; margin-top:13px; font:600 1.25rem/1.25 Georgia,serif; }}
.budget-note,.empty p {{ color:var(--dim); }} .budget-note {{ margin:13px 0 0; font-size:.72rem; }} .budget-note code {{ display:inline; }} .empty {{ padding:28px; border:1px solid var(--line); background:#081d31; }} footer {{ padding:22px 0 34px; color:var(--dim); border-top:1px solid var(--line); font-size:.76rem; }}
.bom-section {{ margin-top:48px; }} .detail-grid,.model-grid {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); border-top:1px solid var(--line); border-left:1px solid var(--line); }} .detail-grid>div,.model-card {{ min-width:0; padding:20px; border-right:1px solid var(--line); border-bottom:1px solid var(--line); background:#081d31; }} .detail-grid span,.model-card>span {{ display:block; color:var(--dim); font-size:.7rem; text-transform:uppercase; }} .detail-grid strong {{ display:block; margin-top:10px; font:600 1.2rem Georgia,serif; }} .model-card h3 {{ margin:8px 0; overflow-wrap:anywhere; font:600 1rem Georgia,serif; }} .model-card p,.model-card small,.prose,.exclusions {{ color:var(--dim); }} .model-card p {{ margin:0 0 8px; }} .table-scroll {{ overflow-x:auto; }} table {{ width:100%; border-collapse:collapse; background:#081d31; }} th,td {{ padding:12px 14px; border:1px solid var(--line); text-align:left; white-space:nowrap; }} th {{ color:var(--cyan); font-size:.7rem; text-transform:uppercase; }} td:nth-child(2) {{ width:100%; white-space:normal; }} td a {{ color:var(--cyan); text-decoration:none; }} .exclusions {{ display:grid; gap:8px; padding-left:20px; }}
@media(max-width:760px) {{ .budget-grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} .studio-nav-inner {{ width:min(100% - 24px,1240px); gap:18px; overflow-x:auto; }} .studio-nav-links {{ gap:20px; }} .studio-home,.studio-nav-links a {{ flex:0 0 auto; }} }}
@media(max-width:900px) {{ .detail-grid,.model-grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} }} @media(max-width:480px) {{ header,main,footer {{ width:min(100% - 24px,1240px); }} .budget-grid,.detail-grid,.model-grid {{ grid-template-columns:1fr; }} .section-head {{ align-items:start; flex-direction:column; }} }}
</style></head><body>{_studio_navigation("bom")}<header><div class="eyebrow">Production studio / Planning &amp; spend</div><h1>Bill of materials</h1></header><main>{panel}{details}</main><footer>Generated from the project BOM and recorded generation sidecars.</footer></body></html>"""
    output = deck_dir / "bom.html"
    output.write_text(page, encoding="utf-8")
    log(f"BOM page saved: {output}")
    return output


def _asset_reference_states(asset: dict, reference_images: dict,
                            base: Path) -> list[dict]:
    states = []
    for spec in asset.get("references", []):
        try:
            if not isinstance(spec, dict):
                raise VisualAssetError("reference must be an object")
            if "ref" in spec:
                reference_id = spec["ref"]
                reference = reference_images.get(reference_id)
                if not isinstance(reference, dict):
                    raise VisualAssetError(f"unknown reference key: {reference_id}")
                path = _asset_path(
                    reference.get("output_file"), base,
                    f"reference {reference_id}",
                )
                label = str(reference_id)
            else:
                path = _asset_path(spec.get("image"), base, "direct image reference")
                label = "Direct image"
            if path is None:
                raise VisualAssetError("reference has no output path")
            status = "ready" if path.is_file() else "anchor not generated"
            states.append({"label": label, "path": path, "status": status})
        except (VisualAssetError, OSError) as exc:
            states.append({"label": "Invalid reference", "path": None,
                           "status": "invalid", "detail": str(exc)})
    return states


def _studio_visual_asset_panel(project: dict, shots: list[dict],
                               base: Path, deck_dir: Path,
                               review_token: str | None = None) -> str:
    assets = project.get("assets", {})
    reference_images = project.get("reference_images", {})
    if not isinstance(assets, dict) or not assets:
        return ""
    bound_shots = {
        shot.get("id") for shot in shots
        if shot.get("start_image", {}).get("assets")
    }
    bound_ids = {
        binding.get("asset")
        for shot in shots
        for binding in shot.get("start_image", {}).get("assets", [])
        if isinstance(binding, dict)
    }
    reference_states = [
        state
        for asset in assets.values() if isinstance(asset, dict)
        for state in _asset_reference_states(asset, reference_images, base)
    ]
    ready_count = sum(state["status"] == "ready" for state in reference_states)
    asset_count = len(bound_ids & set(assets))
    shot_count = len(bound_shots)
    asset_label = "asset" if asset_count == 1 else "assets"
    shot_label = "shot" if shot_count == 1 else "shots"
    cards = []
    for asset_id, asset in assets.items():
        if not isinstance(asset, dict):
            continue
        states = _asset_reference_states(asset, reference_images, base)
        status = "ready" if states and all(
            state["status"] == "ready" for state in states
        ) else "attention"
        reference_rows = []
        candidates = list_visual_asset_candidates(deck_dir.parent, str(asset_id))
        for state in states:
            reference_id = str(state["label"])
            reference_candidates = [
                candidate for candidate in candidates
                if candidate.reference_id == reference_id
            ]
            preview = ""
            if state["path"] is not None and state["status"] == "ready":
                preview = (
                    f'<img src="{deck_asset_url(state["path"], deck_dir)}" '
                    f'alt="Canonical {html.escape(reference_id, quote=True)}">'
                )
            candidate_cards = []
            for candidate in reference_candidates:
                controls = ""
                if review_token is not None:
                    reviewer_id = f"reviewer-{asset_id}-{reference_id}-{candidate.path.stem}"
                    controls = (
                        f'<label for="{html.escape(reviewer_id, quote=True)}">Reviewer</label>'
                        f'<input id="{html.escape(reviewer_id, quote=True)}" '
                        'class="asset-reviewer" type="text" maxlength="100">'
                        '<button class="action-button asset-action-button" type="button" '
                        'data-action="approve-visual-asset-candidate" data-confirm="false" '
                        f'data-asset-id="{html.escape(str(asset_id), quote=True)}" '
                        f'data-reference-id="{html.escape(reference_id, quote=True)}" '
                        f'data-candidate-file="{html.escape(candidate.path.name, quote=True)}" '
                        f'data-reviewer-for="{html.escape(reviewer_id, quote=True)}">'
                        'Approve candidate</button>'
                    )
                candidate_cards.append(
                    '<div class="asset-candidate">'
                    f'<img src="{deck_asset_url(candidate.path, deck_dir)}" '
                    f'alt="Visual asset candidate {html.escape(candidate.path.name, quote=True)}">'
                    f'<code>{html.escape(candidate.path.name)}</code>{controls}</div>'
                )
            generate = ""
            if review_token is not None and state["label"] != "Invalid reference":
                generate = (
                    '<button class="action-button asset-action-button" type="button" '
                    'data-action="generate-visual-asset-candidate" data-confirm="true" '
                    f'data-asset-id="{html.escape(str(asset_id), quote=True)}" '
                    f'data-reference-id="{html.escape(reference_id, quote=True)}">'
                    'Generate candidate</button>'
                )
            reference_rows.append(
                '<div class="asset-reference-manager">'
                f'<div class="asset-canonical">{preview}<div><strong>{html.escape(reference_id)}</strong>'
                f'<span>{html.escape(str(state["status"]).title())}</span>{generate}</div></div>'
                f'<div class="asset-candidates">{"".join(candidate_cards)}</div></div>'
            )
        edit_controls = ""
        if review_token is not None:
            type_options = "".join(
                f'<option value="{html.escape(asset_type, quote=True)}"'
                f'{" selected" if asset.get("type") == asset_type else ""}>'
                f'{html.escape(asset_type.replace("_", " "))}</option>'
                for asset_type in sorted(ASSET_TYPES)
            )
            binding_rows = []
            for shot in shots:
                for binding in shot.get("start_image", {}).get("assets", []):
                    if not isinstance(binding, dict) or binding.get("asset") != asset_id:
                        continue
                    options = "".join(
                        f'<option value="{visibility}"'
                        f'{" selected" if binding.get("visibility", "visible") == visibility else ""}>'
                        f'{visibility.title()}</option>'
                        for visibility in sorted(ASSET_VISIBILITIES)
                    )
                    binding_rows.append(
                        f'<div class="asset-binding-edit" data-shot-id="{html.escape(str(shot.get("id")), quote=True)}">'
                        f'<strong>{html.escape(str(shot.get("id")))}</strong>'
                        f'<select class="asset-binding-visibility">{options}</select>'
                        f'<input class="asset-binding-notes" type="text" '
                        f'value="{html.escape(str(binding.get("shot_notes", "")), quote=True)}" '
                        'placeholder="Shot notes"></div>'
                    )
            constraints = "\n".join(str(value) for value in asset.get("constraints", []))
            motion = "\n".join(str(value) for value in asset.get("motion_constraints", []))
            edit_controls = (
                '<details class="asset-editor"><summary>Edit asset and bindings</summary>'
                '<div class="asset-edit-grid">'
                f'<label>Type<select class="asset-edit-type">{type_options}</select></label>'
                f'<label>Name<input class="asset-edit-name" type="text" value="{html.escape(str(asset.get("name", "")), quote=True)}"></label>'
                f'<label class="wide">Description<textarea class="asset-edit-description">{html.escape(str(asset.get("description", "")))}</textarea></label>'
                f'<label class="wide">Still constraints<textarea class="asset-edit-constraints">{html.escape(constraints)}</textarea></label>'
                f'<label class="wide">Motion constraints<textarea class="asset-edit-motion">{html.escape(motion)}</textarea></label>'
                f'<div class="wide asset-binding-list">{"".join(binding_rows)}</div>'
                '<button class="action-button asset-action-button" type="button" '
                'data-action="update-visual-asset" data-confirm="false" '
                f'data-asset-id="{html.escape(str(asset_id), quote=True)}">Save asset changes</button>'
                '</div></details>'
            )
        cards.append(
            '<div class="visual-asset-summary">'
            f'<strong>{html.escape(str(asset.get("name", asset_id)))}</strong>'
            f'<span>{html.escape(str(asset.get("type", "untyped")).replace("_", " "))}</span>'
            f'<span class="asset-readiness {status}">'
            f'{"Ready" if status == "ready" else "Needs attention"}</span>'
            f'<div class="asset-reference-list">{"".join(reference_rows)}</div>'
            f'{edit_controls}</div>'
        )
    return (
        '<section class="visual-assets-overview" aria-labelledby="assets-title">'
        '<div class="section-head"><div><div class="eyebrow">Canonical continuity</div>'
        '<h2 id="assets-title">Visual asset coverage</h2></div>'
        f'<p>{asset_count} {asset_label} bound across {shot_count} {shot_label}; '
        f'{ready_count} of {len(reference_states)} references ready.</p></div>'
        f'<div class="visual-asset-grid">{"".join(cards)}</div></section>'
    )


def _deck_visual_assets(shot: dict, project: dict, base: Path,
                        deck_dir: Path) -> str:
    assets = project.get("assets", {})
    reference_images = project.get("reference_images", {})
    bindings = shot.get("start_image", {}).get("assets", [])
    if not isinstance(assets, dict) or not isinstance(bindings, list) or not bindings:
        return ""
    cards = []
    for binding in bindings:
        if not isinstance(binding, dict):
            continue
        asset_id = binding.get("asset")
        asset = assets.get(asset_id)
        if not isinstance(asset, dict):
            cards.append(
                '<li class="visual-asset"><strong>Invalid asset binding</strong>'
                f'<span class="asset-readiness invalid">{html.escape(str(asset_id))}</span></li>'
            )
            continue
        references = []
        for state in _asset_reference_states(asset, reference_images, base):
            status = str(state["status"])
            status_label = (
                "Anchor not generated" if status == "anchor not generated"
                else status.title()
            )
            if status == "ready":
                media = (
                    f'<img src="{deck_asset_url(state["path"], deck_dir)}" '
                    f'alt="Reference for {html.escape(str(asset.get("name", asset_id)), quote=True)}">'
                )
            else:
                media = '<div class="asset-reference-missing">No preview</div>'
            references.append(
                '<div class="asset-reference">'
                f'{media}<span>{html.escape(str(state["label"]))}</span>'
                f'<strong class="asset-readiness {status.replace(" ", "-")}">'
                f'{html.escape(status_label)}</strong></div>'
            )
        constraints = "".join(
            f'<li>{html.escape(str(constraint))}</li>'
            for constraint in asset.get("constraints", [])
        )
        notes = binding.get("shot_notes")
        cards.append(
            '<li class="visual-asset">'
            f'<div class="visual-asset-heading"><div><strong>{html.escape(str(asset.get("name", asset_id)))}</strong>'
            f'<span>{html.escape(str(asset.get("type", "untyped")))}</span></div>'
            f'<span class="asset-visibility">{html.escape(str(binding.get("visibility", "visible")).title())}</span></div>'
            f'{f"<p>{html.escape(str(notes))}</p>" if notes else ""}'
            f'{f"<ul class=\"asset-constraints\">{constraints}</ul>" if constraints else ""}'
            f'<div class="asset-references">{"".join(references)}</div></li>'
        )
    return (
        '<section class="visual-assets" aria-labelledby="visual-assets-title">'
        '<h2 id="visual-assets-title">Visual assets</h2>'
        f'<ul>{"".join(cards)}</ul></section>'
    )


def _deck_video_references(shot: dict, project: dict, base: Path,
                           deck_dir: Path) -> str:
    reference_images = project.get("reference_images", {})
    assets = project.get("assets", {})
    video_cfg = shot.get("video", {})
    input_mode = video_cfg.get("input_mode", "first_frame")
    start_image = video_cfg.get("start_image")
    entries = []
    if start_image:
        entries.append((
            {
                "image": start_image,
                "role": (
                    "Storyboard start-image guidance."
                    if input_mode == "references" else
                    "Forward start; supplied as the generated last frame."
                    if input_mode == "reverse_frame_pair" else
                    "Exact first frame."
                ),
            },
            "Visual reference" if input_mode == "references" else
            "Forward start" if input_mode == "reverse_frame_pair" else
            "Frame image",
        ))
    if video_cfg.get("end_image"):
        entries.append((
            {
                "image": video_cfg["end_image"],
                "role": (
                    "Forward end; supplied as the generated first frame."
                    if input_mode == "reverse_frame_pair" else
                    "Configured end image; select Reverse frame pair to use it."
                ),
            },
            "Forward end",
        ))
    if input_mode == "references":
        entries.extend(
            (spec, "Explicit video reference")
            for spec in video_cfg.get("references", [])
            if isinstance(spec, dict)
        )
        for binding in shot.get("start_image", {}).get("assets", []):
            if not isinstance(binding, dict):
                continue
            asset = assets.get(binding.get("asset")) if isinstance(assets, dict) else None
            if not isinstance(asset, dict):
                continue
            source = f'Bound asset: {asset.get("name", binding.get("asset"))}'
            entries.extend(
                (spec, source)
                for spec in asset.get("references", [])
                if isinstance(spec, dict)
            )
    cards = []
    seen_paths = set()
    for spec, source in entries:
        state = _asset_reference_states(
            {"references": [spec]}, reference_images, base
        )[0]
        path = state.get("path")
        if path is not None:
            resolved_path = path.resolve()
            if resolved_path in seen_paths:
                continue
            seen_paths.add(resolved_path)
        status = str(state["status"])
        status_label = (
            "Anchor not generated" if status == "anchor not generated"
            else status.title()
        )
        media = (
            f'<img src="{deck_asset_url(path, deck_dir)}" '
            f'alt="Video reference {html.escape(str(state["label"]), quote=True)}">'
            if status == "ready"
            else '<div class="asset-reference-missing">No preview</div>'
        )
        role = spec.get("role")
        cards.append(
            '<div class="asset-reference">'
            f'{media}<strong>{html.escape(str(state["label"]))}</strong>'
            f'<span>{html.escape(source)}</span>'
            f'{f"<span>{html.escape(str(role))}</span>" if role else ""}'
            f'<strong class="asset-readiness {status.replace(" ", "-")}">'
            f'{html.escape(status_label)}</strong></div>'
        )
    if not cards:
        return ""
    return (
        '<section class="video-references" aria-labelledby="video-references-title">'
        '<h2 id="video-references-title">Video references</h2>'
        f'<p><strong>Input mode:</strong> {html.escape(input_mode.replace("_", " ").title())}</p>'
        f'{"<p>Generation runs from the forward end to the forward start, then Studio reverses the downloaded video.</p>" if input_mode == "reverse_frame_pair" else ""}'
        f'<div class="asset-references">{"".join(cards)}</div></section>'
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


def _studio_reference_gallery(project: dict, base: Path, deck_dir: Path,
                              review_token: str | None,
                              management_link: bool = True) -> str:
    references = project.get("reference_images", {})
    if not isinstance(references, dict) or not references:
        return ""
    project_dir = deck_dir.parent.resolve()
    rows = []
    for reference_id, reference in references.items():
        if not isinstance(reference, dict):
            continue
        output_file = reference.get("output_file")
        canonical = (base / output_file).resolve() \
            if isinstance(output_file, str) and output_file else None
        if canonical is None or not canonical.is_file():
            preview = '<div class="reference-missing">Reference pending</div>'
            controls = ""
        else:
            preview = (
                f'<img class="reference-source-preview" '
                f'src="{deck_asset_url(canonical, deck_dir)}" '
                f'alt="Canonical reference {html.escape(str(reference_id), quote=True)}">'
            )
            source_paths = [canonical, *list_reference_versions(project_dir, str(reference_id))]
            source_options = []
            for source_index, source in enumerate(source_paths):
                source_value = source.relative_to(base.resolve()).as_posix()
                label = "Canonical" if source_index == 0 else source.stem
                source_options.append(
                    f'<option value="{html.escape(source_value, quote=True)}" '
                    f'data-preview-url="{deck_asset_url(source, deck_dir)}" '
                    f'data-source-label="{html.escape(label, quote=True)}">'
                    f'{html.escape(label)}</option>'
                )
            preset_options = "".join(
                f'<option value="{html.escape(preset_id, quote=True)}" '
                f'data-prompt="{html.escape(prompt, quote=True)}">{html.escape(label)}</option>'
                for preset_id, label, prompt in REFERENCE_MOTION_PRESETS
            )
            default_prompt = REFERENCE_MOTION_PRESETS[0][2]
            aspect_value = str(reference.get("aspect_ratio", "16:9"))
            aspect_options = "".join(
                f'<option value="{html.escape(value, quote=True)}"'
                f'{" selected" if value == aspect_value else ""}>'
                f'{html.escape(value)}</option>'
                for value in REFERENCE_ASPECT_RATIOS
            )
            generate = ""
            image_controls = ""
            if review_token is not None:
                generate = (
                    '<button class="action-button reference-motion-generate" type="button" '
                    'data-action="generate-reference-motion" data-confirm="true" '
                    f'data-reference-id="{html.escape(str(reference_id), quote=True)}">'
                    'Generate motion clip</button>'
                )
                identity_options = []
                seen_identity_paths: set[str] = set()
                for other_id, other in references.items():
                    if not isinstance(other, dict):
                        continue
                    other_output = other.get("output_file")
                    if isinstance(other_output, str) and other_output \
                            and (base / other_output).is_file():
                        if other_output not in seen_identity_paths:
                            seen_identity_paths.add(other_output)
                            identity_options.append(
                                (other_output, f"Reference: {other_id}")
                            )
                    for version in list_reference_versions(project_dir, str(other_id)):
                        version_value = version.relative_to(
                            base.resolve()
                        ).as_posix()
                        if version_value not in seen_identity_paths:
                            seen_identity_paths.add(version_value)
                            identity_options.append(
                                (version_value,
                                 f"Reference: {other_id} / {version.stem}")
                            )
                assets = project.get("assets", {}) \
                    if isinstance(project.get("assets"), dict) else {}
                for asset_id, asset in assets.items():
                    if not isinstance(asset, dict) \
                            or not isinstance(asset.get("references"), list):
                        continue
                    for spec in asset["references"]:
                        if not isinstance(spec, dict):
                            continue
                        if isinstance(spec.get("ref"), str):
                            other = references.get(spec["ref"], {})
                            value = other.get("output_file") \
                                if isinstance(other, dict) else None
                        elif isinstance(spec.get("image"), str):
                            value = spec["image"]
                        else:
                            value = None
                        if not isinstance(value, str) or not value \
                                or value in seen_identity_paths \
                                or not (base / value).is_file():
                            continue
                        seen_identity_paths.add(value)
                        role = str(spec.get("role") or asset.get("name") or asset_id)
                        identity_options.append((value, f"Asset: {role}"))
                identity_select = "".join(
                    f'<option value="{html.escape(value, quote=True)}" '
                    f'title="{html.escape(label, quote=True)}">'
                    f'{html.escape(label)}</option>'
                    for value, label in identity_options
                )
                image_controls = (
                    '<div class="reference-motion-fields">'
                    '<label class="wide">Image prompt<textarea '
                    'class="reference-image-prompt" maxlength="20000" '
                    'placeholder="Describe the new view to generate from the '
                    'selected source, e.g. the same room seen from the doorway.">'
                    '</textarea></label>'
                    '<label>Identity references<select '
                    'class="reference-image-refs" multiple size="4">'
                    f'{identity_select}</select></label>'
                    f'<label>Aspect ratio<select '
                    f'class="reference-image-aspect">{aspect_options}</select></label>'
                    '</div>'
                    '<button class="action-button reference-image-generate" '
                    'type="button" data-action="generate-reference-version" '
                    'data-confirm="true" '
                    f'data-reference-id="{html.escape(str(reference_id), quote=True)}">'
                    'Generate image version</button>'
                )
            controls = (
                '<div class="reference-motion-manager">'
                '<div class="reference-motion-fields">'
                f'<label>Source<select class="reference-motion-source">{"".join(source_options)}</select></label>'
                f'<label>Camera move<select class="reference-motion-preset">{preset_options}</select></label>'
                f'<label class="wide">Motion prompt<textarea class="reference-motion-prompt">{html.escape(default_prompt)}</textarea></label>'
                f'</div>{generate}{image_controls}</div>'
            )
        clips = []
        for clip in list_motion_candidates(project_dir, str(reference_id)):
            save = ""
            if review_token is not None:
                save = (
                    '<button class="action-button reference-frame-save" type="button" '
                    'data-action="save-reference-frame" data-confirm="false" '
                    f'data-reference-id="{html.escape(str(reference_id), quote=True)}" '
                    f'data-motion-file="{html.escape(clip.name, quote=True)}">Save frame version</button>'
                )
            clips.append(
                '<div class="reference-motion-clip">'
                f'<video controls muted preload="metadata" src="{deck_asset_url(clip, deck_dir)}"></video>'
                '<div class="reference-motion-scrubber">'
                '<input type="range" min="0" max="1" step="0.001" value="1" '
                'aria-label="Reference motion frame timestamp">'
                '<output>Loading duration...</output>'
                f'{save}</div></div>'
            )
        versions = list_reference_versions(project_dir, str(reference_id))
        version_strip = "".join(
            f'<a href="{deck_asset_url(version, deck_dir)}" target="_blank" rel="noopener">'
            f'<img src="{deck_asset_url(version, deck_dir)}" alt="Version {html.escape(version.stem, quote=True)}"></a>'
            for version in versions
        )
        rows.append(
            '<article class="reference-row">'
            f'<div class="reference-canonical">{preview}<div><strong>{html.escape(str(reference_id))}</strong>'
            f'<span class="reference-preview-label" '
            f'data-aspect-ratio="{html.escape(str(reference.get("aspect_ratio", "reference")), quote=True)}">'
            f'Viewing Canonical / {html.escape(str(reference.get("aspect_ratio", "reference")))}</span></div></div>'
            f'{controls}<div class="reference-motion-clips">{"".join(clips)}</div>'
            f'<div class="reference-version-strip">{version_strip}</div></article>'
        )
    link = (
        '<a class="review-link" href="references.html">Manage reference library '
        '<span>&#8594;</span></a>' if management_link else ""
    )
    return (
        '<section class="reference-gallery" aria-labelledby="reference-gallery-title">'
        '<div class="section-head"><div><div class="eyebrow">Viewpoint exploration</div>'
        '<h2 id="reference-gallery-title">Reference gallery</h2></div>'
        '<div><p>Canonical anchors, generated camera moves, and versioned viewpoints.</p>'
        f'{link}</div></div>'
        f'<div class="reference-list">{"".join(rows)}</div></section>'
    )


def _studio_reference_summary(project: dict, base: Path,
                              deck_dir: Path) -> str:
    references = project.get("reference_images", {})
    if not isinstance(references, dict):
        references = {}
    project_dir = deck_dir.parent.resolve()
    ready = 0
    versions = 0
    motions = 0
    for reference_id, entry in references.items():
        if isinstance(entry, dict) and isinstance(entry.get("output_file"), str) \
                and (base / entry["output_file"]).is_file():
            ready += 1
        versions += len(list_reference_versions(project_dir, str(reference_id)))
        motions += len(list_motion_candidates(project_dir, str(reference_id)))
    return (
        '<section class="reference-hub" aria-labelledby="reference-hub-title">'
        '<div><div class="eyebrow">Canonical anchors</div>'
        '<h2 id="reference-hub-title">Reference library</h2>'
        '<p>Create and remove references, explore camera moves, and save new viewpoints.</p></div>'
        '<div class="reference-hub-stats">'
        f'<span><strong>{ready}/{len(references)}</strong> ready</span>'
        f'<span><strong>{motions}</strong> motion clips</span>'
        f'<span><strong>{versions}</strong> saved views</span></div>'
        '<a class="review-link" href="references.html">Open reference library '
        '<span>&#8594;</span></a></section>'
    )


def create_reference_library_page(storyboard: dict, base: Path, deck_dir: Path,
                                                                    review_token: str | None = None) -> Path:
        project = storyboard.get("project", {})
        references = project.get("reference_images", {})
        explorer = _studio_reference_gallery(
                project, base, deck_dir, review_token, management_link=False
        )
        rows = []
        for reference_id, entry in references.items():
                output_file = entry.get("output_file")
                output_path = base / output_file if isinstance(output_file, str) else None
                if output_path is not None and output_path.is_file():
                        preview = (
                                f'<img src="{deck_asset_url(output_path, deck_dir)}" '
                                f'alt="Canonical reference {html.escape(reference_id)}">'
                        )
                        state = "Canonical ready"
                else:
                        preview = '<div class="missing"><span>Image pending</span></div>'
                        state = "Pending generation"
                usages = reference_usages(storyboard, reference_id)
                usage_text = f"{len(usages)} dependenc{'y' if len(usages) == 1 else 'ies'}"
                usage_detail = ", ".join(usages) if usages else "No storyboard dependencies"
                disabled = " disabled" if usages or review_token is None else ""
                rows.append(
                        '<article class="reference-item">'
                        f'<div class="preview">{preview}</div><div class="copy">'
                        f'<div class="reference-id">{html.escape(reference_id)}</div>'
                        f'<h2>{html.escape(str(entry.get("name", reference_id.replace("_", " ").title())))}</h2>'
                        f'<p class="state">{state} / {html.escape(str(entry.get("aspect_ratio", "16:9")))} / '
                        f'{html.escape(str(entry.get("model", DEFAULT_IMAGE_MODEL)))}</p>'
                        f'<p title="{html.escape(usage_detail, quote=True)}">{html.escape(usage_text)}. '
                        f'{html.escape(usage_detail)}</p>'
                        f'<button class="remove-button" type="button" data-reference-id="{html.escape(reference_id, quote=True)}"'
                        f'{disabled}>Remove from library</button></div></article>'
                )
        if not rows:
                rows.append('<p class="empty">No references are registered yet.</p>')
        options = "".join(
                f'<option value="{html.escape(value, quote=True)}">{html.escape(value)}</option>'
                for value in REFERENCE_ASPECT_RATIOS
        )
        controls = ""
        script = REFERENCE_MOTION_CLIENT_SCRIPT
        if review_token is not None:
                controls = f"""
                <section class="create-panel" aria-labelledby="create-title">
                        <div><div class="eyebrow">New canonical anchor</div><h2 id="create-title">Create reference image</h2></div>
                        <form id="reference-form">
                                <label>Reference ID<input name="reference_id" required maxlength="80" pattern="[A-Za-z0-9_-]+" placeholder="engine_room"></label>
                                <label>Aspect ratio<select name="aspect_ratio">{options}</select></label>
                                <label class="wide">Image prompt<textarea name="reference_prompt" required maxlength="20000" placeholder="Describe a clean, inspectable canonical reference image."></textarea></label>
                                <button type="submit">Generate reference</button>
                        </form>
                        </section>
                        <section class="create-panel" aria-labelledby="upload-title">
                            <div><div class="eyebrow">Existing artwork</div><h2 id="upload-title">Add reference image</h2><p>Register an image as a canonical anchor for motion generation.</p></div>
                            <form id="reference-upload-form">
                                <label>Reference ID<input name="reference_id" required maxlength="80" pattern="[A-Za-z0-9_-]+" placeholder="engine_room"></label>
                                <label>Aspect ratio<select name="aspect_ratio">{options}</select></label>
                                <label class="wide">Image file<input name="reference_image" type="file" required accept="image/png,image/jpeg,image/webp,image/gif,image/avif"></label>
                                <button type="submit">Add to library</button>
                            </form>
                </section>"""
                script += f"""<script>
const studioToken = {json.dumps(review_token)};
const form = document.querySelector('#reference-form');
                const uploadForm = document.querySelector('#reference-upload-form');
const buttons = [...document.querySelectorAll('button')];
const actionButtons = [...document.querySelectorAll('.action-button')];
const actionPanel = document.querySelector('.action-panel');
const status = document.querySelector('#action-status');
const output = document.querySelector('#action-output');
let observedRunningJob = null;
function setBusy(value) {{ buttons.forEach(button => button.disabled = value || button.dataset.blocked === 'true'); }}
function presentJob(job) {{
    actionPanel.classList.toggle('failed', job.status === 'failed');
    const running = job.status === 'running';
    setBusy(running);
    if (job.status === 'idle') {{
        status.textContent = 'Library controls ready';
        return;
    }}
    const label = (job.action || 'Studio action').replaceAll('-', ' ');
    const elapsed = Number.isFinite(job.elapsed_seconds) ?
        ` (${{Math.floor(job.elapsed_seconds / 60)}}m ${{job.elapsed_seconds % 60}}s elapsed)` : '';
    status.textContent = running ? `${{label}} is running...${{elapsed}}` :
        job.status === 'succeeded' ? `${{label}} completed.` : `${{label}} failed.`;
    output.textContent = job.output || '';
    output.hidden = !job.output;
}}
async function fetchCurrentJob() {{
    const response = await fetch('/api/actions/current', {{
        headers: {{'X-Review-Token': studioToken}},
    }});
    const job = await response.json();
    if (!response.ok) throw new Error(job.error || 'Could not read action status');
    return job;
}}
async function monitorStudioJobs() {{
    while (true) {{
        try {{
            const job = await fetchCurrentJob();
            presentJob(job);
            if (job.status === 'running') observedRunningJob = job.id;
            if (observedRunningJob && job.id === observedRunningJob &&
                    job.status === 'succeeded') {{
                location.reload();
                return;
            }}
        }} catch (error) {{
            status.textContent = error.message;
        }}
        await new Promise(resolve => setTimeout(resolve, 1000));
    }}
}}
async function submitAction(payload, message) {{
    setBusy(true); status.textContent = message; output.hidden = true;
    try {{
        const response = await fetch('/api/actions', {{method: 'POST', headers: {{'Content-Type': 'application/json', 'X-Review-Token': studioToken}}, body: JSON.stringify(payload)}});
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || 'Action failed');
        observedRunningJob = result.id;
        presentJob(result);
    }} catch (error) {{
        actionPanel.classList.add('failed');
        status.textContent = 'Could not start Studio action.';
        output.textContent = error.message;
        output.hidden = false;
        setBusy(false);
    }}
}}
form.addEventListener('submit', event => {{
    event.preventDefault();
    if (!confirm('Generate one paid canonical reference image with OpenRouter?')) return;
    const data = new FormData(form);
    submitAction({{action: 'create-reference-image', reference_id: data.get('reference_id'), reference_prompt: data.get('reference_prompt'), aspect_ratio: data.get('aspect_ratio')}}, 'Generating canonical reference...');
}});
uploadForm.addEventListener('submit', async event => {{
    event.preventDefault();
    const data = new FormData(uploadForm);
    const image = data.get('reference_image');
    if (!(image instanceof File) || !image.size) return;
    if (image.size > 16 * 1024 * 1024) {{
        status.textContent = 'Reference images must be 16 MB or smaller.';
        return;
    }}
    const referenceImageData = await new Promise((resolve, reject) => {{
        const reader = new FileReader();
        reader.addEventListener('load', () => resolve(reader.result));
        reader.addEventListener('error', () => reject(new Error('Could not read the selected image.')));
        reader.readAsDataURL(image);
    }});
    submitAction({{action: 'add-reference-image', reference_id: data.get('reference_id'), reference_image_data: referenceImageData, aspect_ratio: data.get('aspect_ratio')}}, 'Adding reference image...');
}});
actionButtons.forEach(button => button.addEventListener('click', () => {{
    if (button.dataset.confirm === 'true' &&
            !confirm(`${{button.textContent}} may use paid generation APIs. Continue?`)) return;
    const payload = {{action: button.dataset.action, reference_id: button.dataset.referenceId}};
    if (button.dataset.action === 'generate-reference-motion') {{
        const manager = button.closest('.reference-motion-manager');
        payload.source_image = manager.querySelector('.reference-motion-source').value;
        payload.motion_prompt = manager.querySelector('.reference-motion-prompt').value;
    }} else if (button.dataset.action === 'generate-reference-version') {{
        const manager = button.closest('.reference-motion-manager');
        payload.image_prompt = manager.querySelector('.reference-image-prompt').value;
        payload.source_image = manager.querySelector('.reference-motion-source').value;
        payload.reference_images = [...manager.querySelector('.reference-image-refs').selectedOptions]
            .map((option) => option.value);
        payload.aspect_ratio = manager.querySelector('.reference-image-aspect').value;
    }} else if (button.dataset.action === 'save-reference-frame') {{
        const clip = button.closest('.reference-motion-clip');
        payload.motion_file = button.dataset.motionFile;
        payload.frame_timestamp = Number(clip.querySelector('input[type="range"]').value);
    }}
    submitAction(payload, button.textContent + '...');
}}));
document.querySelectorAll('.remove-button').forEach(button => {{
    if (button.disabled) button.dataset.blocked = 'true';
    button.addEventListener('click', () => {{
        const id = button.dataset.referenceId;
        if (!confirm(`Remove ${{id}} from the library? Existing media files will be retained.`)) return;
        submitAction({{action: 'remove-reference-image', reference_id: id}}, 'Removing reference definition...');
    }});
}});
monitorStudioJobs();
</script>"""
        page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Reference Library / {html.escape(str(project.get('title', 'Storyboard')))}</title>
<style>
:root {{ --ink:#edf6ff; --dim:#8eabc0; --line:#21415a; --cyan:#67d4e8; --danger:#ff9a92; }}
* {{ box-sizing:border-box; }} body {{ margin:0; color:var(--ink); background:#04111e; font:15px/1.5 Avenir Next, Avenir, sans-serif; }}
.studio-nav {{ position:sticky; top:0; z-index:20; border-bottom:1px solid var(--line); background:#04111ef2; backdrop-filter:blur(12px); }} .studio-nav-inner {{ display:flex; width:min(100% - 40px,1240px); min-height:54px; margin:auto; align-items:stretch; justify-content:space-between; gap:28px; }} .studio-home,.studio-nav-links a {{ display:flex; align-items:center; color:var(--ink); font-size:.74rem; font-weight:800; text-decoration:none; text-transform:uppercase; }} .studio-home {{ color:var(--cyan); }} .studio-nav-links {{ display:flex; align-items:stretch; gap:28px; }} .studio-nav-links a {{ border-bottom:2px solid transparent; }} .studio-nav-links a:hover,.studio-nav-links a:focus-visible,.studio-nav-links a[aria-current="page"] {{ color:var(--cyan); border-bottom-color:var(--cyan); }}
header, main, footer {{ width:min(100% - 40px, 1240px); margin:auto; }} header {{ display:flex; justify-content:space-between; align-items:end; gap:24px; padding:42px 0 24px; border-bottom:1px solid var(--line); }}
.eyebrow,.reference-id,label {{ color:var(--cyan); font-size:.72rem; font-weight:800; text-transform:uppercase; }} h1,h2 {{ margin:4px 0; font-family:Georgia,serif; font-weight:600; }} h1 {{ font-size:clamp(2rem,5vw,4.4rem); }} a {{ color:var(--cyan); text-decoration:none; }} main {{ display:grid; gap:34px; padding:34px 0; }}
.create-panel {{ display:grid; grid-template-columns:minmax(220px,.55fr) minmax(0,1.45fr); gap:28px; padding:24px; border:1px solid var(--line); background:#081d31; }} form {{ display:grid; grid-template-columns:1fr 160px; gap:14px; }} label {{ display:grid; gap:6px; }} label.wide {{ grid-column:1/-1; }} input,select,textarea {{ width:100%; min-height:42px; padding:9px 10px; color:var(--ink); background:#04111e; border:1px solid #315b7c; font:inherit; }} textarea {{ min-height:130px; resize:vertical; }}
button {{ justify-self:start; min-height:40px; padding:9px 14px; color:#04111e; background:var(--cyan); border:0; font-weight:800; cursor:pointer; }} button:disabled {{ cursor:not-allowed; opacity:.28; filter:grayscale(1); }} .remove-button {{ color:var(--danger); background:transparent; border:1px solid #6f3c42; }}
.library-grid {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); border-top:1px solid var(--line); border-left:1px solid var(--line); }} .reference-item {{ display:grid; grid-template-columns:180px minmax(0,1fr); min-width:0; border-right:1px solid var(--line); border-bottom:1px solid var(--line); background:#071a2c; }} .preview,.missing {{ aspect-ratio:1; background:#020914; }} .preview img {{ width:100%; height:100%; object-fit:cover; }} .missing {{ display:grid; place-items:center; color:var(--dim); }} .copy {{ display:grid; align-content:start; gap:8px; padding:20px; min-width:0; }} .copy p {{ margin:0; color:var(--dim); overflow-wrap:anywhere; }} .state {{ font-size:.74rem; }}
.reference-gallery {{ margin-top:16px; }} .section-head {{ display:flex; align-items:end; justify-content:space-between; gap:24px; margin-bottom:18px; }} .section-head p {{ max-width:620px; margin:0; color:var(--dim); }} .reference-list {{ border-top:1px solid var(--line); }} .reference-row {{ display:grid; grid-template-columns:minmax(220px,.7fr) minmax(320px,1fr); gap:20px 28px; padding:24px 0; border-bottom:1px solid var(--line); }} .reference-canonical {{ display:grid; gap:10px; align-content:start; }} .reference-canonical img,.reference-missing {{ width:100%; aspect-ratio:16/9; object-fit:contain; border:1px solid #315b7c; background:#020914; }} .reference-missing {{ display:grid; place-items:center; color:var(--dim); }} .reference-canonical>div {{ display:flex; justify-content:space-between; gap:12px; }} .reference-canonical span {{ color:var(--dim); font-size:.72rem; text-transform:uppercase; }} .reference-motion-manager {{ display:grid; gap:12px; align-content:start; }} .reference-motion-fields {{ display:grid; grid-template-columns:1fr 1fr; gap:10px; }} .reference-motion-fields label {{ display:grid; gap:5px; color:var(--dim); font-size:.7rem; text-transform:uppercase; }} .reference-motion-fields .wide {{ grid-column:1/-1; }} .reference-motion-fields select,.reference-motion-fields textarea {{ width:100%; min-height:38px; padding:8px; color:var(--ink); border:1px solid #315b7c; background:#04111e; font:inherit; }} .reference-motion-fields textarea {{ min-height:112px; resize:vertical; line-height:1.45; }} .reference-motion-clips {{ grid-column:1/-1; display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:18px; }} .reference-motion-clip {{ min-width:0; border-top:1px solid #18364e; padding-top:14px; }} .reference-motion-clip video {{ width:100%; aspect-ratio:16/9; background:#020914; }} .reference-motion-scrubber {{ display:grid; grid-template-columns:minmax(120px,1fr) 76px auto; gap:10px; align-items:center; margin-top:9px; }} .reference-motion-scrubber input {{ width:100%; accent-color:var(--cyan); }} .reference-motion-scrubber output {{ color:#bfd4e5; font:.72rem SFMono-Regular,Consolas,monospace; text-align:right; }} .reference-version-strip {{ grid-column:1/-1; display:flex; gap:8px; overflow-x:auto; }} .reference-version-strip img {{ width:112px; aspect-ratio:16/9; object-fit:cover; border:1px solid #315b7c; }}
.action-panel {{ position:sticky; top:12px; z-index:10; display:grid; gap:8px; padding:18px; border:1px solid #315b7c; border-left:3px solid var(--cyan); box-shadow:0 10px 28px #020914cc; background:#081d31; }} .action-panel.failed {{ border-color:#8b4549; border-left-color:var(--danger); }} .action-panel.failed strong {{ color:var(--danger); }} pre {{ max-height:180px; overflow:auto; white-space:pre-wrap; color:var(--dim); }} footer {{ padding:22px 0 36px; border-top:1px solid var(--line); color:var(--dim); }}
@media(max-width:800px) {{ header,.create-panel,.reference-row {{ grid-template-columns:1fr; align-items:start; }} header {{ flex-direction:column; }} .library-grid {{ grid-template-columns:1fr; }} }} @media(max-width:520px) {{ .studio-nav-inner {{ width:min(100% - 24px,1240px); gap:18px; overflow-x:auto; }} .studio-nav-links {{ gap:20px; }} .studio-home,.studio-nav-links a {{ flex:0 0 auto; }} header,main,footer {{ width:min(100% - 24px,1240px); }} form,.reference-item,.reference-motion-clips,.reference-motion-fields {{ grid-template-columns:1fr; }} .reference-motion-fields .wide {{ grid-column:auto; }} .reference-motion-scrubber {{ grid-template-columns:1fr auto; }} .reference-frame-save {{ grid-column:1/-1; }} .preview {{ aspect-ratio:16/9; }} .section-head {{ align-items:start; flex-direction:column; }} }}
</style></head><body>{_studio_navigation("references")}<header><div><div class="eyebrow">Studio / Reference management</div><h1>Reference library</h1></div><div><a href="../studio-operations.jsonl">Operation log</a></div></header>
<main>{controls}<aside class="action-panel" aria-live="polite"><strong id="action-status">Checking Studio action status...</strong><pre id="action-output" hidden></pre></aside><section><div class="eyebrow">Canonical anchors</div><h2>Current references</h2><div class="library-grid">{''.join(rows)}</div></section>{explorer}</main>
<footer>Removing a definition never deletes its prompt, canonical image, versions, or motion candidates.</footer>{script}</body></html>"""
        output = deck_dir / "references.html"
        output.write_text(page, encoding="utf-8")
        log(f"reference library page saved: {output}")
        return output


def create_studio_index(storyboard: dict, base: Path, deck_dir: Path,
                        shots: list[dict],
                        review_token: str | None = None,
                        page_name: str = "production") -> Path:
    project = storyboard.get("project", {})
    title = str(project.get("title", "Untitled storyboard"))
    logline = str(project.get("logline", ""))
    states = [(shot, _studio_shot_state(shot, base)) for shot in shots]
    shot_count = len(shots)
    image_count = sum(bool(state["image"]) for _, state in states)
    dialogue_ready = sum(int(state["dialogue_ready"]) for _, state in states)
    dialogue_total = sum(int(state["dialogue_total"]) for _, state in states)
    clip_count = sum(bool(state["clip"]) for _, state in states)
    layer_ready = sum(int(state["layers_ready"]) for _, state in states)
    layer_total = sum(int(state["layers_total"]) for _, state in states)
    mix_count = sum(bool(state["mix"]) for _, state in states)
    final_count = sum(bool(state["final"]) for _, state in states)
    completion = round(final_count * 100 / shot_count) if shot_count else 0
    storyboard_path = deck_dir.parent / "storyboard.json"
    try:
        storyboard_arg = storyboard_path.relative_to(base).as_posix()
    except ValueError:
        storyboard_arg = str(storyboard_path)
    command_root = f"python3 run_storyboard.py --storyboard {storyboard_arg}"

    def stage(number: str, name: str, detail: str, count: str,
              command: str, ready: bool, action: str | None = None,
              action_label: str = "Run action", confirm: bool = False) -> str:
        state = "ready" if ready else "active"
        state_label = "Complete" if ready else "Next action"
        action_button = ""
        if review_token is not None and action is not None:
            confirm_value = "true" if confirm else "false"
            action_button = (
                f'<button class="action-button" type="button" '
                f'data-action="{html.escape(action, quote=True)}" '
                f'data-confirm="{confirm_value}">{html.escape(action_label)}</button>'
            )
        return (
            f'<li class="stage {state}"><div class="stage-number">{number}</div>'
            f'<div class="stage-copy"><div class="stage-heading"><h3>{html.escape(name)}</h3>'
            f'<span>{state_label}</span></div><p>{html.escape(detail)}</p>'
            f'<strong>{html.escape(count)}</strong><code>{html.escape(command)}</code>'
            f'{action_button}</div></li>'
        )

    stages = "".join((
        stage("01", "Review the board", "Read the sequence, dialogue, and authored cues before spending generation time.",
              f"{shot_count} shots planned", f"{command_root} --validate-audio", True,
              "validate-audio", "Validate audio"),
        stage("02", "Build the visual anchors", "Generate reference sheets and the opening frame that defines each shot.",
              f"{image_count} of {shot_count} start frames ready", f"{command_root} --images-only",
              image_count == shot_count, "generate-images", "Generate frames", True),
        stage("03", "Produce dialogue", "Render character performances, then verify timing and voice continuity.",
              f"{dialogue_ready} of {dialogue_total} dialogue lines ready", f"{command_root} --voices-only",
              dialogue_ready == dialogue_total, "generate-dialogue", "Generate dialogue"),
        stage("04", "Render shot motion", "Turn approved start frames into silent raw clips before final sound assembly.",
              f"{clip_count} of {shot_count} raw clips ready", f"{command_root} --clips-only",
              clip_count == shot_count, "render-clips", "Render raw clips", True),
          stage("05", "Prepare ambience and Foley", "Source ambience, generate isolated Foley candidates, and promote only human-approved takes.",
              f"{layer_ready} of {layer_total} configured sound layers ready",
              "python3 generate_foley.py --help / python3 approve_foley.py --help",
              layer_total > 0 and layer_ready == layer_total),
          stage("06", "Build the soundtrack", "Place dialogue, ambience, and approved Foley into exact-duration shot mixes.",
              f"{mix_count} of {shot_count} shot mixes ready", f"{command_root} --audio-only",
              mix_count == shot_count, "build-mixes", "Build mixes"),
          stage("07", "Fine-tune and finish", "Review lip sync, timing, gain, space, and final picture shot by shot.",
              f"{final_count} of {shot_count} final clips ready", f"{command_root} --review-deck",
              final_count == shot_count, "build-finals", "Build final clips"),
    ))

    shot_cards = []
    for index, (shot, state) in enumerate(states, 1):
        image_value = shot.get("start_image", {}).get("output_file")
        if state["image"] and isinstance(image_value, str):
            image = (
                f'<img src="{deck_asset_url(base / image_value, deck_dir)}" '
                f'alt="Start frame for {html.escape(str(shot.get("title", shot["id"])))}">'
            )
        else:
            image = '<div class="frame-missing"><span>Start frame pending</span></div>'
        indicators = (
            ("Frame", bool(state["image"])),
            ("Dialogue", int(state["dialogue_ready"]) == int(state["dialogue_total"])),
            ("Raw clip", bool(state["clip"])),
            ("Sound", int(state["layers_total"]) > 0
             and int(state["layers_ready"]) == int(state["layers_total"])),
            ("Mix", bool(state["mix"])),
            ("Final", bool(state["final"])),
        )
        status_html = "".join(
            f'<span class="status {"ready" if ready else "pending"}">'
            f'<i></i>{html.escape(label)}</span>' for label, ready in indicators
        )
        shot_cards.append(
            f'<article class="shot-card" id="{html.escape(str(shot["id"]), quote=True)}">'
            f'<a class="shot-frame" href="{urllib.parse.quote(str(shot["id"]))}.html">{image}</a>'
            f'<div class="shot-body"><div class="shot-kicker">Shot {index:02d}</div>'
            f'<h3>{html.escape(str(shot.get("title", shot["id"])))}</h3>'
            f'<p>{html.escape(str(shot.get("synopsis", "")))}</p>'
            f'<div class="shot-status">{status_html}</div>'
            f'<a class="review-link" href="{urllib.parse.quote(str(shot["id"]))}.html">Open shot review <span>&#8594;</span></a>'
            '</div></article>'
        )

    storyboard_link = ""
    storyboard_doc = project.get("storyboard_doc")
    if isinstance(storyboard_doc, str) and (base / storyboard_doc).is_file():
        storyboard_link = (
            f'<a href="{deck_asset_url(base / storyboard_doc, deck_dir)}">Storyboard document</a>'
        )
    visual_asset_panel = _studio_visual_asset_panel(
        project, shots, base, deck_dir, review_token
    )
    reference_gallery = _studio_reference_summary(project, base, deck_dir)
    action_panel = ""
    action_script = REFERENCE_MOTION_CLIENT_SCRIPT
    if review_token is not None:
        action_panel = (
            '<aside class="action-panel" aria-live="polite">'
            '<div><strong id="action-title">Studio controls ready</strong>'
            '<span id="action-status">Choose an action from the production path.</span></div>'
            '<button id="action-refresh" type="button" hidden>Refresh status</button>'
            '<pre id="action-output" hidden></pre></aside>'
        )
        token_json = json.dumps(review_token)
        action_script += f"""<script>
const studioToken = {token_json};
const actionButtons = [...document.querySelectorAll('.action-button')];
const actionTitle = document.querySelector('#action-title');
const actionStatus = document.querySelector('#action-status');
const actionOutput = document.querySelector('#action-output');
const refreshButton = document.querySelector('#action-refresh');
let pollTimer;

async function readReviewJson(response) {{
    const body = await response.text();
    try {{
        return JSON.parse(body);
    }} catch (error) {{
        const kind = body.trimStart().startsWith('<') ? 'HTML' : 'non-JSON data';
        throw new Error(
            `Review server returned ${{kind}} (HTTP ${{response.status}}). ` +
            'Reload this page from the active review-server URL.'
        );
    }}
}}

function presentJob(job) {{
    const running = job.status === 'running';
    actionButtons.forEach((button) => {{ button.disabled = running; }});
    if (job.status === 'idle') return;
    actionTitle.textContent = job.action.replaceAll('-', ' ');
    actionStatus.textContent = running ? 'Running. This page can remain open.' :
        job.status === 'succeeded' ? 'Completed successfully.' : 'Action failed.';
    if (job.output) {{
        actionOutput.hidden = false;
        actionOutput.textContent = job.output;
    }}
    refreshButton.hidden = job.status !== 'succeeded';
}}

async function fetchStatus() {{
    const response = await fetch('/api/actions/current', {{
        headers: {{'X-Review-Token': studioToken}},
    }});
    const job = await readReviewJson(response);
    if (!response.ok) throw new Error(job.error || `HTTP ${{response.status}}`);
    presentJob(job);
    if (job.status === 'running') pollTimer = setTimeout(fetchStatus, 1000);
}}

actionButtons.forEach((button) => button.addEventListener('click', async () => {{
    if (button.dataset.confirm === 'true' &&
            !confirm(`${{button.textContent}} may use paid generation APIs. Continue?`)) return;
    clearTimeout(pollTimer);
    actionButtons.forEach((item) => {{ item.disabled = true; }});
    actionTitle.textContent = button.textContent;
    actionStatus.textContent = 'Starting...';
    actionOutput.hidden = true;
    try {{
        const payload = {{action: button.dataset.action}};
        if (button.dataset.assetId) payload.asset_id = button.dataset.assetId;
        if (button.dataset.referenceId) payload.reference_id = button.dataset.referenceId;
        if (button.dataset.candidateFile) payload.candidate_file = button.dataset.candidateFile;
        if (button.dataset.reviewerFor) {{
            payload.reviewer = document.getElementById(button.dataset.reviewerFor).value;
        }}
        if (button.dataset.action === 'generate-reference-motion') {{
            const manager = button.closest('.reference-motion-manager');
            payload.source_image = manager.querySelector('.reference-motion-source').value;
            payload.motion_prompt = manager.querySelector('.reference-motion-prompt').value;
        }}
        if (button.dataset.action === 'generate-reference-version') {{
            const manager = button.closest('.reference-motion-manager');
            payload.image_prompt = manager.querySelector('.reference-image-prompt').value;
            payload.source_image = manager.querySelector('.reference-motion-source').value;
            payload.reference_images = [...manager.querySelector('.reference-image-refs').selectedOptions]
                .map((option) => option.value);
            payload.aspect_ratio = manager.querySelector('.reference-image-aspect').value;
        }}
        if (button.dataset.action === 'save-reference-frame') {{
            const clip = button.closest('.reference-motion-clip');
            payload.motion_file = button.dataset.motionFile;
            payload.frame_timestamp = Number(clip.querySelector('input[type="range"]').value);
        }}
        if (button.dataset.action === 'update-visual-asset') {{
            const editor = button.closest('.visual-asset-summary');
            const lines = (selector) => editor.querySelector(selector).value
                .split('\\n').map((value) => value.trim()).filter(Boolean);
            payload.asset_patch = {{
                type: editor.querySelector('.asset-edit-type').value,
                name: editor.querySelector('.asset-edit-name').value,
                description: editor.querySelector('.asset-edit-description').value,
                constraints: lines('.asset-edit-constraints'),
                motion_constraints: lines('.asset-edit-motion'),
                bindings: [...editor.querySelectorAll('.asset-binding-edit')].map((row) => ({{
                    shot_id: row.dataset.shotId,
                    visibility: row.querySelector('.asset-binding-visibility').value,
                    shot_notes: row.querySelector('.asset-binding-notes').value,
                }})),
            }};
        }}
        const response = await fetch('/api/actions', {{
            method: 'POST',
            headers: {{'Content-Type': 'application/json', 'X-Review-Token': studioToken}},
            body: JSON.stringify(payload),
        }});
        const job = await readReviewJson(response);
        if (!response.ok) throw new Error(job.error || `HTTP ${{response.status}}`);
        presentJob(job);
        pollTimer = setTimeout(fetchStatus, 500);
    }} catch (error) {{
        actionTitle.textContent = 'Action could not start';
        actionStatus.textContent = error.message;
        actionButtons.forEach((item) => {{ item.disabled = false; }});
    }}
}}));
refreshButton.addEventListener('click', () => location.reload());
fetchStatus().catch((error) => {{ actionStatus.textContent = error.message; }});
</script>"""
    shot_floor = page_name == "shots"
    main_content = (
        '<section aria-labelledby="shots-title"><div class="section-head">'
        '<h2 id="shots-title">Shot floor</h2><p>Open any shot to inspect its frame, '
        'prompt, dialogue, sound layers, lip sync, and final render.</p></div>'
        f'<div class="shots">{"".join(shot_cards)}</div></section>'
        if shot_floor else
        '<section aria-labelledby="workflow-title"><div class="section-head">'
        '<h2 id="workflow-title">Production path</h2><p>Move from the approved storyboard '
        'through picture, performance, sound, and final shot review. Each stage reflects '
        'files currently available in the project.</p></div>'
        f'<ol class="workflow">{stages}</ol></section>{action_panel}'
        f'{reference_gallery}{visual_asset_panel}'
    )
    active_page = "shots" if shot_floor else "production"
    page_title = f"Shot Floor / {title}" if shot_floor else f"{title} - Production Studio"
    page_eyebrow = "Shot floor" if shot_floor else "Production studio"
    page = f"""<!doctype html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{html.escape(page_title)}</title>
    <style>
        :root {{ color-scheme: dark; font-family: "Avenir Next", Avenir, sans-serif; --ink: #e8f1ff; --dim: #84a8c3; --line: #244664; --cyan: #61d0e6; --gold: #d6a84b; --green: #70d49b; }}
        * {{ box-sizing: border-box; }}
        body {{ margin: 0; min-height: 100vh; color: var(--ink); background: #061426; background-image: linear-gradient(135deg, #0b2744 0%, #061426 58%, #020914 100%); }}
        a {{ color: inherit; }}
        .studio-nav {{ position: sticky; top: 0; z-index: 20; border-bottom: 1px solid var(--line); background: #04111ef2; backdrop-filter: blur(12px); }}
        .studio-nav-inner {{ display: flex; width: min(1460px, calc(100% - 48px)); min-height: 54px; margin-inline: auto; align-items: stretch; justify-content: space-between; gap: 28px; }}
        .studio-home, .studio-nav-links a {{ display: flex; align-items: center; color: var(--ink); font-size: .74rem; font-weight: 800; text-decoration: none; text-transform: uppercase; }} .studio-home {{ color: var(--cyan); }}
        .studio-nav-links {{ display: flex; align-items: stretch; gap: 28px; }} .studio-nav-links a {{ border-bottom: 2px solid transparent; }} .studio-nav-links a:hover, .studio-nav-links a:focus-visible, .studio-nav-links a[aria-current="page"] {{ color: var(--cyan); border-bottom-color: var(--cyan); }}
        header, main, footer {{ width: min(1460px, calc(100% - 48px)); margin-inline: auto; }}
        header {{ display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 36px; align-items: end; min-height: 250px; padding: 52px 0 34px; border-bottom: 1px solid var(--line); }}
        .eyebrow, .shot-kicker {{ color: var(--cyan); font-size: 0.72rem; font-weight: 800; text-transform: uppercase; }}
        h1 {{ max-width: 980px; margin: 10px 0 14px; font: 600 clamp(2.4rem, 6vw, 5.5rem)/0.98 Georgia, serif; }}
        .logline {{ max-width: 900px; margin: 0; color: #bfd4e5; font: 1.04rem/1.62 Georgia, serif; }}
        .completion {{ width: 180px; border-left: 1px solid var(--line); padding-left: 28px; }}
        .completion strong {{ display: block; color: var(--cyan); font: 600 3.2rem/1 Georgia, serif; }}
        .completion span {{ display: block; margin-top: 8px; color: var(--dim); font-size: 0.78rem; text-transform: uppercase; }}
        main {{ padding: 38px 0 72px; }}
        .section-head {{ display: flex; align-items: end; justify-content: space-between; gap: 24px; margin-bottom: 18px; }}
        h2 {{ margin: 0; font: 600 1.7rem Georgia, serif; }}
        .section-head p {{ max-width: 620px; margin: 0; color: var(--dim); line-height: 1.5; }}
        .workflow {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); margin: 0 0 58px; padding: 0; border-top: 1px solid var(--line); border-left: 1px solid var(--line); list-style: none; }}
        .stage {{ display: grid; grid-template-columns: 44px 1fr; min-height: 230px; padding: 22px; border-right: 1px solid var(--line); border-bottom: 1px solid var(--line); background: #081d31cc; }}
        .stage-number {{ color: #557893; font: 0.76rem "SFMono-Regular", Consolas, monospace; }}
        .stage-heading {{ display: flex; justify-content: space-between; gap: 12px; align-items: start; }}
        .stage h3 {{ margin: 0; font: 600 1.08rem Georgia, serif; }}
        .stage-heading span {{ color: var(--gold); font-size: 0.68rem; font-weight: 800; text-transform: uppercase; }}
        .stage.ready .stage-heading span {{ color: var(--green); }}
        .stage p {{ min-height: 64px; margin: 14px 0; color: #9dbbd0; font-size: 0.85rem; line-height: 1.5; }}
        .stage strong {{ display: block; color: #d8e9f6; font-size: 0.78rem; }}
        code {{ display: block; margin-top: 14px; overflow-wrap: anywhere; color: #79cfe2; font: 0.69rem/1.5 "SFMono-Regular", Consolas, monospace; }}
        .action-button, #action-refresh {{ min-height: 38px; margin-top: 14px; padding: 8px 12px; color: #04111e; font-weight: 800; background: var(--cyan); border: 0; cursor: pointer; }}
        .action-button:disabled {{ cursor: wait; opacity: 0.5; }}
        .action-panel {{ display: flex; align-items: center; justify-content: space-between; gap: 18px; margin: 0 0 42px; padding: 14px 18px; border: 1px solid #315b7c; background: #04111e; }}
        .action-panel div {{ display: grid; gap: 4px; }} .action-panel strong {{ color: var(--cyan); text-transform: capitalize; }}
        .action-panel span {{ color: var(--dim); font-size: 0.8rem; }}
        .action-panel pre {{ max-width: 52%; max-height: 120px; margin: 0; padding: 8px 12px; overflow: auto; color: #bcd4e5; background: #020914; font: 0.68rem/1.4 "SFMono-Regular", Consolas, monospace; white-space: pre-wrap; }}
        #action-refresh {{ margin: 0; }}
        .budget-desk {{ margin: 0 0 58px; padding: 24px 0; border-top: 1px solid var(--line); border-bottom: 1px solid var(--line); }}
        .budget-desk .section-head {{ align-items: center; }} .budget-desk .eyebrow {{ margin-bottom: 7px; }}
        .document-link {{ color: var(--cyan); font-size: 0.76rem; font-weight: 800; text-decoration: none; text-transform: uppercase; }}
        .budget-grid {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); border-top: 1px solid var(--line); border-left: 1px solid var(--line); }}
        .budget-grid > div {{ min-height: 116px; padding: 20px; border-right: 1px solid var(--line); border-bottom: 1px solid var(--line); background: #081d31; }}
        .budget-grid span {{ display: block; color: var(--dim); font-size: 0.7rem; text-transform: uppercase; }}
        .budget-grid strong {{ display: block; margin-top: 13px; color: #e8f1ff; font: 600 1.25rem/1.25 Georgia, serif; }}
        .budget-note {{ margin: 13px 0 0; color: #7897ae; font-size: 0.72rem; line-height: 1.5; }}
        .budget-note code {{ display: inline; margin: 0; }}
        .visual-assets-overview {{ margin: 0 0 58px; }}
        .reference-hub {{ display: grid; grid-template-columns: minmax(240px, 1fr) auto auto; gap: 28px; align-items: center; margin: 0 0 58px; padding: 22px 24px; border: 1px solid var(--line); background: #081d31; }}
        .reference-hub p {{ max-width: 580px; margin: 7px 0 0; color: var(--dim); }}
        .reference-hub-stats {{ display: flex; gap: 24px; }}
        .reference-hub-stats span {{ color: var(--dim); font-size: .72rem; text-transform: uppercase; }}
        .reference-hub-stats strong {{ display: block; color: var(--ink); font: 600 1.2rem Georgia, serif; }}
        .reference-hub .review-link {{ min-width: 180px; margin: 0; }}
        .reference-gallery {{ margin: 0 0 58px; }}
        .reference-list {{ border-top: 1px solid var(--line); }}
        .reference-row {{ display: grid; grid-template-columns: minmax(220px, .7fr) minmax(320px, 1fr); gap: 20px 28px; padding: 24px 0; border-bottom: 1px solid var(--line); }}
        .reference-canonical {{ display: grid; gap: 10px; align-content: start; }}
        .reference-canonical img, .reference-missing {{ width: 100%; aspect-ratio: 16 / 9; object-fit: contain; border: 1px solid #315b7c; background: #020914; }}
        .reference-missing {{ display: grid; place-items: center; color: var(--dim); }}
        .reference-canonical > div {{ display: flex; justify-content: space-between; gap: 12px; }}
        .reference-canonical span {{ color: var(--dim); font-size: .72rem; text-transform: uppercase; }}
        .reference-motion-manager {{ display: grid; gap: 12px; align-content: start; }}
        .reference-motion-fields {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }}
        .reference-motion-fields label {{ display: grid; gap: 5px; color: var(--dim); font-size: .7rem; text-transform: uppercase; }}
        .reference-motion-fields .wide {{ grid-column: 1 / -1; }}
        .reference-motion-fields select, .reference-motion-fields textarea {{ width: 100%; min-height: 38px; padding: 8px; color: var(--ink); border: 1px solid #315b7c; background: #04111e; font: inherit; }}
        .reference-motion-fields textarea {{ min-height: 112px; resize: vertical; line-height: 1.45; }}
        .reference-motion-generate {{ justify-self: start; }}
        .reference-motion-clips {{ grid-column: 1 / -1; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px; }}
        .reference-motion-clip {{ min-width: 0; border-top: 1px solid #18364e; padding-top: 14px; }}
        .reference-motion-clip video {{ width: 100%; aspect-ratio: 16 / 9; background: #020914; }}
        .reference-motion-scrubber {{ display: grid; grid-template-columns: minmax(120px, 1fr) 76px auto; gap: 10px; align-items: center; margin-top: 9px; }}
        .reference-motion-scrubber input {{ width: 100%; accent-color: var(--cyan); }}
        .reference-motion-scrubber output {{ color: #bfd4e5; font: .72rem "SFMono-Regular", Consolas, monospace; text-align: right; }}
        .reference-version-strip {{ grid-column: 1 / -1; display: flex; gap: 8px; overflow-x: auto; }}
        .reference-version-strip img {{ width: 112px; aspect-ratio: 16 / 9; object-fit: cover; border: 1px solid #315b7c; }}
        .visual-asset-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); border-top: 1px solid var(--line); border-left: 1px solid var(--line); }}
        .visual-asset-summary {{ display: grid; gap: 8px; min-height: 112px; padding: 20px; border-right: 1px solid var(--line); border-bottom: 1px solid var(--line); background: #081d31; }}
        .visual-asset-summary > span {{ color: var(--dim); font-size: 0.72rem; text-transform: uppercase; }}
        .asset-readiness.ready {{ color: var(--green); }} .asset-readiness.attention {{ color: var(--gold); }}
        .asset-reference-list {{ display: grid; gap: 16px; margin-top: 8px; padding-top: 14px; border-top: 1px solid #18364e; }}
        .asset-reference-manager, .asset-candidates {{ display: grid; gap: 12px; }}
        .asset-canonical {{ display: grid; grid-template-columns: 72px minmax(0, 1fr); gap: 12px; align-items: start; }}
        .asset-canonical img, .asset-candidate img {{ width: 100%; aspect-ratio: 1; object-fit: cover; background: #020914; }}
        .asset-canonical > div {{ display: grid; gap: 5px; min-width: 0; }} .asset-canonical span {{ color: var(--dim); font-size: 0.7rem; text-transform: uppercase; }}
        .asset-candidate {{ display: grid; grid-template-columns: 72px minmax(0, 1fr); gap: 8px 12px; align-items: center; padding-top: 12px; border-top: 1px solid #18364e; }}
        .asset-candidate img {{ grid-row: 1 / span 4; }} .asset-candidate code {{ margin: 0; }}
        .asset-candidate label {{ color: var(--dim); font-size: 0.7rem; text-transform: uppercase; }}
        .asset-reviewer {{ width: 100%; min-height: 34px; padding: 6px 8px; color: var(--ink); border: 1px solid #315b7c; background: #04111e; }}
        .asset-action-button {{ justify-self: start; margin-top: 4px; }}
        .asset-editor {{ margin-top: 8px; padding-top: 12px; border-top: 1px solid #18364e; }}
        .asset-editor summary {{ color: var(--cyan); cursor: pointer; font-size: 0.76rem; font-weight: 800; text-transform: uppercase; }}
        .asset-edit-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-top: 14px; }}
        .asset-edit-grid label {{ display: grid; gap: 5px; color: var(--dim); font-size: 0.7rem; text-transform: uppercase; }}
        .asset-edit-grid .wide {{ grid-column: 1 / -1; }}
        .asset-edit-grid input, .asset-edit-grid select, .asset-edit-grid textarea {{ width: 100%; min-height: 36px; padding: 7px 8px; color: var(--ink); border: 1px solid #315b7c; background: #04111e; font: inherit; }}
        .asset-edit-grid textarea {{ min-height: 72px; resize: vertical; }}
        .asset-binding-list {{ display: grid; gap: 8px; }}
        .asset-binding-edit {{ display: grid; grid-template-columns: 80px 110px minmax(0, 1fr); gap: 8px; align-items: center; }}
        .shots {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 18px; }}
        .shot-card {{ min-width: 0; border: 1px solid var(--line); background: #081d31; }}
        .shot-frame {{ display: block; aspect-ratio: 16 / 9; overflow: hidden; background: #020914; }}
        .shot-frame img {{ width: 100%; height: 100%; object-fit: cover; transition: transform 240ms ease; }}
        .shot-frame:hover img {{ transform: scale(1.025); }}
        .frame-missing {{ display: grid; width: 100%; height: 100%; place-items: center; background-image: linear-gradient(135deg, transparent 49.7%, #17354d 50%, transparent 50.3%); }}
        .frame-missing span {{ color: #66869e; font-size: 0.76rem; text-transform: uppercase; }}
        .shot-body {{ padding: 18px; }}
        .shot-card h3 {{ margin: 6px 0 9px; font: 600 1.35rem Georgia, serif; }}
        .shot-card p {{ min-height: 62px; margin: 0 0 16px; color: #9dbbd0; font-size: 0.82rem; line-height: 1.5; }}
        .shot-status {{ display: flex; flex-wrap: wrap; gap: 7px 12px; padding-top: 13px; border-top: 1px solid #18364e; }}
        .status {{ display: inline-flex; align-items: center; gap: 6px; color: #6f8da4; font-size: 0.69rem; }}
        .status i {{ width: 7px; height: 7px; border-radius: 50%; background: #486276; }}
        .status.ready {{ color: #a8d9bd; }} .status.ready i {{ background: var(--green); }}
        .review-link {{ display: flex; justify-content: space-between; margin-top: 18px; color: var(--cyan); font-size: 0.78rem; font-weight: 800; text-decoration: none; text-transform: uppercase; }}
        footer {{ display: flex; justify-content: space-between; gap: 20px; padding: 22px 0 34px; color: var(--dim); border-top: 1px solid var(--line); font-size: 0.76rem; }}
        footer a {{ color: var(--cyan); text-decoration: none; }}
        @media (max-width: 1000px) {{ .workflow, .shots, .budget-grid, .visual-asset-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} .reference-row {{ grid-template-columns: 1fr; }} .reference-hub {{ grid-template-columns: 1fr auto; }} .reference-hub-stats {{ grid-row: 2; }} }}
        @media (max-width: 680px) {{ .studio-nav-inner {{ width: min(100% - 28px, 1460px); gap: 18px; overflow-x: auto; }} .studio-nav-links {{ gap: 20px; }} .studio-home, .studio-nav-links a {{ flex: 0 0 auto; }} header {{ grid-template-columns: 1fr; min-height: 0; padding-top: 34px; }} .completion {{ width: auto; border-left: 0; border-top: 1px solid var(--line); padding: 20px 0 0; }} .workflow, .shots, .budget-grid, .visual-asset-grid, .reference-motion-clips, .reference-hub {{ grid-template-columns: 1fr; }} .reference-hub-stats {{ grid-row: auto; flex-wrap: wrap; }} .reference-motion-fields {{ grid-template-columns: 1fr; }} .reference-motion-fields .wide {{ grid-column: auto; }} .reference-motion-scrubber {{ grid-template-columns: 1fr auto; }} .reference-frame-save {{ grid-column: 1 / -1; }} .section-head, footer, .action-panel {{ align-items: start; flex-direction: column; }} .action-panel pre {{ max-width: 100%; width: 100%; }} header, main, footer {{ width: min(100% - 28px, 1460px); }} }}
    </style>
</head>
<body>
    {_studio_navigation(active_page)}
    <header>
        <div><div class="eyebrow">{page_eyebrow} / {shot_count} shots</div><h1>{html.escape(title)}</h1><p class="logline">{html.escape(logline)}</p></div>
        <div class="completion"><strong>{completion}%</strong><span>Final clips ready<br>{final_count} of {shot_count}</span></div>
    </header>
    <main>
        {main_content}
    </main>
    <footer><span>Generated from storyboard.json / refresh with --create-deck</span><span>{storyboard_link} / <a href="../studio-operations.jsonl">Operation log</a></span></footer>
    {"" if shot_floor else action_script}
</body>
</html>
"""
    output = deck_dir / ("shots.html" if shot_floor else "index.html")
    output.write_text(page, encoding="utf-8")
    log(f"studio page saved: {output}")
    return output


def play_storyboard(storyboard: dict, base: Path,
                    selected: set[str] | None) -> None:
    """Table read-through: print the storyboard shot by shot — synopsis,
    dialogue (`Says:` lines) and audio cues pulled from each shot's video
    prompt file — so the film can be read through and reviewed. Nothing is
    generated; no API key is needed. Honors --shots for partial playbacks."""
    shots = [shot for shot in storyboard["shots"]
             if not selected or shot["id"] in selected]
    if not shots:
        die("no shots matched --shots for --play")

    project = storyboard.get("project", {})
    total_duration = sum((shot["video"].get("duration") or 0)
                         for shot in shots)
    rule = "=" * 72
    print(rule)
    print(f"  {project.get('title', 'Untitled storyboard')}")
    print(f"  read-through: {len(shots)} shot(s), {total_duration} s total")
    print(rule)

    for index, shot in enumerate(shots, 1):
        video_cfg = shot["video"]
        duration = video_cfg.get("duration")
        prompt = read_prompt_file(base / video_cfg["prompt_file"])
        says = [line.strip() for line in prompt.splitlines()
                if line.strip().startswith("Says:")]
        audio = [line.strip() for line in prompt.splitlines()
                 if line.strip().startswith(("Audio:", "SFX:"))]
        ends = [line.strip() for line in prompt.splitlines()
                if line.strip().startswith("Ends on")]

        print()
        label = f"{index:02d}/{len(shots)}  {shot['id']} · {shot['title']}"
        if duration:
            label += f"  ({duration} s)"
        print(label)
        if shot.get("synopsis"):
            print(textwrap.fill(shot["synopsis"], width=72,
                                initial_indent="  ",
                                subsequent_indent="  "))
        print()
        if says:
            for line in says:
                print(textwrap.fill(line, width=72,
                                    initial_indent="  >> ",
                                    subsequent_indent="     "))
        else:
            print("  >> (no dialogue — action / ambience only)")
        for line in audio:
            print(textwrap.fill(line, width=72,
                                initial_indent="  ~~ ",
                                subsequent_indent="     "))
        if ends:
            print(textwrap.fill(ends[0], width=72,
                                initial_indent="  -> ",
                                subsequent_indent="     "))

    print()
    print(rule)
    print("  End of read-through.")
    print(rule)


def create_deck(storyboard: dict, base: Path, deck_dir: Path,
                selected: set[str] | None,
                review_token: str | None = None) -> None:
        """Create one navigable HTML page per shot using its start image and
    video prompt, plus a production index. Honors --shots."""
        shots = [shot for shot in storyboard["shots"]
                         if not selected or shot["id"] in selected]
        if not shots:
                die("no shots matched --shots for --create-deck")

        deck_dir.mkdir(parents=True, exist_ok=True)
        project_title = storyboard.get("project", {}).get(
                "title", "Untitled storyboard")
        project = storyboard.get("project", {})

        studio_page = create_studio_index(
            storyboard, base, deck_dir, shots, review_token)
        create_studio_index(
            storyboard, base, deck_dir, shots, review_token, page_name="shots")
        create_reference_library_page(
            storyboard, base, deck_dir, review_token)
        create_studio_bom_page(storyboard, base, deck_dir)

        all_shots = storyboard["shots"]
        previous_by_id = {
            shot["id"]: all_shots[index - 1] if index > 0 else None
            for index, shot in enumerate(all_shots)
        }

        for index, shot in enumerate(shots):
                image_path = base / shot["start_image"]["output_file"]

                video_cfg = shot["video"]
                prompt = read_prompt_file(base / video_cfg["prompt_file"])
                image_media = (
                        f'<figure><img src="{deck_asset_url(image_path, deck_dir)}" '
                        f'alt="Start frame for {html.escape(shot["title"])}"></figure>'
                        if image_path.is_file()
                        else '<div class="missing-frame"><span>Start frame pending</span></div>'
                )
                previous_href = (urllib.parse.quote(f"{shots[index - 1]['id']}.html")
                                                 if index > 0 else None)
                next_href = (urllib.parse.quote(f"{shots[index + 1]['id']}.html")
                                         if index + 1 < len(shots) else None)
                previous_link = (
                        f'<a href="{previous_href}" rel="prev">&#8592; Previous</a>'
                        if previous_href else '<span aria-disabled="true">&#8592; Previous</span>'
                )
                next_link = (
                        f'<a href="{next_href}" rel="next">Next &#8594;</a>'
                        if next_href else '<span aria-disabled="true">Next &#8594;</span>'
                )
                duration = video_cfg.get("duration")
                metadata = [f"Shot {index + 1} of {len(shots)}"]
                if duration is not None:
                        metadata.append(f"{duration} seconds")
                if video_cfg.get("model"):
                        metadata.append(str(video_cfg["model"]))
                audio_section = deck_audio_section(
                    storyboard, shot, base, deck_dir, review_token)
                shot_actions = deck_shot_actions(
                    shot, _studio_shot_state(shot, base),
                    previous_by_id.get(shot["id"]), review_token,
                    base, deck_dir)
                review_script = deck_review_script(shot["id"], review_token)
                visual_assets = _deck_visual_assets(
                    shot, project, base, deck_dir)
                video_references = _deck_video_references(
                    shot, project, base, deck_dir)

                page = f"""<!doctype html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{html.escape(shot['id'])} - {html.escape(shot['title'])}</title>
    <style>
        :root {{ color-scheme: dark; font-family: "Avenir Next", Avenir, sans-serif; }}
        * {{ box-sizing: border-box; }}
        body {{
            margin: 0; min-height: 100vh; color: #e8f1ff; background: #061426;
            background-image: linear-gradient(135deg, #0b2744 0%, #061426 58%, #020914 100%);
        }}
        header, main {{ width: min(1500px, calc(100% - 40px)); margin-inline: auto; }}
        header {{
            min-height: 92px; display: flex; align-items: center;
            justify-content: space-between; gap: 24px; border-bottom: 1px solid #244664;
        }}
        .project {{ color: #84b8df; font-size: 0.78rem; font-weight: 700; text-transform: uppercase; }}
        nav {{ display: flex; gap: 10px; }}
        nav a, nav span {{
            min-width: 112px; padding: 10px 14px; border: 1px solid #315b7c;
            color: #d9edff; text-align: center; text-decoration: none; background: #0c2942;
        }}
        nav a:hover, nav a:focus-visible {{ border-color: #62b5e5; background: #123956; }}
        nav span {{ color: #58758d; border-color: #1d3448; background: transparent; }}
        main {{ display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(320px, 0.65fr); gap: 32px; padding-block: 32px; }}
        .media-column {{ min-width: 0; }}
        figure {{ margin: 0; }}
        img {{
            display: block; width: 100%; max-height: calc(100vh - 156px); object-fit: contain;
            border: 1px solid #315b7c; background: #020914; box-shadow: 0 24px 70px #0009;
        }}
        .missing-frame {{ display: grid; min-height: min(70vh, 720px); place-items: center; color: #66869e; border: 1px solid #315b7c; background: #020914; text-transform: uppercase; }}
        article {{ padding: 6px 0 48px; }}
        .shot-id {{ color: #57c4df; font-size: 0.78rem; font-weight: 800; text-transform: uppercase; }}
        h1 {{ margin: 8px 0 10px; font: 600 clamp(2rem, 5vw, 4.5rem)/1.02 Georgia, serif; }}
        .meta {{ margin: 0 0 28px; color: #7fa5c1; font-size: 0.84rem; }}
        .synopsis {{ color: #c9dded; font: 1.08rem/1.65 Georgia, serif; }}
        h2 {{ margin: 34px 0 12px; color: #84b8df; font-size: 0.78rem; text-transform: uppercase; }}
        pre {{
            margin: 0; padding: 20px; overflow-wrap: anywhere; white-space: pre-wrap;
            color: #dcecff; background: #081d31; border-left: 3px solid #43a7ce;
            font: 0.92rem/1.65 "SFMono-Regular", Consolas, monospace;
        }}
        .video-description-editor {{ display: grid; gap: 10px; }}
        .video-description-editor textarea {{ width: 100%; min-height: 280px; padding: 18px; resize: vertical; color: #dcecff; background: #081d31; border: 1px solid #315b7c; border-left: 3px solid #43a7ce; font: 0.92rem/1.65 "SFMono-Regular", Consolas, monospace; }}
        .video-description-actions {{ display: flex; align-items: center; gap: 12px; }}
        #save-video-description {{ min-height: 38px; padding: 8px 12px; color: #04111e; font-weight: 800; background: #69d0e6; border: 0; cursor: pointer; }}
        #save-video-description:disabled {{ cursor: wait; opacity: .55; }} #video-description-status {{ color: #7fa5c1; font-size: .78rem; }}
        .audio-review ul {{ display: grid; gap: 12px; margin: 0; padding: 0; list-style: none; }}
        .dialogue-line, .audio-layer {{ padding: 14px 16px; border-left: 3px solid #43a7ce; background: #081d31; }}
        .audio-layer {{ border-left-color: #d6a84b; }}
        .dialogue-line p {{ margin: 8px 0; color: #e8f1ff; font: 1rem/1.5 Georgia, serif; }}
        .line-meta, .media-status {{ display: flex; flex-wrap: wrap; gap: 8px 16px; color: #84b8df; font-size: 0.78rem; }}
        .asset-status {{ color: #7fa5c1; font-size: 0.78rem; }}
        .visual-assets > ul {{ display: grid; gap: 12px; margin: 0; padding: 0; list-style: none; }}
        .visual-asset {{ padding: 16px; border-left: 3px solid #d6a84b; background: #081d31; }}
        .visual-asset-heading {{ display: flex; justify-content: space-between; gap: 16px; }}
        .visual-asset-heading div {{ display: grid; gap: 5px; }}
        .visual-asset-heading span, .asset-visibility {{ color: #84b8df; font-size: 0.72rem; text-transform: uppercase; }}
        .visual-asset p {{ margin: 12px 0; color: #c9dded; font-size: 0.86rem; line-height: 1.5; }}
        .asset-constraints {{ margin: 12px 0; padding-left: 20px; color: #9bbbd1; font-size: 0.8rem; line-height: 1.5; }}
        .asset-references {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin-top: 14px; }}
        .asset-reference {{ display: grid; gap: 6px; color: #84b8df; font-size: 0.72rem; }}
        .asset-reference img, .asset-reference-missing {{ width: 100%; aspect-ratio: 4 / 3; object-fit: contain; border: 1px solid #315b7c; background: #020914; box-shadow: none; }}
        .asset-reference-missing {{ display: grid; place-items: center; color: #66869e; text-transform: uppercase; }}
        .asset-readiness {{ color: #d6a84b; font-size: 0.7rem; text-transform: uppercase; }} .asset-readiness.ready {{ color: #70d49b; }} .asset-readiness.invalid {{ color: #ff9a92; }}
        .media-status {{ margin: 14px 0 10px; padding-top: 12px; border-top: 1px solid #244664; }}
        audio {{ width: 100%; height: 34px; margin-top: 10px; }}
        video {{ display: block; width: 100%; margin-top: 16px; background: #020914; border: 1px solid #315b7c; }}
        .clip-review h3 {{ margin: 18px 0 0; color: #84b8df; font-size: 0.78rem; text-transform: uppercase; }}
        .raw-video-mute {{ display: inline-flex; align-items: center; gap: 8px; margin-top: 14px; color: #c9dded; font-size: 0.82rem; }}
        .raw-video-mute input {{ width: 16px; height: 16px; margin: 0; accent-color: #57c4df; }}
        .layer-controls {{ display: grid; grid-template-columns: minmax(180px, 1fr) 120px 120px; gap: 12px; margin-top: 12px; }}
        .layer-controls label {{ color: #9bbbd1; font-size: 0.72rem; text-transform: uppercase; }}
        .unit {{ color: #58758d; text-transform: none; }}
        .layer-controls input {{ width: 100%; min-height: 34px; margin-top: 5px; color: #e8f1ff; background: #061426; border: 1px solid #315b7c; }}
        .gain-control {{ display: grid; grid-template-columns: 1fr 72px; gap: 8px; }}
        .gain-slider {{ accent-color: #57c4df; }}
        .acoustic-controls {{ grid-column: 1 / -1; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 16px; padding-top: 4px; }}
        .acoustic-control {{ display: grid; grid-template-columns: auto minmax(80px, 1fr) auto 34px; align-items: center; gap: 7px; margin-top: 5px; }}
        .acoustic-control span {{ color: #58758d; font-size: 0.66rem; text-transform: none; }}
        .acoustic-control output {{ color: #d9eafa; font: 0.75rem "SFMono-Regular", Consolas, monospace; text-align: right; }}
        .acoustic-slider {{ min-height: 24px !important; margin: 0 !important; accent-color: #d6a84b; }}
        .render-actions {{ display: flex; align-items: center; gap: 14px; margin-top: 14px; }}
        #render-mix {{ padding: 10px 16px; color: #04111e; font-weight: 800; background: #69d0e6; border: 0; cursor: pointer; }}
        #render-mix:disabled {{ cursor: wait; opacity: 0.55; }}
        .render-status {{ color: #7fa5c1; font-size: 0.82rem; }}
        .render-status.success {{ color: #7dd9a5; }} .render-status.error {{ color: #ff9a92; }}
        .shot-actions {{ display: grid; gap: 12px; margin-top: 18px; padding: 18px; border: 1px solid #315b7c; background: #081d31; }}
        .shot-actions h2 {{ margin: 0; color: #e8f1ff; font: 600 1.05rem Georgia, serif; text-transform: none; }}
        .shot-actions p {{ margin: 5px 0 0; color: #7fa5c1; font-size: 0.78rem; }}
        .section-title-row, .video-control-label {{ display: flex; align-items: center; gap: 6px; }}
        .help-popover {{ position: relative; display: inline-block; color: #9edcf0; font-size: 0.9rem; text-transform: none; }}
        .help-popover summary {{ display: grid; width: 22px; height: 22px; place-items: center; border: 0; border-radius: 50%; cursor: help; list-style: none; }}
        .help-popover summary::-webkit-details-marker {{ display: none; }}
        .help-popover summary:hover, .help-popover summary:focus-visible {{ color: #e8f1ff; background: #244664; outline: 2px solid transparent; }}
        .help-popover-panel {{ position: absolute; z-index: 10; top: calc(100% + 7px); left: 0; width: min(340px, calc(100vw - 48px)); padding: 14px 16px; color: #c9dded; background: #04111e; border: 1px solid #4c7898; box-shadow: 0 12px 32px #000b; font-size: 0.78rem; line-height: 1.45; text-transform: none; }}
        .help-popover-panel strong {{ color: #e8f1ff; }}
        .help-popover-panel p {{ margin: 5px 0 0; color: #c9dded; font-size: inherit; }}
        .help-popover-panel dl {{ display: grid; grid-template-columns: max-content 1fr; gap: 7px 10px; margin: 12px 0 0; }}
        .help-popover-panel dt {{ color: #9edcf0; font-weight: 700; }}
        .help-popover-panel dd {{ margin: 0; }}
        .shot-action-buttons {{ display: flex; flex-wrap: wrap; gap: 8px; }}
        .video-render-control {{ display: flex; flex-wrap: wrap; align-items: end; gap: 8px; }}
        .video-control-field {{ display: grid; gap: 5px; color: #9fb1c6; font-size: .78rem; }}
        .video-render-control select {{ min-height: 38px; padding: 7px 9px; color: #eef6ff; background: #06111e; border: 1px solid #45617f; }}
        .sound-requests {{ grid-column: 1 / -1; }}
        .sound-requests h3 {{ margin: 0 0 4px; font-size: 1rem; }}
        .sound-requests > p {{ margin: 0 0 12px; color: #9fb1c6; }}
        .sound-requests ul {{ display: grid; gap: 8px; margin: 0; padding: 0; list-style: none; }}
        .sound-request {{ display: grid; grid-template-columns: minmax(150px, .65fr) minmax(220px, 1.5fr) minmax(180px, 1fr) auto; gap: 12px; align-items: center; padding: 10px 0; border-top: 1px solid #29435f; }}
        .sound-request > div:first-child {{ display: flex; flex-direction: column; gap: 2px; }}
        .sound-request span, .sound-request-status {{ color: #9fb1c6; font-size: .82rem; }}
        .sound-request p {{ margin: 0; }}
        .sound-request-links {{ display: flex; flex-wrap: wrap; gap: 8px; }}
        .candidate-review {{ grid-column: 1 / -1; display: grid; gap: 10px; }}
        .reviewer-field {{ display: grid; grid-template-columns: auto minmax(180px, 320px); gap: 8px; align-items: center; justify-content: start; }}
        .sound-candidate {{ display: grid; grid-template-columns: minmax(220px, 1fr) auto; gap: 12px; align-items: end; padding: 10px; background: #0a1b2d; border: 1px solid #29435f; }}
        .sound-candidate > div:first-child {{ display: grid; gap: 6px; }}
        .sound-candidate audio {{ width: 100%; min-width: 0; }}
        .candidate-controls {{ display: flex; gap: 8px; align-items: end; flex-wrap: wrap; }}
        .candidate-controls label {{ display: grid; gap: 4px; color: #9fb1c6; font-size: .78rem; }}
        .candidate-controls input, .sound-reviewer {{ min-height: 36px; padding: 6px 8px; color: #eef6ff; background: #06111e; border: 1px solid #45617f; }}
        .candidate-controls input {{ width: 92px; }}
        .candidate-regenerate {{ display: flex; justify-content: flex-end; }}
        .shot-action-button, #shot-action-refresh {{ min-height: 38px; padding: 8px 12px; color: #04111e; font-weight: 800; background: #69d0e6; border: 0; cursor: pointer; }}
        .shot-action-button:disabled {{ cursor: wait; opacity: 0.55; }}
        .shot-action-status {{ color: #7fa5c1; font-size: 0.78rem; }}
        .shot-action-status.running {{ color: #f2c94c; font-size: 1rem; font-weight: 700; }}
        .shot-action-status.succeeded {{ color: #7dd9a5; }} .shot-action-status.failed {{ color: #ff9a92; }}
        #shot-action-output {{ max-height: 140px; margin: 0; overflow: auto; border-left-color: #315b7c; font-size: 0.7rem; }}
        @media (max-width: 850px) {{
            header {{ align-items: flex-start; flex-direction: column; padding-block: 20px; }}
            main {{ grid-template-columns: 1fr; padding-top: 22px; }}
            img {{ max-height: none; }}
            .layer-controls {{ grid-template-columns: 1fr 1fr; }}
            .layer-controls label:first-child {{ grid-column: 1 / -1; }}
            .acoustic-controls {{ grid-template-columns: 1fr; }}
            .sound-request {{ grid-template-columns: 1fr 1fr; }}
        }}
        @media (max-width: 520px) {{
            header, main {{ width: min(100% - 24px, 1500px); }}
            .help-popover-panel {{ position: fixed; top: 50%; right: 12px; left: 12px; width: auto; max-height: calc(100vh - 24px); overflow: auto; transform: translateY(-50%); }}
            .help-popover-panel dl {{ grid-template-columns: 1fr; gap: 3px; }}
            .help-popover-panel dd + dt {{ margin-top: 7px; }}
            .sound-candidate {{ grid-template-columns: 1fr; }}
            .reviewer-field {{ grid-template-columns: 1fr; }}
            nav {{ width: 100%; }} nav a, nav span {{ flex: 1; min-width: 0; }}
            .sound-request {{ grid-template-columns: 1fr; }}
        }}
    </style>
</head>
<body>
    <header>
        <div class="project">{html.escape(project_title)}</div>
        <nav aria-label="Shot navigation"><a href="index.html">Studio</a>{previous_link}{next_link}</nav>
    </header>
    <main>
        <section class="media-column">
            {image_media}
            {shot_actions}
            {audio_section}
        </section>
        <article>
            <div class="shot-id">{html.escape(shot['id'])}</div>
            <h1>{html.escape(shot['title'])}</h1>
            <p class="meta">{html.escape(' / '.join(metadata))}</p>
            <p class="synopsis">{html.escape(shot.get('synopsis', ''))}</p>
            {video_references}
            {visual_assets}
            <h2>Video description</h2>
            {f'<form id="video-description-form" class="video-description-editor"><textarea name="video_prompt" required maxlength="50000">{html.escape(prompt.rstrip())}</textarea><div class="video-description-actions"><button id="save-video-description" type="submit">Save description</button><span id="video-description-status" aria-live="polite"></span></div></form>' if review_token is not None else f'<pre>{html.escape(prompt.rstrip())}</pre>'}
        </article>
    </main>
    {review_script}
</body>
</html>
"""
                output_path = deck_dir / f"{shot['id']}.html"
                output_path.write_text(page, encoding="utf-8")
                log(f"deck page saved: {output_path}")

        log(f"deck ready: {studio_page}")


def sniff_image_mime(raw: bytes) -> str | None:
    """Detect the real image MIME from magic bytes (extensions can lie —
    e.g. seedream returns JPEG bytes even when the filename says .png)."""
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"GIF87a") or raw.startswith(b"GIF89a"):
        return "image/gif"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def load_image_data_url(path: Path) -> str:
    """Encode a local image file as a base64 data URL."""
    raw = path.read_bytes()
    mime = sniff_image_mime(raw) \
        or mimetypes.guess_type(str(path))[0] \
        or "image/png"
    return f"data:{mime};base64,{base64.b64encode(raw).decode()}"


def _asset_path(value: object, base: Path, context: str) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    path = (base / value).resolve()
    try:
        path.relative_to(base.resolve())
    except ValueError:
        raise VisualAssetError(f"{context}: path is outside storyboard base: {value}")
    return path


def _non_empty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_visual_assets(storyboard: dict, base: Path,
                           selected: set[str] | None = None) -> None:
    """Validate visual asset definitions and selected shot bindings locally."""
    project = storyboard.get("project", {})
    assets = project.get("assets", {})
    reference_images = project.get("reference_images", {})
    errors = []
    if not isinstance(assets, dict):
        raise VisualAssetError("project.assets must be an object")

    selected_asset_ids = set(assets) if selected is None else set()
    selected_shots = [
        shot for shot in storyboard.get("shots", [])
        if selected is None or shot.get("id") in selected
    ]
    for shot in selected_shots:
        bindings = shot.get("start_image", {}).get("assets", [])
        if not isinstance(bindings, list):
            errors.append(f"{shot.get('id', '<unknown>')}: start_image.assets must be an array")
            continue
        seen = set()
        for binding in bindings:
            if not isinstance(binding, dict):
                errors.append(f"{shot.get('id', '<unknown>')}: asset binding must be an object")
                continue
            unknown = sorted(set(binding) - BINDING_FIELDS)
            if unknown:
                errors.append(
                    f"{shot.get('id', '<unknown>')}: unknown asset binding fields: "
                    + ", ".join(unknown)
                )
            asset_id = binding.get("asset")
            if not _non_empty_string(asset_id):
                errors.append(f"{shot.get('id', '<unknown>')}: asset binding requires asset")
                continue
            if asset_id in seen:
                errors.append(
                    f"{shot.get('id', '<unknown>')}: duplicate asset binding '{asset_id}'"
                )
                continue
            seen.add(asset_id)
            selected_asset_ids.add(asset_id)
            if asset_id not in assets:
                errors.append(f"{shot.get('id', '<unknown>')}: unknown asset '{asset_id}'")
            visibility = binding.get("visibility", "visible")
            if visibility not in ASSET_VISIBILITIES:
                errors.append(
                    f"{shot.get('id', '<unknown>')}: unsupported visibility '{visibility}'"
                )
            if "shot_notes" in binding and not _non_empty_string(binding["shot_notes"]):
                errors.append(f"{shot.get('id', '<unknown>')}: shot_notes must not be empty")

    for asset_id in selected_asset_ids:
        asset = assets.get(asset_id)
        if asset is None:
            continue
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", asset_id):
            errors.append(f"invalid asset ID '{asset_id}'")
        if not isinstance(asset, dict):
            errors.append(f"asset '{asset_id}' must be an object")
            continue
        unknown = sorted(set(asset) - ASSET_FIELDS)
        if unknown:
            errors.append(f"asset '{asset_id}' has unknown fields: {', '.join(unknown)}")
        if asset.get("type") not in ASSET_TYPES:
            errors.append(f"asset '{asset_id}' has unsupported type '{asset.get('type')}'")
        for field in ("name", "description"):
            if not _non_empty_string(asset.get(field)):
                errors.append(f"asset '{asset_id}' requires non-empty {field}")
        for field in ("references", "constraints", "motion_constraints"):
            values = asset.get(field, [])
            if not isinstance(values, list):
                errors.append(f"asset '{asset_id}' {field} must be an array")
                continue
            if field != "references":
                for value in values:
                    if not _non_empty_string(value):
                        errors.append(f"asset '{asset_id}' {field} entries must not be empty")
            else:
                for spec in values:
                    if not isinstance(spec, dict) or not ({"ref", "image"} & set(spec)):
                        errors.append(
                            f"asset '{asset_id}' reference requires ref or image"
                        )
                        continue
                    if "ref" in spec and spec["ref"] not in reference_images:
                        errors.append(
                            f"asset '{asset_id}' has unknown reference key '{spec['ref']}'"
                        )
                    if "image" in spec:
                        try:
                            _asset_path(spec["image"], base, f"asset '{asset_id}' reference")
                        except VisualAssetError as exc:
                            errors.append(str(exc))
        attachment = asset.get("attachment")
        if attachment is not None:
            if not isinstance(attachment, dict) or not _non_empty_string(
                    attachment.get("body_part")):
                errors.append(
                    f"asset '{asset_id}' attachment requires non-empty body_part"
                )

    if errors:
        raise VisualAssetError("visual asset validation failed:\n- " + "\n- ".join(errors))


def merge_input_references(references: list[dict]) -> list[dict]:
    """Deduplicate resolved paths in first-use order and combine their roles."""
    merged = []
    by_path = {}
    for reference in references:
        path = reference["path"].resolve()
        current = by_path.get(path)
        if current is None:
            current = {"path": path, "roles": []}
            by_path[path] = current
            merged.append(current)
        role = reference.get("role")
        if role and role not in current["roles"]:
            current["roles"].append(role)
    return merged


def _resolved_reference_specs(specs: list, reference_images: dict,
                              base: Path) -> list[dict]:
    resolved = []
    for spec in specs:
        if "ref" in spec:
            entry = reference_images.get(spec["ref"])
            if entry is None:
                raise VisualAssetError(f"unknown reference key: {spec['ref']}")
            path = _asset_path(entry.get("output_file"), base, f"reference {spec['ref']}")
        else:
            path = _asset_path(spec.get("image"), base, "direct image reference")
        if path is None:
            raise VisualAssetError("reference requires a non-empty ref or image path")
        resolved.append({"path": path, "role": spec.get("role")})
    return resolved


def _asset_continuity_block(bindings: list[dict], assets: dict,
                            *, motion: bool) -> str:
    sections = []
    for binding in bindings:
        asset_id = binding["asset"]
        asset = assets[asset_id]
        lines = [
            f"- {asset_id}: {asset['name']} ({asset['type']})",
            f"  description: {asset['description']}",
        ]
        owner = asset.get("owner")
        if owner:
            lines.append(f"  owner: {owner}")
        attachment = asset.get("attachment")
        if attachment:
            placement = attachment.get("placement", "at")
            persistence = "; persistent" if attachment.get("persistent") else ""
            lines.append(
                f"  attachment: {placement} {owner + chr(39) + 's ' if owner else ''}"
                f"anatomical {attachment['body_part']}{persistence}"
            )
        lines.append(f"  visibility: {binding.get('visibility', 'visible')}")
        if binding.get("shot_notes"):
            lines.append(f"  shot notes: {binding['shot_notes']}")
        constraints = list(asset.get("constraints", []))
        if motion:
            constraints.extend(asset.get("motion_constraints", []))
        lines.extend(f"  constraint: {constraint}" for constraint in constraints)
        sections.append("\n".join(lines))
    if not sections:
        return ""
    return "\n\nASSET CONTINUITY (binding):\n" + "\n".join(sections)


def resolve_asset_bindings(shot: dict, assets: dict, reference_images: dict,
                           base: Path) -> ResolvedAssetBindings:
    """Resolve legacy and asset references plus deterministic prompt blocks."""
    image_cfg = shot.get("start_image", {})
    bindings = image_cfg.get("assets", [])
    legacy = _resolved_reference_specs(
        image_cfg.get("references", []), reference_images, base
    )
    asset_references = []
    for binding in bindings:
        asset = assets[binding["asset"]]
        asset_references.extend(_resolved_reference_specs(
            asset.get("references", []), reference_images, base
        ))
    references = merge_input_references(legacy + asset_references)
    roles = [role for reference in references for role in reference["roles"]]
    role_block = ""
    if roles:
        role_block = ("\n\nREFERENCE IMAGE ROLES (binding):\n"
                      + "\n".join(f"- {role}" for role in roles))
    return ResolvedAssetBindings(
        references=references,
        still_block=role_block + _asset_continuity_block(bindings, assets, motion=False),
        motion_block=_asset_continuity_block(bindings, assets, motion=True),
    )


def resolve_references(specs: list, reference_images: dict, base: Path,
                       append_roles: bool) -> tuple[list, str]:
    """Resolve a shot/anchor reference spec list into API input_references.

    Each spec is either {"ref": "<key>", "role": "..."} (key into the
    project's reference_images map) or {"image": "<path>", "role": "..."}.
    Role sentences are collected into a binding block appended to the prompt.
    """
    refs, roles = [], []
    for spec in specs:
        if "ref" in spec:
            entry = reference_images.get(spec["ref"])
            if entry is None:
                die(f"unknown reference key: {spec['ref']}")
            path = base / entry["output_file"]
        else:
            path = base / spec["image"]
        if not path.exists():
            die(f"reference image missing (generate it first): {path}")
        refs.append({"type": "image_url",
                     "image_url": {"url": load_image_data_url(path)}})
        if append_roles and spec.get("role"):
            roles.append(spec["role"])
    role_block = ""
    if roles:
        role_block = ("\n\nREFERENCE IMAGE ROLES (binding):\n"
                      + "\n".join(f"- {role}" for role in roles))
    return refs, role_block


def post_image(payload: dict, api_key: str, out_path: Path, label: str,
               attempts: int = 3) -> Path:
    """POST one image-generation request and save data[0] to out_path.

    Retries transient failures (HTTP 5xx, 429, network errors) with
    exponential backoff — failed generations are not billed, so a retry
    never double-charges. Non-transient HTTP errors (other 4xx) raise.
    """
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        if attempt > 1:
            wait = min(10 * 2 ** (attempt - 2), 60)
            log(f"{label}: retrying in {wait}s "
                f"(attempt {attempt}/{attempts} after: {last_error})")
            time.sleep(wait)
        else:
            log(f"generating image: {label} ({payload['model']}) ...")
        request = urllib.request.Request(
            IMAGES_API_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=600) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code < 500 and exc.code != 429:
                die(f"{label}: non-transient HTTP error: {exc}")
            continue
        except urllib.error.URLError as exc:
            last_error = exc
            continue

        images = result.get("data") or []
        if not images or not images[0].get("b64_json"):
            die(f"no image data in response for {label}")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(base64.b64decode(images[0]["b64_json"]))
        log(f"image saved: {out_path}")
        return out_path

    die(f"{label}: failed after {attempts} attempts: {last_error}")


def generate_reference_anchors(storyboard: dict, api_key: str, base: Path,
                               force: bool,
                               image_model: str | None = None,
                               reference_id: str | None = None) -> None:
    """Generate the project's canonical reference anchor images if missing.

    `image_model` (optional) overrides each entry's 'model' from the JSON.
    """
    refs_cfg = storyboard.get("project", {}).get("reference_images", {})
    if reference_id is not None and reference_id not in refs_cfg:
        raise VisualAssetError(f"unknown reference '{reference_id}'")
    for key, entry in refs_cfg.items():
        if reference_id is not None and key != reference_id:
            continue
        out_path = base / entry["output_file"]
        if out_path.exists() and not force:
            log(f"[ref:{key}] anchor exists: {out_path}")
            continue
        prompt = read_prompt_file(base / entry["prompt_file"])
        model = image_model or entry.get("model", DEFAULT_IMAGE_MODEL)
        payload = {
            "model": model,
            "prompt": prompt,
            "aspect_ratio": entry.get("aspect_ratio", "16:9"),
        }
        quality = entry.get("quality")
        if quality or model == DEFAULT_IMAGE_MODEL:
            payload["quality"] = quality or DEFAULT_IMAGE_QUALITY
        refs, _ = resolve_references(entry.get("input_images", []),
                                     refs_cfg, base, append_roles=False)
        if refs:
            payload["input_references"] = refs
        post_image(payload, api_key, out_path, f"ref:{key}")


def generate_visual_asset_candidate(storyboard: dict, asset_id: str,
                                    reference_id: str, api_key: str,
                                    base: Path, *, now: str | None = None,
                                    image_model: str | None = None,
                                    project_dir: Path | None = None) -> Path:
    """Generate one review-only asset anchor candidate without promotion."""
    project = storyboard.get("project", {})
    assets = project.get("assets", {})
    references = project.get("reference_images", {})
    asset = assets.get(asset_id) if isinstance(assets, dict) else None
    if not isinstance(asset, dict):
        raise VisualAssetError(f"unknown asset '{asset_id}'")
    bound_reference_ids = {
        spec.get("ref") for spec in asset.get("references", [])
        if isinstance(spec, dict) and isinstance(spec.get("ref"), str)
    }
    if reference_id not in bound_reference_ids:
        raise VisualAssetError(
            f"reference '{reference_id}' is not bound to asset '{asset_id}'"
        )
    entry = references.get(reference_id) if isinstance(references, dict) else None
    if not isinstance(entry, dict):
        raise VisualAssetError(f"unknown reference key: {reference_id}")
    prompt_path = _asset_path(
        entry.get("prompt_file"), base, f"reference {reference_id} prompt"
    )
    canonical = _asset_path(
        entry.get("output_file"), base, f"reference {reference_id} output"
    )
    if prompt_path is None or canonical is None:
        raise VisualAssetError(f"reference '{reference_id}' has incomplete paths")
    prompt = read_prompt_file(prompt_path)
    model = image_model or entry.get("model", DEFAULT_IMAGE_MODEL)
    payload = {
        "model": model,
        "prompt": prompt,
        "aspect_ratio": entry.get("aspect_ratio", "16:9"),
    }
    quality = entry.get("quality")
    if quality or model == DEFAULT_IMAGE_MODEL:
        payload["quality"] = quality or DEFAULT_IMAGE_QUALITY
    input_references, _ = resolve_references(
        entry.get("input_images", []), references, base, append_roles=False
    )
    if input_references:
        payload["input_references"] = input_references
    timestamp = now or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    suffix = canonical.suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
        suffix = ".png"
    project_dir = project_dir.resolve() if project_dir is not None \
        else canonical.parent.parent
    candidate_dir = project_dir / "images" / "candidates" / "assets" / asset_id
    candidate = candidate_dir / f"candidate-{timestamp}{suffix}"
    if candidate.exists() or candidate.with_suffix(".json").exists():
        raise VisualAssetError(f"asset candidate already exists: {candidate.name}")
    post_image(payload, api_key, candidate, f"asset:{asset_id}/{reference_id} candidate")
    report = {
        "schema_version": CANDIDATE_REPORT_SCHEMA_VERSION,
        "asset_id": asset_id,
        "reference_id": reference_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "prompt_file": prompt_path.relative_to(base).as_posix(),
        "model": model,
        "candidate": {
            "file": candidate.name,
            "sha256": sha256_file(candidate),
            "size": candidate.stat().st_size,
        },
    }
    candidate.with_suffix(".json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    return candidate


def generate_start_image(shot: dict, api_key: str, base: Path,
                         reference_images: dict, force: bool,
                         image_model: str | None = None,
                         assets: dict | None = None) -> Path:
    """Generate the shot's start image, with identity-locking references.

    `image_model` (optional) overrides the shot's image 'model' from the JSON.
    """
    image_cfg = shot["start_image"]
    out_path = base / image_cfg["output_file"]
    if out_path.exists() and not force:
        log(f"[{shot['id']}] start image exists: {out_path}")
        return out_path

    prompt = (base / image_cfg["prompt_file"]).read_text(encoding="utf-8")
    if assets is not None:
        resolved = resolve_asset_bindings(shot, assets, reference_images, base)
        missing = [reference["path"] for reference in resolved.references
                   if not reference["path"].is_file()]
        if missing:
            die(f"reference image missing (generate it first): {missing[0]}")
        refs = [
            {"type": "image_url", "image_url": {
                "url": load_image_data_url(reference["path"]),
            }}
            for reference in resolved.references
        ]
        role_block = resolved.still_block
    else:
        refs, role_block = resolve_references(
            image_cfg.get("references", []), reference_images, base,
            append_roles=True)

    model = image_model or image_cfg.get("model", DEFAULT_IMAGE_MODEL)
    payload = {
        "model": model,
        "prompt": prompt + role_block,
        "aspect_ratio": image_cfg.get("aspect_ratio", "16:9"),
    }
    quality = image_cfg.get("quality")
    if quality or model == DEFAULT_IMAGE_MODEL:
        payload["quality"] = quality or DEFAULT_IMAGE_QUALITY
    if refs:
        payload["input_references"] = refs

    post_image(payload, api_key, out_path, f"{shot['id']} start image")
    return out_path


def effective_video_prompt(shot: dict, base: Path) -> str:
    """Return the authored prompt plus deterministic speech-delivery constraints."""
    video_cfg = shot["video"]
    prompt = (base / video_cfg["prompt_file"]).read_text(encoding="utf-8").strip()
    constraints = []
    for line in shot.get("dialogue", []):
        speaker = speech_speaker(line) or "Unknown speaker"
        delivery = speech_delivery(line)
        if delivery == "off_screen":
            constraints.append(
                f"- {speaker}: off-screen dialogue. Keep the speaker outside the frame; "
                "no visible character mouths or lip-syncs these words."
            )
        elif delivery == "voice_over":
            constraints.append(
                f"- {speaker}: voice-over narration. Do not depict the speaker talking; "
                "no visible character mouths or lip-syncs these words."
            )
    if not constraints:
        return prompt
    return prompt + "\n\nPost-production speech constraints:\n" + "\n".join(constraints)


def compose_video_prompt(shot: dict, base: Path, assets: dict | None = None) -> str:
    """Append bound asset identity and motion constraints to the video prompt."""
    prompt = effective_video_prompt(shot, base)
    if not assets or not shot.get("start_image", {}).get("assets"):
        return prompt
    bindings = shot["start_image"]["assets"]
    return prompt + _asset_continuity_block(bindings, assets, motion=True)


def video_prompt_path(shot: dict, base: Path,
                      assets: dict | None = None) -> Path:
    """Return the authored prompt or materialize its runtime-composed form."""
    video_cfg = shot["video"]
    source_path = base / video_cfg["prompt_file"]
    has_non_on_screen_speech = any(
        speech_delivery(line) != "on_screen"
        for line in shot.get("dialogue", [])
    )
    has_assets = bool(assets and shot.get("start_image", {}).get("assets"))
    if not has_non_on_screen_speech and not has_assets:
        return source_path
    output_path = base / video_cfg["output_file"]
    effective_path = output_path.with_suffix(".prompt.txt")
    effective_path.parent.mkdir(parents=True, exist_ok=True)
    effective_path.write_text(
        compose_video_prompt(shot, base, assets).rstrip() + "\n",
        encoding="utf-8",
    )
    return effective_path


def render_clip(shot: dict, base: Path, video_args: list[str], dry_run: bool,
                video_model: str | None = None, video_duration: int | None = None,
                video_resolution: str | None = None,
                video_aspect_ratio: str | None = None,
                video_input_mode: str | None = None,
                assets: dict | None = None,
                reference_images: dict | None = None) -> bool:
    """Invoke generate_video.py for one shot. Returns True on success.

    `video_model`, `video_duration`, `video_resolution` and
    `video_aspect_ratio` (optional) override the shot's video settings from
    the JSON. Parameters that are neither overridden nor present in the JSON
    are simply not sent, letting the model/API defaults apply — hardcoded
    fallbacks would break models with different supported ranges.
    """
    video_cfg = shot["video"]
    duration = video_duration if video_duration is not None \
        else video_cfg.get("duration")
    resolution = video_resolution if video_resolution is not None \
        else video_cfg.get("resolution")
    aspect_ratio = video_aspect_ratio if video_aspect_ratio is not None \
        else video_cfg.get("aspect_ratio")

    model = video_model or video_cfg.get("model", DEFAULT_VIDEO_MODEL)
    input_mode = video_input_mode or video_cfg.get("input_mode", "first_frame")
    if input_mode not in {"first_frame", "references", "reverse_frame_pair"}:
        raise VisualAssetError(
            f"shot {shot['id']} video input_mode must be 'first_frame', "
            f"'references', or 'reverse_frame_pair', not {input_mode!r}"
        )
    if input_mode == "references" and model not in VIDEO_INPUT_REFERENCE_MODELS:
        raise VisualAssetError(
            f"model {model!r} does not support video input_mode 'references'"
        )
    output_path = base / video_cfg["output_file"]
    generated_path = (
        output_path.with_name(f"{output_path.stem}.reverse-source{output_path.suffix}")
        if input_mode == "reverse_frame_pair" else output_path
    )
    command = [
        sys.executable, str(base / "generate_video.py"),
        "-o", str(generated_path),
        "-m", model,
    ]
    if input_mode == "first_frame":
        command += ["-i", str(base / video_cfg["start_image"])]
    elif input_mode == "reverse_frame_pair":
        end_image = video_cfg.get("end_image")
        if not isinstance(end_image, str) or not end_image:
            raise VisualAssetError(
                f"shot {shot['id']} reverse_frame_pair requires video.end_image"
            )
        command += [
            "-i", str(base / end_image),
            "--last-image", str(base / video_cfg["start_image"]),
        ]
    has_assets = bool(assets and shot.get("start_image", {}).get("assets"))
    command += ["--prompt-file", str(video_prompt_path(shot, base, assets))]
    if duration is not None:
        command += ["--duration", str(duration)]
    if resolution is not None:
        command += ["--resolution", resolution]
    if aspect_ratio is not None:
        command += ["--aspect-ratio", aspect_ratio]
    if not video_cfg.get("audio", True):
        command.append("--no-audio")
    if input_mode == "references":
        video_reference_specs = list(video_cfg.get("references", []))
        if has_assets:
            for binding in shot["start_image"]["assets"]:
                video_reference_specs.extend(
                    assets[binding["asset"]].get("references", [])
                )
        resolved_references = merge_input_references([
            {
                "path": base / video_cfg["start_image"],
                "role": "Storyboard start-image guidance.",
            },
            *_resolved_reference_specs(
                video_reference_specs, reference_images or {}, base
            ),
        ]
        )
        for reference in resolved_references:
            command += ["--reference-image", str(reference["path"])]
    command.extend(video_args)

    reverse_command = None
    temporary_output = output_path.with_name(
        f".{output_path.stem}.reversing{output_path.suffix}"
    )
    if input_mode == "reverse_frame_pair":
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        reverse_command = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-i", str(generated_path), "-map", "0:v:0", "-vf", "reverse",
            "-an", "-c:v", "libx264", "-preset", "slow", "-crf", "16",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(temporary_output),
        ]

    log(f"[{shot['id']}] rendering clip -> {video_cfg['output_file']}")
    if not dry_run:
        (base / video_cfg["output_file"]).parent.mkdir(parents=True, exist_ok=True)
    if dry_run:
        print(shlex.join(command))
        if reverse_command is not None:
            print(shlex.join(reverse_command))
        return True
    try:
        subprocess.run(command, check=True, stdin=subprocess.DEVNULL)
        if reverse_command is not None:
            subprocess.run(
                reverse_command, check=True, stdin=subprocess.DEVNULL
            )
            os.replace(temporary_output, output_path)
    except subprocess.CalledProcessError as exc:
        temporary_output.unlink(missing_ok=True)
        log(f"[{shot['id']}] ERROR: clip rendering failed with exit code "
            f"{exc.returncode}; the actual cause is printed above by "
            f"generate_video.py.")
        log(f"[{shot['id']}] command was: {shlex.join(command)}")
        log(f"[{shot['id']}] the clip was not generated — fix the cause above "
            f"and re-run this shot.")
        return False
    except FileNotFoundError as exc:
        temporary_output.unlink(missing_ok=True)
        log(f"[{shot['id']}] ERROR: cannot execute generate_video.py: {exc}")
        return False
    return True


def generate_managed_dialogue(storyboard: dict, base: Path,
                              storyboard_path: Path,
                              selected: set[str] | None,
                              force: bool = False):
    """Validate and synthesize one selected managed-voice batch."""
    validation = validate_storyboard_audio(
        storyboard,
        base,
        selected=selected,
        project_dir=storyboard_path.parent,
    )
    profile = raven_profile_for_storyboard(storyboard, selected)
    installation = load_raven_installation()
    voices_dir = storyboard_path.parent / "voices" / ".raven-cache"
    provider = PocketTtsRavenProvider(
        installation=installation,
        voices_dir=voices_dir,
        settings=profile,
    )
    if provider.base_url is None:
        voices = storyboard["project"]["voices"]
        for voice_key in validation.voice_keys:
            voice = voices[voice_key]
            provider.stage_voice(
                voice["voice_id"], (base / voice["reference_audio"]).resolve()
            )
    runtime = {
        "engine_revision": installation.raven_revision,
        "onnx_runtime_version": installation.onnx_runtime_version,
        "model_manifest_sha256": installation.model_manifest_sha256,
    }
    with provider:
        return generate_dialogue_audio(
            storyboard,
            base,
            provider,
            runtime=runtime,
            selected=selected,
            project_dir=storyboard_path.parent,
            force=force,
        )


def selected_managed_shots(storyboard: dict,
                           selected: set[str] | None) -> list[dict]:
    return [
        shot for shot in storyboard["shots"]
        if (not selected or shot["id"] in selected)
        and shot.get("audio", {}).get("mode") in {"postproduction", "conditioned"}
        and (
            shot.get("dialogue")
            or shot.get("audio", {}).get("ambience_file")
            or shot.get("audio", {}).get("sfx")
        )
    ]


def log_mix_plan(shot: dict, base: Path) -> None:
    audio = shot["audio"]
    log(f"[{shot['id']}] would build audio mix: {base / audio['mix_file']}")
    ambience = audio.get("ambience_file")
    if ambience:
        log(
            f"  ambience: {base / ambience}, "
            f"{float(audio.get('ambience_gain_db', 0)):g}dB"
        )
    for entry in audio.get("sfx", []):
        log(
            f"  SFX {entry['id']}: {base / entry['file']} at "
            f"{float(entry['start_seconds']):g}s, "
            f"{float(entry.get('gain_db', 0)):g}dB"
        )


def build_selected_mixes(shots: list[dict], base: Path,
                          force: bool = False) -> dict[str, Path]:
    mixes: dict[str, Path] = {}
    for shot in shots:
        result = (build_shot_mix(shot, base, force=True) if force
                  else build_shot_mix(shot, base))
        status = "reused" if result.reused else "built"
        log(f"[{shot['id']}] audio mix {status}: {result.output_path}")
        mixes[shot["id"]] = result.output_path
    return mixes


def mux_selected_shots(shots: list[dict], base: Path,
                       mixes: dict[str, Path], force: bool = False) -> None:
    for shot in shots:
        result = (mux_shot_video(shot, base, mixes[shot["id"]], force=True)
                  if force else mux_shot_video(shot, base, mixes[shot["id"]]))
        status = "reused" if result.reused else "built"
        log(f"[{shot['id']}] final clip {status}: {result.output_path}")


def main(argv: list[str] | None = None) -> None:
    script_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        description="Generate all shots of a storyboard (references, start "
                    "images, clips).")
    parser.add_argument("--storyboard", metavar="FILE",
                        default=str(script_dir / "storyboard.json"),
                        help="storyboard JSON (default: next to this script)")
    parser.add_argument("--base-dir", metavar="DIR",
                        help="base directory for storyboard-relative paths "
                             "(default: the grandparent of the storyboard "
                             "file, i.e. the repo root in the standard layout)")
    parser.add_argument("--shots", metavar="ID[,ID...]",
                        help="only process the given shot ids")
    parser.add_argument("--refs-only", action="store_true",
                        help="generate only the reference anchor images")
    parser.add_argument("--reference-id", metavar="ID",
                        help="with --refs-only, generate exactly one reference")
    parser.add_argument("--images-only", action="store_true",
                        help="generate anchors + start images, do not render clips")
    parser.add_argument("--force-images", action="store_true",
                        help="regenerate anchors and start images even if they exist")
    parser.add_argument("--api-key", metavar="KEY",
                        help="OpenRouter API key (default: $OPENROUTER_API_KEY)")
    parser.add_argument("--image-model", metavar="SLUG",
                        help="override the image model used for reference "
                             "anchors and start images (default: each entry's "
                             "'model' from storyboard.json)")
    parser.add_argument("--video-model", metavar="SLUG",
                        help="override the video model used for clips "
                             "(default: each shot's video 'model' from "
                             "storyboard.json)")
    parser.add_argument("--video-duration", type=int, metavar="SEC",
                        help="override the clip duration in seconds for all "
                             "rendered clips (must be supported by the model)")
    parser.add_argument("--video-resolution", metavar="RES",
                        help="override the clip resolution for all rendered "
                             "clips, e.g. 2K, 1080p (must be supported by "
                             "the model)")
    parser.add_argument("--video-aspect-ratio", metavar="RATIO",
                        help="override the clip aspect ratio for all rendered "
                             "clips, e.g. 16:9, 9:16 (must be supported by "
                             "the model)")
    parser.add_argument(
        "--video-input-mode",
        choices=("first_frame", "references", "reverse_frame_pair"),
        help="override the video input mode for rendered clips",
    )
    parser.add_argument("--play", action="store_true",
                        help="table read-through: print the storyboard shot "
                             "by shot (synopsis, dialogue and audio cues from "
                             "each shot's video prompt) for review, then exit; "
                             "nothing is generated and no API key is needed")
    parser.add_argument("--create-deck", action="store_true",
                        help="create an HTML production studio and shot review "
                            "deck in the storyboard project's deck/ directory, "
                            "then exit; no generated media or API key required")
    parser.add_argument("--review-deck", action="store_true",
                        help="serve an editable local audio review deck that can "
                             "save, remix, and refresh final shot videos")
    parser.add_argument("--review-port", type=int, default=8765, metavar="PORT",
                        help="localhost port for --review-deck (default: 8765)")
    parser.add_argument("--no-open-browser", action="store_true",
                        help="do not open the browser when starting --review-deck")
    parser.add_argument("--quiet", action="store_true",
                        help="suppress terminal progress output; errors and the "
                             "review-deck URL still appear (on stderr)")
    parser.add_argument("--validate-dialogue", action="store_true",
                        help="validate voice and dialogue configuration, local "
                             "files, prompt parity, timing, and output paths, "
                             "then exit; no API key or Raven runtime required")
    parser.add_argument("--validate-audio", action="store_true",
                        help="validate dialogue, ambience, SFX, timing, local "
                             "files, and output paths, then exit; no API key "
                             "or audio runtime required")
    parser.add_argument("--voices-only", action="store_true",
                        help="generate or reuse selected managed dialogue WAVs, "
                             "then exit; no OpenRouter API key required")
    parser.add_argument("--audio-only", action="store_true",
                        help="generate dialogue and exact-duration shot mixes, "
                             "then exit; no OpenRouter API key required")
    parser.add_argument("--clips-only", action="store_true",
                        help="render raw visual clips without generating or "
                             "mixing managed speech")
    parser.add_argument("--mix-audio", action="store_true",
                        help="build shot mixes and mux existing raw clips into "
                             "final clips; no OpenRouter API key required")
    parser.add_argument("--force-audio", action="store_true",
                        help="regenerate selected dialogue WAVs and rebuild "
                            "shot mixes even when fingerprints match")
    parser.add_argument("--generate-sound-candidates", metavar="REQUEST_ID",
                        help="generate one review-only sound candidate set "
                             "declared by the single shot selected with --shots")
    parser.add_argument("--generate-asset-candidate", metavar="ASSET_ID",
                        help="generate one review-only visual asset candidate")
    parser.add_argument("--asset-reference", metavar="REFERENCE_ID",
                        help="configured reference anchor used with "
                             "--generate-asset-candidate")
    parser.add_argument("--dry-run", action="store_true",
                        help="print what would be generated, submit nothing")
    parser.add_argument("--fail-fast", action="store_true",
                        help="stop processing further shots after the first "
                             "failure (default: keep going and summarise)")
    args = parser.parse_args(argv)
    global QUIET
    QUIET = args.quiet

    api_key = args.api_key or os.environ.get("OPENROUTER_API_KEY")
    if not api_key and not args.dry_run and not args.play \
            and not args.create_deck \
            and not args.validate_dialogue \
            and not args.validate_audio \
            and not args.voices_only and not args.audio_only \
            and not args.mix_audio and not args.generate_sound_candidates:
        die("No API key found. Set the OPENROUTER_API_KEY environment variable "
            "or pass --api-key.")

    storyboard_path = Path(args.storyboard)
    if args.storyboard == str(script_dir / "storyboard.json") \
            and not storyboard_path.exists():
        # The script lives at the repository root while storyboard.json sits
        # in a project subdirectory (e.g. The-Repairman/): fall back to the
        # single project storyboard found one level below the script.
        candidates = sorted(p for p in script_dir.glob("*/storyboard.json")
                            if p.is_file())
        if len(candidates) == 1:
            storyboard_path = candidates[0]
            log(f"Using storyboard: {storyboard_path}")
        else:
            storyboard_path = script_dir / "storyboard.json"
    storyboard_path = storyboard_path.resolve()
    base = (Path(args.base_dir).resolve() if args.base_dir
            else storyboard_path.parent.parent)
    if not base.exists():
        die(f"base directory does not exist: {base}")

    storyboard = load_storyboard(storyboard_path)
    reference_images = storyboard.get("project", {}).get("reference_images", {})
    assets = storyboard.get("project", {}).get("assets", {})
    selected = set(args.shots.split(",")) if args.shots else None
    managed_shots = selected_managed_shots(storyboard, selected)

    if bool(args.generate_asset_candidate) != bool(args.asset_reference):
        die("--generate-asset-candidate and --asset-reference must be used together")
    if args.generate_asset_candidate:
        try:
            validate_visual_assets(storyboard, base, selected)
            candidate = generate_visual_asset_candidate(
                storyboard,
                args.generate_asset_candidate,
                args.asset_reference,
                api_key,
                base,
                image_model=args.image_model,
                project_dir=storyboard_path.parent,
            )
        except VisualAssetError as exc:
            die(f"visual asset candidate generation failed: {exc}")
        print(f"Visual asset candidate ready: {candidate}")
        return

    if args.generate_sound_candidates:
        if selected is None or len(selected) != 1:
            die("--generate-sound-candidates requires exactly one shot in --shots")
        shot_id = next(iter(selected))
        try:
            report = generate_sound_request(
                storyboard,
                shot_id,
                args.generate_sound_candidates,
                base=base,
                project_dir=storyboard_path.parent,
            )
        except SoundRequestError as exc:
            die(f"sound candidate generation failed: {exc}")
        print(f"Sound candidates ready: {report}")
        return
    if args.video_duration is not None and managed_shots and any(
            shot["video"].get("duration") != args.video_duration
            for shot in managed_shots):
        die("--video-duration cannot override managed-audio shot durations; "
            "update each shot duration so dialogue timing and mixes validate")

    if args.validate_audio or args.validate_dialogue:
        try:
            result = validate_storyboard_audio(
                storyboard,
                base,
                selected=selected,
                project_dir=storyboard_path.parent,
            )
            sound_request_count = validate_sound_requests(
                storyboard,
                base=base,
                project_dir=storyboard_path.parent,
                selected=selected,
            )
        except (StoryboardAudioError, SoundRequestError) as exc:
            label = "audio" if args.validate_audio else "dialogue"
            die(f"{label} validation failed:\n{exc}")
        line_label = "line" if result.dialogue_count == 1 else "lines"
        voice_label = "voice" if len(result.voice_keys) == 1 else "voices"
        label = "Audio" if args.validate_audio else "Dialogue"
        print(
            f"{label} validation passed: {result.dialogue_count} dialogue "
            f"{line_label}, {len(result.voice_keys)} {voice_label}, "
            f"{len(result.shot_ids)} shot(s), "
            f"{sound_request_count} sound request(s)."
        )
        return

    if args.voices_only:
        try:
            result = generate_managed_dialogue(
                storyboard, base, storyboard_path, selected, args.force_audio
            )
        except StoryboardAudioError as exc:
            die(f"dialogue generation failed:\n{exc}")
        print(
            f"Dialogue generation complete: {result.generated} generated, "
            f"{result.reused} reused."
        )
        return

    if args.audio_only or args.mix_audio:
        if not managed_shots:
            die("no selected postproduction or conditioned shots have audio inputs")
        try:
            validate_storyboard_audio(
                storyboard,
                base,
                selected=selected,
                project_dir=storyboard_path.parent,
            )
            if args.dry_run:
                for shot in managed_shots:
                    log_mix_plan(shot, base)
                    if args.mix_audio:
                        log(f"[{shot['id']}] would mux final clip: "
                            f"{base / shot['audio']['output_file']}")
                print("\nDry run: nothing was generated.", file=sys.stderr)
                return
            if args.audio_only and any(shot.get("dialogue") for shot in managed_shots):
                result = generate_managed_dialogue(
                    storyboard, base, storyboard_path, selected, args.force_audio
                )
                log(f"Dialogue generation complete: {result.generated} generated, "
                    f"{result.reused} reused.")
            mixes = build_selected_mixes(
                managed_shots, base, force=args.force_audio
            )
            if args.mix_audio:
                mux_selected_shots(managed_shots, base, mixes)
        except StoryboardAudioError as exc:
            die(f"audio pipeline failed:\n{exc}")
        return

    if args.image_model:
        log(f"Image model override: {args.image_model}")
    if args.video_model:
        log(f"Video model override: {args.video_model}")

    if args.play:
        play_storyboard(storyboard, base, selected)
        return

    if args.create_deck:
        create_deck(storyboard, base, storyboard_path.parent / "deck", selected)
        return

    if args.review_deck:
        if not 1 <= args.review_port <= 65535:
            die("--review-port must be between 1 and 65535")
        serve_review_deck(
            storyboard_path=storyboard_path,
            base=base,
            deck_dir=storyboard_path.parent / "deck",
            selected=selected,
            render_deck=create_deck,
            port=args.review_port,
            open_browser=not args.no_open_browser,
            api_key=api_key,
            quiet=args.quiet,
        )
        return

    try:
        validate_visual_assets(storyboard, base, selected)
    except VisualAssetError as exc:
        die(str(exc))

    mixes: dict[str, Path] = {}
    if managed_shots and not args.clips_only \
            and not args.refs_only and not args.images_only:
        try:
            if args.dry_run:
                validate_storyboard_audio(
                    storyboard, base, selected=selected,
                    project_dir=storyboard_path.parent,
                )
                for shot in managed_shots:
                    if shot.get("dialogue"):
                        log(f"[{shot['id']}] would generate dialogue")
                    log_mix_plan(shot, base)
            else:
                result = generate_managed_dialogue(
                    storyboard, base, storyboard_path, selected, args.force_audio
                )
                log(f"Dialogue generation complete: {result.generated} generated, "
                    f"{result.reused} reused.")
                mixes = build_selected_mixes(
                    managed_shots, base, force=args.force_audio
                )
        except StoryboardAudioError as exc:
            die(f"audio pipeline failed:\n{exc}")

    if args.clips_only:
        log("Clips-only run: using existing start images.")
    elif args.dry_run:
        for key, entry in reference_images.items():
            log(f"[ref:{key}] prompt: {base / entry['prompt_file']} -> "
                f"{base / entry['output_file']}")
    else:
        generate_reference_anchors(storyboard, api_key, base,
                                   force=args.force_images,
                                   image_model=args.image_model,
                                   reference_id=args.reference_id)
    if args.refs_only:
        return

    failed_shots: list[str] = []
    for shot in storyboard["shots"]:
        if selected and shot["id"] not in selected:
            continue
        if args.clips_only:
            start_image = base / shot["video"]["start_image"]
            if not args.dry_run and not start_image.is_file():
                failed_shots.append(shot["id"])
                log(f"[{shot['id']}] ERROR: start image does not exist: {start_image}")
                if args.fail_fast:
                    die(f"stopping after first failure (--fail-fast); failed "
                        f"shot: {failed_shots[0]}")
                continue
        elif args.dry_run:
            n_refs = len(shot["start_image"].get("references", []))
            bindings = shot["start_image"].get("assets", [])
            asset_refs = sum(
                len(assets[binding["asset"]].get("references", []))
                for binding in bindings
            )
            ready_asset_refs = 0
            for binding in bindings:
                for spec in assets[binding["asset"]].get("references", []):
                    if "ref" in spec:
                        path_value = reference_images[spec["ref"]].get("output_file")
                    else:
                        path_value = spec.get("image")
                    path = _asset_path(path_value, base, "asset dry-run reference")
                    if path is not None and path.is_file():
                        ready_asset_refs += 1
            log(f"[{shot['id']}] {shot['title']} (references: {n_refs}, "
                f"assets: {len(bindings)}, asset references ready: "
                f"{ready_asset_refs}/{asset_refs})")
            log(f"  image prompt: {base / shot['start_image']['prompt_file']}")
            log(f"  video prompt: {base / shot['video']['prompt_file']}")
        else:
            generate_start_image(shot, api_key, base, reference_images,
                                 force=args.force_images,
                                 image_model=args.image_model,
                                 assets=assets)
        if not args.images_only:
            rendered = render_clip(shot, base,
                               ["--dry-run"] if args.dry_run else [],
                               args.dry_run,
                               video_model=args.video_model,
                               video_duration=args.video_duration,
                               video_resolution=args.video_resolution,
                               video_aspect_ratio=args.video_aspect_ratio,
                               video_input_mode=args.video_input_mode,
                               assets=assets,
                               reference_images=reference_images)
            if not rendered:
                failed_shots.append(shot["id"])
                if args.fail_fast:
                    die(f"stopping after first failure (--fail-fast); failed "
                        f"shot: {failed_shots[0]}")
            elif not args.dry_run and not args.clips_only \
                    and shot["id"] in mixes:
                try:
                    mux_selected_shots([shot], base, mixes)
                except StoryboardAudioError as exc:
                    failed_shots.append(shot["id"])
                    log(f"[{shot['id']}] ERROR: final mux failed:\n{exc}")
                    if args.fail_fast:
                        die(f"stopping after first failure (--fail-fast); failed "
                            f"shot: {failed_shots[0]}")

    if args.images_only:
        print("Images-only run: clips were NOT rendered. Run again without "
              "--images-only to render the video clips.", file=sys.stderr)

    if args.dry_run:
        print("\nDry run: nothing was submitted.", file=sys.stderr)
    elif failed_shots:
        print(f"\n{len(failed_shots)} shot(s) failed: "
              f"{', '.join(failed_shots)}", file=sys.stderr)
        print("Other shots were still processed. Re-run with the same "
              "--shots list to retry only the failed ones (existing clips "
              "are kept).", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrupted by user.", file=sys.stderr)
        sys.exit(130)
