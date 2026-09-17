"""Bill-of-materials page."""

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
from studio.shared import _studio_navigation, deck_asset_url, log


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
