"""Studio Assets page: characters, items, voices, and asset image production."""

from __future__ import annotations

import html
import json
from pathlib import Path

from asset_library import bound_shots
from studio.shared import _studio_navigation, deck_asset_url


def create_assets_page(storyboard: dict, base: Path, deck_dir: Path,
                       review_token: str | None = None) -> Path:
    project = storyboard.get("project", {})
    assets = project.get("assets", {}) \
        if isinstance(project.get("assets"), dict) else {}
    title = html.escape(str(project.get("title", "Untitled storyboard")))

    characters: list[str] = []
    items: list[str] = []
    details: list[str] = []
    for asset_id in sorted(assets):
        asset = assets[asset_id] if isinstance(assets[asset_id], dict) else {}
        kind = str(asset.get("kind", "item"))
        users = bound_shots(storyboard, asset_id)
        usage = f"used by {', '.join(users)}" if users else "unused"
        voice = asset.get("voice", {}) if isinstance(asset.get("voice"), dict) else {}
        voice_label = "voice bound" if voice.get("reference_audio") else "no voice"
        safe_id = html.escape(asset_id, quote=True)
        images = [value for value in asset.get("images", [])
                  if isinstance(value, str)]
        thumb_url = deck_asset_url(base / images[0], deck_dir) \
            if images and (base / images[0]).is_file() else ""
        image_tag = (f'<img src="{thumb_url}" alt="{safe_id}" loading="lazy">'
                     if thumb_url else '<div class="missing">No image</div>')
        card = (
            f'<figure class="asset-card" data-asset-id="{safe_id}" '
            f'data-kind="{html.escape(kind, quote=True)}">'
            f'{image_tag}'
            f'<figcaption><strong>{html.escape(str(asset.get("name", asset_id)))}</strong>'
            f'<span>{html.escape(kind)} / {html.escape(voice_label)}</span>'
            f'<span class="usage">{html.escape(usage)}</span></figcaption></figure>'
        )
        (characters if kind == "character" else items).append(card)
        if review_token is not None:
            details.append(_asset_detail(
                storyboard, asset_id, asset, images, base, deck_dir,
                users, voice))

    characters_html = "".join(characters) or '<p class="empty">No characters yet.</p>'
    items_html = "".join(items) or '<p class="empty">No items yet.</p>'
    details_html = "".join(details)
    controls, script = _controls_and_script(review_token)
    page = _page(title, characters_html, items_html, details_html,
                 controls, script)
    output = deck_dir / "assets.html"
    output.write_text(page, encoding="utf-8")
    return output


