"""Studio Image Library page: visual gallery + image production."""

from __future__ import annotations

import html
import json
from pathlib import Path

from reference_library import REFERENCE_ASPECT_RATIOS
from image_library import used_by
from motion import list_motion_clips
from studio.shared import (
    REFERENCE_MOTION_PRESETS, _studio_navigation, deck_asset_url,
)


def create_images_page(storyboard: dict, base: Path, deck_dir: Path,
                       review_token: str | None = None) -> Path:
    project_dir = deck_dir.parent
    project = storyboard.get("project", {})
    images = project.get("images", {}) \
        if isinstance(project.get("images"), dict) else {}
    shots = storyboard.get("shots", []) \
        if isinstance(storyboard.get("shots"), list) else []
    models = project.get("models", {}) \
        if isinstance(project.get("models"), dict) else {}
    default_model = str(models.get("image", "openai/gpt-image-2"))
    title = html.escape(str(project.get("title", "Untitled storyboard")))

    aspect_options = "".join(
        f'<option value="{html.escape(value, quote=True)}">{html.escape(value)}</option>'
        for value in REFERENCE_ASPECT_RATIOS
    )
    shot_options = "".join(
        f'<option value="{html.escape(str(shot.get("id")), quote=True)}">'
        f'{html.escape(str(shot.get("id")))} - {html.escape(str(shot.get("title", "")))}</option>'
        for shot in shots
    )

    assets = project.get("assets", {}) \
        if isinstance(project.get("assets"), dict) else {}
    thumbs: list[str] = []
    identity_strip: list[str] = []
    details: list[str] = []
    for image_id in sorted(images):
        entry = images[image_id] if isinstance(images[image_id], dict) else {}
        file_value = entry.get("file")
        if not isinstance(file_value, str) or not file_value:
            continue
        caption = html.escape(str(entry.get("caption", image_id)))
        path = base / file_value
        users = used_by(storyboard, file_value)
        usage = f"used by {', '.join(users)}" if users else "unused"
        usage_attr = html.escape(usage, quote=True)
        thumb_url = deck_asset_url(path, deck_dir)
        thumbs.append(
            f'<figure class="lib-thumb" data-image-id="{html.escape(image_id, quote=True)}" '
            f'data-file="{html.escape(file_value, quote=True)}" title="{caption}">'
            f'<img src="{thumb_url}" alt="{caption}" loading="lazy">'
            f'<figcaption>{html.escape(image_id)}'
            f'<span class="usage">{html.escape(usage)}</span></figcaption></figure>'
        )
        identity_strip.append(
            f'<figure class="ref-thumb" data-value="{html.escape(file_value, quote=True)}" '
            f'title="{caption}"><img src="{thumb_url}" alt="{caption}" loading="lazy">'
            f'<figcaption>{html.escape(image_id)}</figcaption></figure>'
        )
        if path.is_file() and review_token is not None:
            details.append(_image_detail(
                image_id, entry, path, deck_dir, project_dir,
                shot_options, usage))
    for asset_id, asset in sorted(assets.items()):
        if not isinstance(asset, dict):
            continue
        asset_images = [value for value in asset.get("images", [])
                        if isinstance(value, str)]
        if not asset_images:
            continue
        asset_path = base / asset_images[0]
        if not asset_path.is_file():
            continue
        identity_strip.append(
            f'<figure class="ref-thumb asset-ref" data-value="@{html.escape(str(asset_id), quote=True)}" '
            f'title="Asset: {html.escape(str(asset_id))}">'
            f'<img src="{deck_asset_url(asset_path, deck_dir)}" alt="{html.escape(str(asset_id))}" loading="lazy">'
            f'<figcaption>@{html.escape(str(asset_id))}</figcaption></figure>'
        )

    gallery_html = "".join(thumbs) or '<p class="empty">No images yet.</p>'
    identity_html = "".join(identity_strip)
    details_html = "".join(details)
    controls, script = _controls_and_script(
        review_token, identity_html, aspect_options, default_model)
    page = _page(title, gallery_html, details_html, controls, script)
    output = deck_dir / "images.html"
    output.write_text(page, encoding="utf-8")
    return output


