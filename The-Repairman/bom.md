# BOM — "The Repairman: The Mark III Beacon Job"

Bill of materials with estimated time and cost for generating the full 11-shot
storyboard, using the **default workhorse models** recommended in the docs:

| Stage | Model | Unit price (live `pricing_skus`, 2026-09-07) |
|---|---|---|
| Start images | `bytedance-seed/seedream-5-0-lite` | $0.035 flat per image (2K, any aspect) |
| Video clips | `google/veo-3.1-lite` | $0.08/s @1080p with audio · $0.05/s @720p with audio |

Workhorse video config: **1080p, 16:9, audio on, image-to-video (first frame)**.

> Model constraints applied: Veo 3.1 Lite supports **4/6/8 s clips only**, so
> shot-04 and shot-10 were trimmed from 10 s to 8 s in `storyboard.json`
> (film runs 86 s instead of 90 s). Resolutions: 720p/1080p; aspect: 16:9/9:16.

## Per-shot line items

| # | Shot | Dur | Image $ | Video $ (1080p) | Video $ (720p) |
|---|---|---|---|---|---|
| 01 | The Grin | 8 s | 0.035 | 0.64 | 0.40 |
| 02 | I Quit | 8 s | 0.035 | 0.64 | 0.40 |
| 03 | The Contract | 6 s | 0.035 | 0.48 | 0.30 |
| 04 | Burned to Ashes | 8 s | 0.035 | 0.64 | 0.40 |
| 05 | The Duplicate | 8 s | 0.035 | 0.64 | 0.40 |
| 06 | Defeated — The Assignment | 8 s | 0.035 | 0.64 | 0.40 |
| 07 | The Monstrosity on Paper | 8 s | 0.035 | 0.64 | 0.40 |
| 08 | Lecture Forty-four | 8 s | 0.035 | 0.64 | 0.40 |
| 09 | The Detour | 8 s | 0.035 | 0.64 | 0.40 |
| 10 | The Throw and the Warning | 8 s | 0.035 | 0.64 | 0.40 |
| 11 | Down the Hall | 8 s | 0.035 | 0.64 | 0.40 |
| | **Subtotal** | **86 s** | **$0.39** | **$6.88** | **$4.30** |

## Cost summary

| Scenario | Images | Video | Base total | + 20% retake allowance | Grand total |
|---|---|---|---|---|---|
| **Workhorse 1080p** (recommended) | $0.39 | $6.88 | $7.27 | +$1.45 | **≈ $8.72** |
| Budget 720p | $0.39 | $4.30 | $4.69 | +$0.94 | **≈ $5.62** |

Reference point: the previous default (`minimax/hailuo-3-max` @768p, $0.08/s,
plus `openai/gpt-image-2` high @ ~$0.13/image) would have cost ≈ $8.63 base —
the workhorse models deliver **higher output resolution (1080p) for less money**.

## Time estimate (single-threaded, via `run_storyboard.py`)

| Stage | Per unit (est.) | Units | Total (est.) |
|---|---|---|---|
| Start images (seedream-5-0-lite) | 15–45 s | 11 | ≈ 3–8 min |
| Video clips (veo-3.1-lite) | 1–3 min incl. polling | 11 | ≈ 12–35 min |
| Concat + QC | ~2 min | 1 | ≈ 2 min |
| **Wall clock, serial** | | | **≈ 20–45 min (typ. ~30 min)** |

Running video jobs 3-at-a-time brings the typical wall clock down to
**≈ 12–18 min**. Generation time is server-load dependent; the exact time and
cost of each job are recorded in the `.json` sidecar next to every clip
(`usage` field) and can be reconciled against this BOM after the run.

## Scope notes / exclusions

- One generation attempt per shot; the 20 % retake allowance covers typical
  failed jobs and creative re-rolls of the weakest clips. Re-rolling a single
  8 s clip costs $0.64 (1080p) / $0.40 (720p).
- Start images are generated once and reused across re-rolls (free to keep).
- Final edit, color/level normalization between clips, titles/credits, and a
  dedicated music track are **not** included (ffmpeg concat of the clips with
  their native audio is).
- Pricing is from the live Models APIs on 2026-09-07 and changes frequently —
  re-check `/api/v1/images/models/.../endpoints` and `/api/v1/videos/models`
  before committing, and verify actual spend via `usage.cost`.