def _asset_detail(storyboard: dict, asset_id: str, asset: dict,
                  images: list, base: Path, deck_dir: Path,
                  users: list, voice: dict) -> str:
    safe_id = html.escape(asset_id, quote=True)
    description = html.escape(str(asset.get("description", "")))
    bound = f"bound by shots: {', '.join(users)}" if users else "not bound to shots"
    image_cards = []
    for file_value in images:
        path = base / file_value
        image_tag = (f'<img src="{deck_asset_url(path, deck_dir)}" loading="lazy">'
                     if path.is_file() else '<div class="missing">missing</div>')
        image_cards.append(
            f'<figure class="asset-image" data-file="{html.escape(file_value, quote=True)}">'
            f'{image_tag}'
            f'<figcaption>{html.escape(Path(file_value).stem)}'
            f'<button class="action-button detach-button" type="button" data-action="detach-image" '
            f'data-confirm="false" data-asset-id="{safe_id}" '
            f'data-file="{html.escape(file_value, quote=True)}">Detach</button></figcaption></figure>'
        )
    images_html = "".join(image_cards) or '<p class="empty">No images attached.</p>'
    voice_block = ""
    if asset.get("kind") == "character":
        reference = html.escape(str(voice.get("reference_audio", "")))
        voice_block = (
            f'<div class="voice-block"><h4>Voice</h4>'
            f'<p class="usage-line">Reference audio: {reference or "none"}</p>'
            f'<button class="action-button" type="button" data-action="unbind-voice" '
            f'data-confirm="true" data-asset-id="{safe_id}">Unbind voice</button>'
            f'<label class="wide">Reference audio (WAV or MP3, max 32 MB)'
            f'<input type="file" accept="audio/wav,audio/mpeg,.wav,.mp3" class="voice-file"></label>'
            f'<button class="action-button" type="button" data-action="bind-voice" '
            f'data-confirm="false" data-asset-id="{safe_id}">Upload + bind voice</button>'
            f'<label class="wide">Test line<input class="voice-test-text" '
            f'placeholder="A short line in character..."></label>'
            f'<button class="action-button" type="button" data-action="test-voice" '
            f'data-confirm="false" data-asset-id="{safe_id}">Test voice</button>'
            f'</div>'
        )
    generate_block = (
        f'<div class="generate-block"><h4>Generate image</h4>'
        f'<label class="wide">Prompt<textarea class="asset-prompt" maxlength="20000" '
        f'placeholder="Describe the new view; this asset\'s images are sent as identity references.">'
        f'</textarea></label>'
        f'<label>Aspect ratio<select class="asset-aspect">'
        f'<option>16:9</option><option>3:4</option><option>4:3</option>'
        f'<option>1:1</option><option>9:16</option></select></label>'
        f'<label>Model<input class="asset-model" spellcheck="false"></label>'
        f'<button class="action-button" type="button" data-action="generate-asset-image" '
        f'data-confirm="true" data-asset-id="{safe_id}">Generate asset image</button>'
        f'<label class="wide">...or upload instead '
        f'<input type="file" accept="image/png,image/jpeg,image/webp,image/gif,image/avif" '
        f'class="asset-upload-file"></label>'
        f'<button class="action-button" type="button" data-action="upload-asset-image" '
        f'data-confirm="false" data-asset-id="{safe_id}">Upload image + attach</button>'
        f'</div>'
    )
    return (
        f'<div class="asset-detail" data-detail-for="{safe_id}" hidden>'
        f'<h3>{html.escape(str(asset.get("name", asset_id)))} '
        f'<span class="usage">{html.escape(bound)}</span></h3>'
        f'<label class="wide detail-description-label">Description</label>'
        f'<textarea class="asset-description" maxlength="20000">{description}</textarea>'
        f'<button class="action-button" type="button" data-action="update-asset" '
        f'data-confirm="false" data-asset-id="{safe_id}">Save description</button>'
        f'<h4>Images</h4><div class="asset-images">{images_html}</div>'
        f'{generate_block}{voice_block}'
        f'<div class="danger-block"><button class="action-button delete-asset" '
        f'type="button" data-action="delete-asset" data-confirm="true" '
        f'data-asset-id="{safe_id}">Delete asset</button></div>'
        f'</div>'
    )


def _controls_and_script(review_token: str | None) -> tuple[str, str]:
    if review_token is None:
        controls = (
            '<section class="panel"><p class="empty">Read-only deck: open this '
            'page from the review server to manage assets.</p></section>'
        )
        return controls, ""
    controls = f"""
    <aside class="action-panel" aria-live="polite"><strong id="action-status">Checking Studio action status...</strong><pre id="action-output" hidden></pre></aside>
    <section class="panel" aria-labelledby="create-title">
        <div class="panel-head"><div><div class="eyebrow">New asset</div><h2 id="create-title">Add an asset</h2></div></div>
        <form id="create-form">
            <label>Asset ID<input name="asset_id" required pattern="[A-Za-z0-9][A-Za-z0-9_-]*" placeholder="detective"></label>
            <label>Kind<select name="kind"><option value="character">character</option><option value="item">item</option></select></label>
            <label class="wide">Description<textarea name="description" required maxlength="20000" placeholder="Who or what this asset is, in one inspectable paragraph."></textarea></label>
            <button type="submit">Create asset</button>
            <span id="create-status" class="status" aria-live="polite"></span>
        </form>
    </section>"""
    return controls, _script(review_token)