def _image_detail(image_id: str, entry: dict, path: Path, deck_dir: Path,
                  project_dir: Path, shot_options: str, usage: str) -> str:
    safe_id = html.escape(image_id, quote=True)
    usage_attr = html.escape(usage, quote=True)
    preset_options = "".join(
        f'<option value="{html.escape(preset_id, quote=True)}" '
        f'data-prompt="{html.escape(prompt, quote=True)}">{html.escape(label)}</option>'
        for preset_id, label, prompt in REFERENCE_MOTION_PRESETS
    )
    default_prompt = REFERENCE_MOTION_PRESETS[0][2]
    clips = []
    for clip in list_motion_clips(project_dir, image_id):
        clips.append(
            f'<div class="motion-clip" data-motion-file="{html.escape(clip.name, quote=True)}">'
            f'<video controls muted preload="metadata" src="{deck_asset_url(clip, deck_dir)}"></video>'
            f'<div class="scrubber"><input type="range" min="0" max="1" step="0.001" value="1" '
            f'aria-label="Frame timestamp"><output>Loading...</output>'
            f'<button class="action-button extract-button" type="button" data-action="extract-motion-frame" '
            f'data-confirm="false" data-image-id="{safe_id}" '
            f'data-motion-file="{html.escape(clip.name, quote=True)}">Extract frame</button>'
            f'</div></div>'
        )
    clips_html = "".join(clips) or '<p class="empty">No motion clips yet.</p>'
    return (
        f'<div class="image-detail" data-detail-for="{safe_id}" hidden>'
        f'<h3>{html.escape(image_id)} <span class="usage">{html.escape(usage)}</span></h3>'
        f'<img class="detail-preview" src="{deck_asset_url(path, deck_dir)}" alt="{safe_id}">'
        f'<div class="motion-block"><h4>Motion exploration</h4>'
        f'<label>Camera move<select class="motion-preset">{preset_options}</select></label>'
        f'<label class="wide">Motion prompt<textarea class="motion-prompt">{html.escape(default_prompt)}</textarea></label>'
        f'<button class="action-button motion-generate" type="button" data-action="generate-motion" '
        f'data-confirm="true" data-image-id="{safe_id}">Generate motion clip</button>'
        f'<button class="action-button" type="button" data-action="clear-motion-scratch" '
        f'data-confirm="true" data-image-id="{safe_id}">Clear scratch clips</button>'
        f'<div class="motion-clips">{clips_html}</div></div>'
        f'<div class="start-frame-block"><h4>Use as start frame</h4>'
        f'<select class="start-frame-shot">{shot_options}</select>'
        f'<button class="action-button" type="button" data-action="update-video-start-image" '
        f'data-confirm="true" data-image-id="{safe_id}" '
        f'data-file="{html.escape(str(entry.get("file", "")), quote=True)}">Assign to shot</button></div>'
        f'<div class="danger-block"><button class="action-button delete-image" type="button" '
        f'data-action="delete-image" data-confirm="true" data-image-id="{safe_id}" '
        f'data-usage="{usage_attr}">Delete from library</button></div>'
        f'</div>'
    )


