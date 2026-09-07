# BOM — "The Repairman: The Mark III Beacon Job"

Bill of materials with estimated time and cost for generating the full 11-shot
storyboard, using the **default workhorse models** recommended in the docs:

| Stage | Model | Unit price (live `pricing_skus`, 2026-09-07) |
|---|---|---|
| Start images | `bytedance-seed/seedream-5-0-lite` | $0.035 flat per image (2K, any aspect) |
| Video clips | `bytedance/seedance-2.0` | ≈ $0.19/s @1080p · ≈ $0.06/s @720p with audio (token-based estimates — verify via `usage.cost`) |

Workhorse video config: **1080p, 16:9, audio on, image-to-video (first frame)**.

> Model constraints applied: seedance-2.0 supports **4–15 s** clips; durations
> follow the restored dialogue in `storyboard.json` (speech-bearing shots run
> 10/12/15 s, inserts stay at 8 s; film runs 107 s). Resolutions:
> 480p/720p/1080p (+4K); aspects include 16:9 and 9:16.

## Per-shot line items

| # | Shot | Dur | Image $ | Video $ (1080p) | Video $ (720p) |
|---|---|---|---|---|---|
| 01 | The Grin | 8 s | 0.035 | 1.52 | 0.48 |
| 02 | I Quit | 10 s | 0.035 | 1.90 | 0.60 |
| 03 | The Contract | 8 s | 0.035 | 1.52 | 0.48 |
| 04 | Burned to Ashes | 8 s | 0.035 | 1.52 | 0.48 |
| 05 | The Duplicate | 10 s | 0.035 | 1.90 | 0.60 |
| 06 | Defeated — The Assignment | 10 s | 0.035 | 1.90 | 0.60 |
| 07 | The Monstrosity on Paper | 15 s | 0.035 | 2.85 | 0.90 |
| 08 | Lecture Forty-four | 12 s | 0.035 | 2.28 | 0.72 |
| 09 | The Detour | 8 s | 0.035 | 1.52 | 0.48 |
| 10 | The Throw and the Warning | 10 s | 0.035 | 1.90 | 0.60 |
| 11 | Down the Hall | 8 s | 0.035 | 1.52 | 0.48 |
| | **Subtotal** | **107 s** | **$0.39** | **$20.33** | **$6.42** |

## Cost summary

| Scenario | Images | Video | Base total | + 20% retake allowance | Grand total |
|---|---|---|---|---|---|
| **Workhorse 1080p** (recommended) | $0.39 | $20.33 | $20.72 | +$4.14 | **≈ $24.86** |
| Budget 720p | $0.39 | $6.42 | $6.81 | +$1.36 | **≈ $8.17** |

Reference points (same 107 s of video): `google/veo-3.1-lite`
($0.08/s @1080p with audio) would cost ≈ $8.56 — cheaper per second, but it
only supports 4/6/8 s clips, which cannot hold the restored dialogue;
`minimax/hailuo-3-max` @768p ($0.08/s, 5–15 s) ≈ $8.56. Seedance 2.0 is
token-billed, so treat the figures above as estimates and reconcile against
the `usage` field of each clip's `.json` sidecar after the run.

## Time estimate (single-threaded, via `run_storyboard.py`)

| Stage | Per unit (est.) | Units | Total (est.) |
|---|---|---|---|
| Start images (seedream-5-0-lite) | 15–45 s | 11 | ≈ 3–8 min |
| Video clips (seedance-2.0, 8–15 s clips) | 1–4 min incl. polling | 11 | ≈ 15–45 min |
| Concat + QC | ~2 min | 1 | ≈ 2 min |
| **Wall clock, serial** | | | **≈ 25–55 min (typ. ~35 min)** |

Running video jobs 3-at-a-time brings the typical wall clock down to
**≈ 12–18 min**. Generation time is server-load dependent; the exact time and
cost of each job are recorded in the `.json` sidecar next to every clip
(`usage` field) and can be reconciled against this BOM after the run.

## Scope notes / exclusions

- One generation attempt per shot; the 20 % retake allowance covers typical
  failed jobs and creative re-rolls of the weakest clips. Re-rolling a single
  clip costs $1.52–$2.85 (1080p) / $0.48–$0.90 (720p) depending on its
  duration.
- Start images are generated once and reused across re-rolls (free to keep).
- Final edit, color/level normalization between clips, titles/credits, and a
  dedicated music track are **not** included (ffmpeg concat of the clips with
  their native audio is).
- Pricing is from the live Models APIs on 2026-09-07 and changes frequently —
  re-check `/api/v1/images/models/.../endpoints` and `/api/v1/videos/models`
  before committing, and verify actual spend via `usage.cost`.
