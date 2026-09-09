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
  python3 run_storyboard.py --image-model bytedance-seed/seedream-5.0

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
import subprocess
import sys
import textwrap
import time
import urllib.parse
import urllib.request
from pathlib import Path

from storyboard_audio import (
    StoryboardAudioError,
    generate_dialogue_audio,
    raven_profile_for_storyboard,
    validate_storyboard_audio,
)
from storyboard_media import build_shot_mix, mux_shot_video
from storyboard_review import serve_review_deck
from voice_providers.pocket_tts_raven import (
    PocketTtsRavenProvider,
    load_raven_installation,
)

IMAGES_API_URL = "https://openrouter.ai/api/v1/images"
DEFAULT_IMAGE_MODEL = "openai/gpt-image-2"
DEFAULT_IMAGE_QUALITY = "medium"
DEFAULT_VIDEO_MODEL = "minimax/hailuo-3"


def die(message: str, code: int = 1) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(code)


def log(message: str) -> None:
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
document.querySelector('#render-mix').addEventListener('click', async () => {{
    const button = document.querySelector('#render-mix');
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
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || `HTTP ${{response.status}}`);
        const video = document.querySelector('#final-video');
        if (video && result.final_url) {{
            video.src = `${{result.final_url}}?review=${{Date.now()}}`;
            video.load();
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
    duration = float(shot.get("video", {}).get("duration", 0))
    for line in dialogue:
        output = (base / line["output_file"]).resolve()
        cached = output.is_file() and output.with_suffix(".json").is_file()
        character = str(line.get("character", "Unknown"))
        voice_id = voices.get(character, {}).get("voice_id", "unassigned")
        player = (f'<audio controls preload="metadata" '
                  f'src="{deck_asset_url(output, deck_dir)}"></audio>'
                  if output.is_file() else "")
        lines.append(
            '<li class="dialogue-line">'
            f'<div class="line-meta"><strong>{html.escape(character)}</strong>'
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
    mix_player = (f'<audio controls preload="metadata" '
                  f'src="{deck_asset_url(mix, deck_dir)}"></audio>'
                  if mix_ready and mix is not None else "")
    final_player = (
        f'<video id="final-video" controls preload="metadata" '
        f'src="{deck_asset_url(final, deck_dir)}"></video>'
        if final_ready and final is not None else ""
    )
    review_controls = (
        '<div class="render-actions"><button id="render-mix" type="button">Render mix</button>'
        '<span id="render-status" class="render-status" aria-live="polite">Adjust layers, then render.</span></div>'
        if review_token is not None else ""
    )
    if not lines and not mix_ready and not final_ready:
        return ""
    return (
        '<section class="audio-review"><h2>Dialogue &amp; audio</h2>'
        f'<ul>{"".join(lines)}</ul>'
        '<div class="media-status">'
        f'<span>Mix {"ready" if mix_ready else "missing"}</span>'
        f'<span>Final clip {"ready" if final_ready else "missing"}</span>'
        f'</div>{mix_player}{review_controls}{final_player}</section>'
    )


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
        video prompt. Honors --shots and requires start images to exist."""
        shots = [shot for shot in storyboard["shots"]
                         if not selected or shot["id"] in selected]
        if not shots:
                die("no shots matched --shots for --create-deck")

        deck_dir.mkdir(parents=True, exist_ok=True)
        project_title = storyboard.get("project", {}).get(
                "title", "Untitled storyboard")

        for index, shot in enumerate(shots):
                image_path = base / shot["start_image"]["output_file"]
                if not image_path.exists():
                        die(f"start image missing for deck: {image_path} "
                                "(generate images first)")

                video_cfg = shot["video"]
                prompt = read_prompt_file(base / video_cfg["prompt_file"])
                image_url = deck_asset_url(image_path, deck_dir)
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
                review_script = deck_review_script(shot["id"], review_token)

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
        .audio-review ul {{ display: grid; gap: 12px; margin: 0; padding: 0; list-style: none; }}
        .dialogue-line, .audio-layer {{ padding: 14px 16px; border-left: 3px solid #43a7ce; background: #081d31; }}
        .audio-layer {{ border-left-color: #d6a84b; }}
        .dialogue-line p {{ margin: 8px 0; color: #e8f1ff; font: 1rem/1.5 Georgia, serif; }}
        .line-meta, .media-status {{ display: flex; flex-wrap: wrap; gap: 8px 16px; color: #84b8df; font-size: 0.78rem; }}
        .asset-status {{ color: #7fa5c1; font-size: 0.78rem; }}
        .media-status {{ margin: 14px 0 10px; padding-top: 12px; border-top: 1px solid #244664; }}
        audio {{ width: 100%; height: 34px; margin-top: 10px; }}
        video {{ display: block; width: 100%; margin-top: 16px; background: #020914; border: 1px solid #315b7c; }}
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
        @media (max-width: 850px) {{
            header {{ align-items: flex-start; flex-direction: column; padding-block: 20px; }}
            main {{ grid-template-columns: 1fr; padding-top: 22px; }}
            img {{ max-height: none; }}
            .layer-controls {{ grid-template-columns: 1fr 1fr; }}
            .layer-controls label:first-child {{ grid-column: 1 / -1; }}
            .acoustic-controls {{ grid-template-columns: 1fr; }}
        }}
        @media (max-width: 520px) {{
            header, main {{ width: min(100% - 24px, 1500px); }}
            nav {{ width: 100%; }} nav a, nav span {{ flex: 1; min-width: 0; }}
        }}
    </style>
</head>
<body>
    <header>
        <div class="project">{html.escape(project_title)}</div>
        <nav aria-label="Shot navigation">{previous_link}{next_link}</nav>
    </header>
    <main>
        <section class="media-column">
            <figure><img src="{image_url}" alt="Start frame for {html.escape(shot['title'])}"></figure>
            {audio_section}
        </section>
        <article>
            <div class="shot-id">{html.escape(shot['id'])}</div>
            <h1>{html.escape(shot['title'])}</h1>
            <p class="meta">{html.escape(' / '.join(metadata))}</p>
            <p class="synopsis">{html.escape(shot.get('synopsis', ''))}</p>
            <h2>Video description</h2>
            <pre>{html.escape(prompt.rstrip())}</pre>
        </article>
    </main>
    {review_script}
</body>
</html>
"""
                output_path = deck_dir / f"{shot['id']}.html"
                output_path.write_text(page, encoding="utf-8")
                log(f"deck page saved: {output_path}")

        first_page = deck_dir / f"{shots[0]['id']}.html"
        log(f"deck ready: {first_page}")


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
                               image_model: str | None = None) -> None:
    """Generate the project's canonical reference anchor images if missing.

    `image_model` (optional) overrides each entry's 'model' from the JSON.
    """
    refs_cfg = storyboard.get("project", {}).get("reference_images", {})
    for key, entry in refs_cfg.items():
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


def generate_start_image(shot: dict, api_key: str, base: Path,
                         reference_images: dict, force: bool,
                         image_model: str | None = None) -> Path:
    """Generate the shot's start image, with identity-locking references.

    `image_model` (optional) overrides the shot's image 'model' from the JSON.
    """
    image_cfg = shot["start_image"]
    out_path = base / image_cfg["output_file"]
    if out_path.exists() and not force:
        log(f"[{shot['id']}] start image exists: {out_path}")
        return out_path

    prompt = (base / image_cfg["prompt_file"]).read_text(encoding="utf-8")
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


def render_clip(shot: dict, base: Path, video_args: list[str], dry_run: bool,
                video_model: str | None = None, video_duration: int | None = None,
                video_resolution: str | None = None,
                video_aspect_ratio: str | None = None) -> bool:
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

    command = [
        sys.executable, str(base / "generate_video.py"),
        "-i", str(base / video_cfg["start_image"]),
        "-f", str(base / video_cfg["prompt_file"]),
        "-o", str(base / video_cfg["output_file"]),
        "-m", video_model or video_cfg.get("model", DEFAULT_VIDEO_MODEL),
    ]
    if duration is not None:
        command += ["--duration", str(duration)]
    if resolution is not None:
        command += ["--resolution", resolution]
    if aspect_ratio is not None:
        command += ["--aspect-ratio", aspect_ratio]
    if not video_cfg.get("audio", True):
        command.append("--no-audio")
    command.extend(video_args)

    log(f"[{shot['id']}] rendering clip -> {video_cfg['output_file']}")
    if not dry_run:
        (base / video_cfg["output_file"]).parent.mkdir(parents=True, exist_ok=True)
    if dry_run:
        print(" ".join(command))
        return True
    try:
        subprocess.run(command, check=True)
    except subprocess.CalledProcessError as exc:
        log(f"[{shot['id']}] ERROR: clip rendering failed with exit code "
            f"{exc.returncode}; the actual cause is printed above by "
            f"generate_video.py.")
        log(f"[{shot['id']}] command was: {' '.join(command)}")
        log(f"[{shot['id']}] the clip was not generated — fix the cause above "
            f"and re-run this shot.")
        return False
    except FileNotFoundError as exc:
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
    parser.add_argument("--play", action="store_true",
                        help="table read-through: print the storyboard shot "
                             "by shot (synopsis, dialogue and audio cues from "
                             "each shot's video prompt) for review, then exit; "
                             "nothing is generated and no API key is needed")
    parser.add_argument("--create-deck", action="store_true",
                        help="create a dark blue HTML review deck in the "
                             "storyboard project's deck/ directory, then exit; "
                             "requires existing start images but no API key")
    parser.add_argument("--review-deck", action="store_true",
                        help="serve an editable local audio review deck that can "
                             "save, remix, and refresh final shot videos")
    parser.add_argument("--review-port", type=int, default=8765, metavar="PORT",
                        help="localhost port for --review-deck (default: 8765)")
    parser.add_argument("--no-open-browser", action="store_true",
                        help="do not open the browser when starting --review-deck")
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
    parser.add_argument("--dry-run", action="store_true",
                        help="print what would be generated, submit nothing")
    parser.add_argument("--fail-fast", action="store_true",
                        help="stop processing further shots after the first "
                             "failure (default: keep going and summarise)")
    args = parser.parse_args(argv)

    api_key = args.api_key or os.environ.get("OPENROUTER_API_KEY")
    if not api_key and not args.dry_run and not args.play \
            and not args.create_deck and not args.review_deck \
            and not args.validate_dialogue \
            and not args.validate_audio \
            and not args.voices_only and not args.audio_only \
            and not args.mix_audio:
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
    selected = set(args.shots.split(",")) if args.shots else None
    managed_shots = selected_managed_shots(storyboard, selected)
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
        except StoryboardAudioError as exc:
            label = "audio" if args.validate_audio else "dialogue"
            die(f"{label} validation failed:\n{exc}")
        line_label = "line" if result.dialogue_count == 1 else "lines"
        voice_label = "voice" if len(result.voice_keys) == 1 else "voices"
        label = "Audio" if args.validate_audio else "Dialogue"
        print(
            f"{label} validation passed: {result.dialogue_count} dialogue "
            f"{line_label}, {len(result.voice_keys)} {voice_label}, "
            f"{len(result.shot_ids)} shot(s)."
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
        )
        return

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
                                   image_model=args.image_model)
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
            log(f"[{shot['id']}] {shot['title']} (references: {n_refs})")
            log(f"  image prompt: {base / shot['start_image']['prompt_file']}")
            log(f"  video prompt: {base / shot['video']['prompt_file']}")
        else:
            generate_start_image(shot, api_key, base, reference_images,
                                 force=args.force_images,
                                 image_model=args.image_model)
        if not args.images_only:
            rendered = render_clip(shot, base,
                               ["--dry-run"] if args.dry_run else [],
                               args.dry_run,
                               video_model=args.video_model,
                               video_duration=args.video_duration,
                               video_resolution=args.video_resolution,
                               video_aspect_ratio=args.video_aspect_ratio)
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