def _controls_and_script(review_token: str | None, identity_html: str,
                         aspect_options: str, default_model: str) -> tuple[str, str]:
    if review_token is None:
        controls = (
            '<section class="panel"><p class="empty">Read-only deck: open this '
            'page from the review server to generate images.</p></section>'
        )
        return controls, ""
    controls = f"""
    <aside class="action-panel" aria-live="polite"><strong id="action-status">Checking Studio action status...</strong><pre id="action-output" hidden></pre></aside>
    <section class="panel" aria-labelledby="create-title">
        <div class="panel-head"><div><div class="eyebrow">Create image</div><h2 id="create-title">Generate a new image</h2></div></div>
        <form id="create-form">
            <label class="wide">Mode
                <span class="mode-radios">
                <span><input type="radio" name="create_mode" value="new" checked> New from text</span>
                <span><input type="radio" name="create_mode" value="edit"> Edit selected image</span>
                </span>
            </label>
            <label>Image ID (optional)<input name="image_id" pattern="[a-z0-9][a-z0-9-]*" placeholder="auto"></label>
            <label>Aspect ratio<select name="aspect_ratio">{aspect_options}</select></label>
            <label>Model<input name="model" value="{html.escape(default_model, quote=True)}" spellcheck="false"></label>
            <label class="wide">Identity references (click to toggle)</label>
            <div class="ref-strip">{identity_html}</div>
            <label class="wide">Image prompt<textarea name="image_prompt" required maxlength="20000" placeholder="Describe the image to generate."></textarea></label>
            <button type="submit">Generate image</button>
            <span id="create-status" class="status" aria-live="polite"></span>
        </form>
    </section>
    <section class="panel" aria-labelledby="upload-title">
        <div class="panel-head"><div><div class="eyebrow">Existing artwork</div><h2 id="upload-title">Add image</h2></div></div>
        <form id="upload-form">
            <label>Image ID<input name="image_id" required pattern="[a-z0-9][a-z0-9-]*" placeholder="my-image"></label>
            <label>Caption<input name="caption" required placeholder="What the image shows"></label>
            <label>Aspect ratio<select name="aspect_ratio">{aspect_options}</select></label>
            <label class="wide">Image file<input name="image_file" type="file" required accept="image/png,image/jpeg,image/webp,image/gif,image/avif"></label>
            <button type="submit">Add to library</button>
            <span id="upload-status" class="status" aria-live="polite"></span>
        </form>
    </section>"""
    return controls, _script(review_token)

    details_html = "".join(details)
    controls, script = _controls_and_script(
        review_token, identity_html, aspect_options, default_model)
    page = _page(title, gallery_html, details_html, controls, script)
    output = deck_dir / "images.html"
    output.write_text(page, encoding="utf-8")
    return output