_CSS = """
:root { --ink:#edf6ff; --dim:#8eabc0; --line:#21415a; --cyan:#67d4e8; --danger:#ff9a92; }
* { box-sizing:border-box; } body { margin:0; color:var(--ink); background:#04111e; font:15px/1.5 Avenir Next, Avenir, sans-serif; }
.studio-nav { position:sticky; top:0; z-index:20; border-bottom:1px solid var(--line); background:#04111ef2; } .studio-nav-inner { display:flex; width:min(100% - 40px,1240px); margin:auto; min-height:54px; align-items:stretch; justify-content:space-between; gap:28px; } .studio-home,.studio-nav-links a { display:flex; align-items:center; color:var(--ink); font-size:.74rem; font-weight:800; text-decoration:none; text-transform:uppercase; } .studio-home { color:var(--cyan); } .studio-nav-links { display:flex; align-items:stretch; gap:22px; } .studio-nav-links a[aria-current="page"] { color:var(--cyan); border-bottom:2px solid var(--cyan); }
header, main { width:min(100% - 40px, 1240px); margin:auto; } header { padding:42px 0 12px; } h1,h2,h3,h4 { margin:4px 0; font-family:Georgia,serif; font-weight:600; } .eyebrow { color:var(--cyan); font-size:.72rem; font-weight:800; text-transform:uppercase; }
.asset-row { display:grid; grid-template-columns:repeat(auto-fill,minmax(180px,1fr)); gap:12px; margin-top:12px; } .asset-card { margin:0; cursor:pointer; border:2px solid transparent; background:#071a2c; } .asset-card img, .asset-card .missing { width:100%; aspect-ratio:1; object-fit:cover; display:block; } .asset-card .missing { display:grid; place-items:center; color:var(--dim); } .asset-card.selected { border-color:var(--cyan); } .asset-card figcaption { padding:6px 8px; font-size:.72rem; color:var(--dim); display:grid; gap:2px; overflow-wrap:anywhere; } .asset-card .usage { color:#6f9cbd; }
.panel { margin-top:18px; padding:20px; border:1px solid var(--line); background:#081d31; } form { display:grid; gap:12px; } label { display:grid; gap:6px; color:var(--cyan); font-size:.72rem; font-weight:800; text-transform:uppercase; } label.wide { grid-column:1/-1; } input,select,textarea { min-height:38px; padding:8px 10px; color:var(--ink); background:#04111e; border:1px solid #315b7c; font:inherit; } textarea { min-height:100px; resize:vertical; } .asset-description { min-height:90px; } button { justify-self:start; min-height:36px; padding:8px 12px; color:#04111e; background:var(--cyan); border:0; font-weight:800; cursor:pointer; } button:disabled { cursor:wait; opacity:.5; } .status { color:var(--dim); font-size:.78rem; }
.asset-detail { border:1px solid var(--line); background:#081d31; padding:18px; margin-top:16px; } .asset-detail h4 { margin:16px 0 6px; color:var(--cyan); } .usage { color:#6f9cbd; font-size:.74rem; font-weight:400; } .usage-line { color:var(--dim); font-size:.8rem; }
.asset-images { display:grid; grid-template-columns:repeat(auto-fill,minmax(140px,1fr)); gap:10px; } .asset-image { margin:0; background:#04111e; border:1px solid var(--line); } .asset-image img { width:100%; aspect-ratio:1; object-fit:cover; display:block; } .asset-image .missing { aspect-ratio:1; display:grid; place-items:center; color:var(--dim); } .asset-image figcaption { padding:6px; font-size:.7rem; color:var(--dim); display:grid; gap:4px; overflow-wrap:anywhere; } .asset-image .detach-button { min-height:28px; padding:4px 8px; font-size:.7rem; }
.danger-block { margin-top:16px; } .action-panel { border:1px solid var(--line); background:#081d31; padding:14px 18px; } .action-panel strong { color:var(--cyan); } .action-panel.failed { border-color:var(--danger); } #action-output { color:var(--dim); font-size:.75rem; max-height:160px; overflow:auto; white-space:pre-wrap; }
"""


