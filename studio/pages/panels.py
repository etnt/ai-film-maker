"""Shared shot and asset panel builders."""

import html
import json
import os
import re
import shlex
import urllib.parse
from pathlib import Path

from reference_library import REFERENCE_ASPECT_RATIOS, reference_usages
from reference_motion import list_motion_candidates, list_reference_versions
from storyboard_audio import speech_delivery, speech_speaker
from visual_asset_manager import list_visual_asset_candidates
from studio.shared import (
    ASSET_TYPES, ASSET_VISIBILITIES, VisualAssetError, _asset_path,
    _deck_file_ready, deck_asset_url,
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