_CSS = """
:root { --ink:#edf6ff; --dim:#8eabc0; --line:#21415a; --cyan:#67d4e8; --danger:#ff9a92; }
* { box-sizing:border-box; } body { margin:0; color:var(--ink); background:#04111e; font:15px/1.5 Avenir Next, Avenir, sans-serif; }
.studio-nav { position:sticky; top:0; z-index:20; border-bottom:1px solid var(--line); background:#04111ef2; } .studio-nav-inner { display:flex; width:min(100% - 40px,1240px); margin:auto; min-height:54px; align-items:stretch; justify-content:space-between; gap:28px; } .studio-home,.studio-nav-links a { display:flex; align-items:center; color:var(--ink); font-size:.74rem; font-weight:800; text-decoration:none; text-transform:uppercase; } .studio-home { color:var(--cyan); } .studio-nav-links { display:flex; align-items:stretch; gap:22px; } .studio-nav-links a[aria-current="page"] { color:var(--cyan); border-bottom:2px solid var(--cyan); }
header, main { width:min(100% - 40px, 1240px); margin:auto; } header { padding:42px 0 12px; } h1,h2 { margin:4px 0; font-family:Georgia,serif; font-weight:600; } .eyebrow { color:var(--cyan); font-size:.72rem; font-weight:800; text-transform:uppercase; }
.gallery { display:grid; grid-template-columns:repeat(auto-fill,minmax(150px,1fr)); gap:12px; margin-top:12px; } .lib-thumb { margin:0; cursor:pointer; border:2px solid transparent; background:#071a2c; } .lib-thumb img { width:100%; aspect-ratio:1; object-fit:cover; display:block; } .lib-thumb.selected { border-color:var(--cyan); } .lib-thumb figcaption { padding:6px 8px; font-size:.72rem; color:var(--dim); overflow-wrap:anywhere; } .lib-thumb .usage { display:block; color:#6f9cbd; }
.detail-preview { max-width:100%; max-height:420px; display:block; } .image-detail { border:1px solid var(--line); background:#081d31; padding:18px; margin-top:16px; } .image-detail h4 { margin:14px 0 6px; color:var(--cyan); } .usage { color:#6f9cbd; font-size:.74rem; }
.panel { margin-top:18px; padding:20px; border:1px solid var(--line); background:#081d31; } .panel-head h2 { margin-bottom:8px; } form { display:grid; gap:12px; } label { display:grid; gap:6px; color:var(--cyan); font-size:.72rem; font-weight:800; text-transform:uppercase; } label.wide { grid-column:1/-1; } input,select,textarea { min-height:38px; padding:8px 10px; color:var(--ink); background:#04111e; border:1px solid #315b7c; font:inherit; } textarea { min-height:110px; resize:vertical; } button { justify-self:start; min-height:38px; padding:8px 14px; color:#04111e; background:var(--cyan); border:0; font-weight:800; cursor:pointer; } button:disabled { cursor:wait; opacity:.5; } .status { color:var(--dim); font-size:.78rem; }
.ref-strip { display:grid; grid-template-columns:repeat(auto-fill,minmax(90px,1fr)); gap:8px; } .ref-thumb { margin:0; cursor:pointer; border:2px solid transparent; } .ref-thumb img { width:100%; aspect-ratio:1; object-fit:cover; display:block; } .ref-thumb.selected { border-color:var(--cyan); } .ref-thumb figcaption { font-size:.66rem; color:var(--dim); text-align:center; overflow-wrap:anywhere; }
.mode-radios { display:flex; gap:18px; text-transform:none; font-weight:400; } .mode-radios input { min-height:0; }
.action-panel { border:1px solid var(--line); background:#081d31; padding:14px 18px; } .action-panel strong { color:var(--cyan); } .action-panel.failed { border-color:var(--danger); } #action-output { color:var(--dim); font-size:.75rem; max-height:160px; overflow:auto; white-space:pre-wrap; }
.motion-clips { display:grid; gap:14px; margin-top:10px; } .motion-clip video { max-width:100%; } .scrubber { display:flex; gap:10px; align-items:center; } .scrubber input[type=range] { flex:1; } .empty { color:var(--dim); } .section-head { display:flex; align-items:baseline; justify-content:space-between; gap:18px; margin-top:24px; } #gallery-filter { max-width:280px; }
"""

_PAGE_TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Images / @@TITLE@@</title>
<style>@@CSS@@</style></head>
<body>@@NAV@@<header><div class="eyebrow">Studio / Image Library</div><h1>Images</h1></header>
<main>@@CONTROLS@@
<section aria-labelledby="gallery-title"><div class="section-head"><h2 id="gallery-title">Library</h2><input id="gallery-filter" placeholder="Filter by id or caption..."></div>
<div class="gallery">@@GALLERY@@</div></section>
@@DETAILS@@
</main>
@@SCRIPT@@</body></html>
"""


def _page(title: str, gallery_html: str, details_html: str,
          controls: str, script: str) -> str:
    return (_PAGE_TEMPLATE
            .replace("@@TITLE@@", title)
            .replace("@@CSS@@", _CSS)
            .replace("@@NAV@@", _studio_navigation("images"))
            .replace("@@CONTROLS@@", controls)
            .replace("@@GALLERY@@", gallery_html)
            .replace("@@DETAILS@@", details_html)
            .replace("@@SCRIPT@@", script))


_SCRIPT_TEMPLATE = (
"""
const studioToken = __TOKEN__;
const actionPanel = document.querySelector('.action-panel');
const actionStatus = document.querySelector('#action-status');
const actionOutput = document.querySelector('#action-output');

