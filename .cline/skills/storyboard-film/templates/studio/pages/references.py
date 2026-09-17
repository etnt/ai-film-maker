"""Reference Library page (legacy, read-only)."""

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
from studio.shared import (
    DEFAULT_IMAGE_MODEL, REFERENCE_MOTION_CLIENT_SCRIPT,
    REFERENCE_MOTION_PRESETS, _studio_navigation, deck_asset_url, log,
)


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
