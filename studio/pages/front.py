"""Studio front page (production path)."""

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
from studio.pages.panels import _studio_visual_asset_panel
from studio.pages.references import _studio_reference_summary
from studio.shared import (
    REFERENCE_MOTION_CLIENT_SCRIPT, _studio_navigation, _studio_shot_state,
    deck_asset_url, log,
)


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