function setBusy(value) {
    document.querySelectorAll('.action-button').forEach(button => {
        button.disabled = value;
    });
}
function presentJob(job) {
    actionPanel.classList.toggle('failed', job.status === 'failed');
    if (job.status === 'idle') { actionStatus.textContent = 'Ready.'; return; }
    const label = (job.action || 'Studio action').replaceAll('-', ' ');
    actionStatus.textContent = job.status === 'running' ? label + ' is running...' :
        job.status === 'succeeded' ? label + ' completed.' : label + ' failed.';
    if (job.output) { actionOutput.textContent = job.output; actionOutput.hidden = false; }
}
async function fetchJobStatus() {
    const response = await fetch('/api/actions/current',
        {headers: {'X-Review-Token': studioToken}});
    const job = await response.json();
    if (!response.ok) throw new Error(job.error || 'HTTP ' + response.status);
    presentJob(job);
    if (job.status === 'running') {
        setTimeout(fetchJobStatus, 1000);
    } else if (job.status === 'succeeded') {
        location.reload();
    }
}
async function submitAction(payload, runningLabel) {
    setBusy(true);
    actionStatus.textContent = runningLabel;
    actionOutput.hidden = true;
    try {
        const response = await fetch('/api/actions', {method: 'POST',
            headers: {'Content-Type': 'application/json', 'X-Review-Token': studioToken},
            body: JSON.stringify(payload)});
        const job = await response.json();
        if (!response.ok) throw new Error(job.error || 'Action failed');
        presentJob(job);
        setTimeout(fetchJobStatus, 600);
    } catch (error) {
        actionPanel.classList.add('failed');
        actionStatus.textContent = 'Could not start Studio action.';
        actionOutput.textContent = error.message;
        actionOutput.hidden = false;
        setBusy(false);
    }
}

// --- gallery selection ---
const thumbs = [...document.querySelectorAll('.lib-thumb')];
let workingId = null;
function selectThumb(thumb) {
    thumbs.forEach(item => item.classList.toggle('selected', item === thumb));
    workingId = thumb ? thumb.dataset.imageId : null;
    document.querySelectorAll('.image-detail').forEach(detail => {
        detail.hidden = detail.dataset.detailFor !== workingId;
    });
    const url = new URL(window.location.href);
    if (workingId) url.searchParams.set('image', workingId);
    else url.searchParams.delete('image');
    window.history.replaceState(null, '', url);
}
thumbs.forEach(thumb => thumb.addEventListener('click', () => selectThumb(thumb)));
const requested = new URLSearchParams(window.location.search).get('image');
selectThumb(thumbs.find(thumb => thumb.dataset.imageId === requested) || thumbs[0] || null);
document.querySelector('#gallery-filter').addEventListener('input', event => {
    const needle = event.target.value.toLowerCase();
    thumbs.forEach(thumb => {
        const match = thumb.textContent.toLowerCase().includes(needle);
        thumb.style.display = match ? '' : 'none';
    });
});

// --- identity reference toggles ---
document.querySelectorAll('.ref-thumb').forEach(thumb => {
    thumb.addEventListener('click', () => {
        thumb.classList.toggle('selected');
    });
});

