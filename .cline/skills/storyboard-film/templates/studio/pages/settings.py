"""Studio Settings page: project-level model defaults."""

from __future__ import annotations

import html
import json
from pathlib import Path

from migrate_project import DEFAULT_MODELS
from studio.shared import _studio_navigation

MODEL_LABELS = (
    ("image", "Image generation", "openai/gpt-image-2"),
    ("video", "Video generation", "minimax/hailuo-3"),
    ("assist", "Assistant (prompt skills)", "z-ai/glm-5.3-flash"),
)


def create_settings_page(storyboard: dict, base: Path, deck_dir: Path,
                         review_token: str | None = None) -> Path:
    project = storyboard.get("project", {})
    models = project.get("models", {}) \
        if isinstance(project.get("models"), dict) else {}
    title = html.escape(str(project.get("title", "Untitled storyboard")))
    fields = "".join(
        f'<label>{label}<input name="{key}" value="{html.escape(str(models.get(key, default)))}" '
        f'spellcheck="false"></label>'
        for key, label, default in MODEL_LABELS
    )
    controls = ""
    if review_token is not None:
        controls = f"""
    <section class="settings-panel">
        <form id="settings-form">{fields}
            <button type="submit">Save settings</button>
            <span id="settings-status" aria-live="polite"></span>
        </form>
    </section>"""
    else:
        controls = f"""
    <section class="settings-panel"><form id="settings-form">{fields}
        <button type="submit" disabled>Save settings (read-only deck)</button>
    </form></section>"""
    script = _script(review_token)
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Settings / {title}</title>
<style>
:root {{ --ink:#edf6ff; --dim:#8eabc0; --line:#21415a; --cyan:#67d4e8; }}
* {{ box-sizing:border-box; }} body {{ margin:0; color:var(--ink); background:#04111e; font:15px/1.5 Avenir Next, Avenir, sans-serif; }}
.studio-nav {{ position:sticky; top:0; z-index:20; border-bottom:1px solid var(--line); background:#04111ef2; }} .studio-nav-inner {{ display:flex; width:min(100% - 40px,1240px); min-height:54px; margin:auto; align-items:stretch; justify-content:space-between; gap:28px; }} .studio-home,.studio-nav-links a {{ display:flex; align-items:center; color:var(--ink); font-size:.74rem; font-weight:800; text-decoration:none; text-transform:uppercase; }} .studio-home {{ color:var(--cyan); }} .studio-nav-links {{ display:flex; align-items:stretch; gap:28px; }} .studio-nav-links a[aria-current="page"] {{ color:var(--cyan); border-bottom:2px solid var(--cyan); }}
header, main {{ width:min(100% - 40px, 720px); margin:auto; }} header {{ padding:42px 0 12px; }} h1 {{ margin:4px 0; font-family:Georgia,serif; font-weight:600; }}
.settings-panel {{ margin-top:24px; padding:24px; border:1px solid var(--line); background:#081d31; }} form {{ display:grid; gap:14px; }} label {{ display:grid; gap:6px; color:var(--cyan); font-size:.72rem; font-weight:800; text-transform:uppercase; }} input {{ min-height:42px; padding:9px 10px; color:var(--ink); background:#04111e; border:1px solid #315b7c; font:inherit; }} button {{ justify-self:start; min-height:40px; padding:9px 14px; color:#04111e; background:var(--cyan); border:0; font-weight:800; cursor:pointer; }} button:disabled {{ opacity:.4; cursor:not-allowed; }} #settings-status {{ color:var(--dim); font-size:.8rem; }} p.note {{ color:var(--dim); }}
#action-output {{ color:var(--dim); font-size:.75rem; white-space:pre-wrap; }}
</style></head>
<body>{_studio_navigation("settings")}<header><div class="eyebrow" style="color:var(--cyan);font-size:.72rem;font-weight:800;text-transform:uppercase">Studio / Settings</div><h1>Settings</h1></header>
<main>{controls}
<section class="settings-panel"><p class="note">These defaults pre-fill the model selectors on the Images, Assets, and Shot pages, and are used by the CLI when the project does not override them. Per-call overrides remain available everywhere; nothing here changes past renders. The OpenRouter API key stays in your environment (OPENROUTER_API_KEY) and is never stored in the project.</p></section>
</main>
{script}</body></html>
"""
    output = deck_dir / "settings.html"
    output.write_text(page, encoding="utf-8")
    return output


def _script(review_token: str | None) -> str:
    if review_token is None:
        return ""
    token_json = json.dumps(review_token)
    return f"""<script>
const studioToken = {token_json};
const form = document.querySelector('#settings-form');
const status = document.querySelector('#settings-status');
async function submitSettings() {{
    const payload = {{action: 'update-settings', settings: {{
        image: form.elements.image.value.trim(),
        video: form.elements.video.value.trim(),
        assist: form.elements.assist.value.trim(),
    }}}};
    const response = await fetch('/api/actions', {{method: 'POST',
        headers: {{'Content-Type': 'application/json', 'X-Review-Token': studioToken}},
        body: JSON.stringify(payload)}});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'Settings update failed');
    return result;
}}
form.addEventListener('submit', async event => {{
    event.preventDefault();
    try {{
        status.textContent = 'Saving settings...';
        await submitSettings();
        status.textContent = 'Settings saved.';
    }} catch (error) {{
        status.textContent = error.message;
    }}
}});
(function poll() {{
    fetch('/api/actions/current', {{headers: {{'X-Review-Token': studioToken}}}})
        .then(response => response.json())
        .then(job => {{ if (job.status === 'running') status.textContent = 'Working...'; }})
        .catch(() => {{}})
        .finally(() => setTimeout(poll, 2000));
}})();
</script>"""