_PAGE_TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Assets / @@TITLE@@</title>
<style>@@CSS@@</style></head>
<body>@@NAV@@<header><div class="eyebrow">Studio / Asset handling</div><h1>Assets</h1></header>
<main>@@CONTROLS@@
<section aria-labelledby="characters-title"><h2 id="characters-title">Characters</h2>
<div class="asset-row">@@CHARACTERS@@</div></section>
<section aria-labelledby="items-title"><h2 id="items-title">Items</h2>
<div class="asset-row">@@ITEMS@@</div></section>
@@DETAILS@@
</main>
@@SCRIPT@@</body></html>
"""


def _page(title: str, characters_html: str, items_html: str,
          details_html: str, controls: str, script: str) -> str:
    return (_PAGE_TEMPLATE
            .replace("@@TITLE@@", title)
            .replace("@@CSS@@", _CSS)
            .replace("@@NAV@@", _studio_navigation("assets"))
            .replace("@@CONTROLS@@", controls)
            .replace("@@CHARACTERS@@", characters_html)
            .replace("@@ITEMS@@", items_html)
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

// --- asset card selection ---
const cards = [...document.querySelectorAll('.asset-card')];
function selectCard(card) {
    cards.forEach(item => item.classList.toggle('selected', item === card));
    const id = card ? card.dataset.assetId : null;
    document.querySelectorAll('.asset-detail').forEach(detail => {
        detail.hidden = detail.dataset.detailFor !== id;
    });
}
cards.forEach(card => card.addEventListener('click', () => selectCard(card)));
selectCard(cards[0] || null);
"""
+
"""
// --- generic action buttons ---
document.querySelectorAll('.action-button').forEach(button => {
    button.addEventListener('click', async () => {
        if (button.dataset.confirm === 'true' &&
                !confirm(button.textContent + '. Continue?')) return;
        const payload = {action: button.dataset.action,
            asset_id: button.dataset.assetId};
        const detail = button.closest('.asset-detail');
        if (button.dataset.action === 'update-asset') {
            payload.description = detail.querySelector('.asset-description').value;
        }
        if (button.dataset.action === 'detach-image') {
            payload.file = button.dataset.file;
        }
        if (button.dataset.action === 'generate-asset-image') {
            payload.image_prompt = detail.querySelector('.asset-prompt').value;
            payload.aspect_ratio = detail.querySelector('.asset-aspect').value;
            payload.model = detail.querySelector('.asset-model').value.trim() || undefined;
        }
        if (button.dataset.action === 'upload-asset-image') {
            const file = detail.querySelector('.asset-upload-file').files[0];
            if (!file) { alert('Choose an image file first.'); return; }
            const data = await new Promise((resolve, reject) => {
                const reader = new FileReader();
                reader.addEventListener('load', () => resolve(reader.result));
                reader.addEventListener('error', () => reject(new Error('Could not read the file.')));
                reader.readAsDataURL(file);
            });
            payload.image_data = data;
            payload.caption = (detail.querySelector('.asset-prompt').value ||
                detail.querySelector('.asset-description').value).split('\\n')[0] || 'Asset image';
        }
        if (button.dataset.action === 'bind-voice') {
            const file = detail.querySelector('.voice-file').files[0];
            if (!file) { alert('Choose a WAV or MP3 file first.'); return; }
            const data = await new Promise((resolve, reject) => {
                const reader = new FileReader();
                reader.addEventListener('load', () => resolve(reader.result));
                reader.addEventListener('error', () => reject(new Error('Could not read the file.')));
                reader.readAsDataURL(file);
            });
            payload.voice_audio_data = data;
        }
        if (button.dataset.action === 'test-voice') {
            payload.voice_text = detail.querySelector('.voice-test-text').value;
        }
        await submitAction(payload, button.textContent + '...');
    });
});

// --- create form ---
const createForm = document.querySelector('#create-form');
createForm.addEventListener('submit', event => {
    event.preventDefault();
    const payload = {action: 'create-asset',
        asset_id: createForm.elements.asset_id.value.trim(),
        kind: createForm.elements.kind.value,
        description: createForm.elements.description.value};
    submitAction(payload, 'Creating asset...');
});
"""
)


def _script(review_token: str | None) -> str:
    if review_token is None:
        return ""
    return ("<script>\n"
            + _SCRIPT_TEMPLATE.replace("__TOKEN__", json.dumps(review_token))
            + "\n</script>")