// --- motion preset -> prompt fill, scrubbers ---
document.querySelectorAll('.image-detail').forEach(detail => {
    const preset = detail.querySelector('.motion-preset');
    const prompt = detail.querySelector('.motion-prompt');
    preset.addEventListener('change', () => {
        prompt.value = preset.selectedOptions[0].dataset.prompt;
    });
    detail.querySelectorAll('.motion-clip').forEach(clip => {
        const video = clip.querySelector('video');
        const slider = clip.querySelector('input[type=range]');
        const output = clip.querySelector('output');
        const showTime = () => { output.value = Number(slider.value).toFixed(3) + ' s'; };
        video.addEventListener('loadedmetadata', () => {
            const last = Math.max(0, video.duration - (1 / 24));
            slider.max = last.toFixed(6);
            slider.value = last.toFixed(6);
            video.currentTime = last;
            showTime();
        });
        slider.addEventListener('input', () => {
            video.pause();
            video.currentTime = Number(slider.value);
            showTime();
        });
    });
});
"""
+
"""
// --- generic action buttons ---
document.querySelectorAll('.action-button').forEach(button => {
    button.addEventListener('click', () => {
        if (button.dataset.confirm === 'true') {
            const usage = button.dataset.usage;
            const extra = usage && button.dataset.action === 'delete-image' &&
                !usage.startsWith('unused') ? ' It is ' + usage + '.' : '';
            if (!confirm(button.textContent + '.' + extra + ' Continue?')) return;
        }
        const payload = {action: button.dataset.action,
            image_id: button.dataset.imageId};
        if (button.dataset.action === 'generate-motion') {
            const detail = button.closest('.image-detail');
            payload.motion_prompt = detail.querySelector('.motion-prompt').value;
        }
        if (button.dataset.action === 'extract-motion-frame') {
            const clip = button.closest('.motion-clip');
            payload.motion_file = button.dataset.motionFile;
            payload.frame_timestamp = Number(clip.querySelector('input[type=range]').value);
        }
        if (button.dataset.action === 'update-video-start-image') {
            const detail = button.closest('.image-detail');
            payload.shot_id = detail.querySelector('.start-frame-shot').value;
            payload.start_image = button.dataset.file;
        }
        submitAction(payload, button.textContent + '...');
    });
});

// --- create form ---
const createForm = document.querySelector('#create-form');
createForm.addEventListener('submit', event => {
    event.preventDefault();
    if (!confirm('Generate one paid image? Continue?')) return;
    const mode = createForm.elements.create_mode.value;
    const refs = [...document.querySelectorAll('.ref-thumb.selected')]
        .map(thumb => thumb.dataset.value);
    const working = thumbs.find(thumb => thumb.classList.contains('selected'));
    const payload = {action: 'create-image',
        image_prompt: createForm.elements.image_prompt.value,
        aspect_ratio: createForm.elements.aspect_ratio.value,
        model: createForm.elements.model.value.trim() || undefined,
        reference_images: refs.length ? refs : undefined};
    const explicitId = createForm.elements.image_id.value.trim();
    if (explicitId) payload.image_id = explicitId;
    if (mode === 'edit') {
        if (!working) { alert('Select an image in the gallery first.'); return; }
        payload.source_image = working.dataset.file;
    }
    submitAction(payload, 'Generating image...');
});

// --- upload form ---
const uploadForm = document.querySelector('#upload-form');
uploadForm.addEventListener('submit', async event => {
    event.preventDefault();
    const file = uploadForm.elements.image_file.files[0];
    if (!file) return;
    const data = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.addEventListener('load', () => resolve(reader.result));
        reader.addEventListener('error', () => reject(new Error('Could not read the file.')));
        reader.readAsDataURL(file);
    });
    try {
        document.querySelector('#upload-status').textContent = 'Adding image...';
        await submitAction({action: 'upload-image',
            image_id: uploadForm.elements.image_id.value.trim(),
            caption: uploadForm.elements.caption.value,
            aspect_ratio: uploadForm.elements.aspect_ratio.value,
            image_data: data}, 'Adding image...');
    } catch (error) {
        document.querySelector('#upload-status').textContent = error.message;
        setBusy(false);
    }
});
"""


)


def _script(review_token: str | None) -> str:
    if review_token is None:
        return ""
    return ("<script>\n"
            + _SCRIPT_TEMPLATE.replace("__TOKEN__", json.dumps(review_token))
            + "\n</script>")




