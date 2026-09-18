"""Deck assembly: renders every Studio page."""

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
from studio.pages.assets import create_assets_page
from studio.pages.bom import create_studio_bom_page
from studio.pages.front import create_studio_index
from studio.pages.images import create_images_page
from studio.pages.panels import (
    _deck_video_references, _deck_visual_assets, deck_audio_section,
    deck_review_script, deck_shot_actions,
)
from studio.pages.references import create_reference_library_page
from studio.pages.settings import create_settings_page
from studio.shared import (
    _studio_shot_state, deck_asset_url, die, log, read_prompt_file,
)
from migrate_project import ensure_migrated


def create_deck(storyboard: dict, base: Path, deck_dir: Path,
                selected: set[str] | None,
                review_token: str | None = None) -> None:
        """Create one navigable HTML page per shot using its start image and
    video prompt, plus a production index. Honors --shots."""
        storyboard = ensure_migrated(storyboard, deck_dir.parent)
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
        create_images_page(storyboard, base, deck_dir, review_token)
        create_assets_page(storyboard, base, deck_dir, review_token)
        create_settings_page(storyboard, base, deck_dir, review_token)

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


# v2 name for the deck assembly entry point.
render_deck = create_deck
