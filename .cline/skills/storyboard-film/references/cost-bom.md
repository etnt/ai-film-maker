# Cost, time and model selection (BOM)

## Default workhorse models (verified live 2026-09-08)

| Stage | Model | Price (live SKU) | Constraints |
|---|---|---|---|
| Start images | `openai/gpt-image-2` | ~$0.033 medium / ~$0.13 high | 16:9 and up to 16 input references; token-billed |
| Video clips | `minimax/hailuo-3` | $0.13/s @2K | 5–15 s; six aspect ratios; first/last-frame i2v; native audio |
| General audio | `openai/gpt-audio-mini` | Token-billed; verify live for the request modalities | Text/audio input and text/audio output; no voice cloning |

Fall back / step up (see the repo's model-comparison docs for the full menu):
draft in bulk → `bytedance/seedance-1-5-pro`; alternate flagship video →
`google/veo-3.1` ($0.40/s w/ audio); lower-cost stills →
`bytedance-seed/seedream-5-0-lite` ($0.035 flat).

`openai/gpt-audio-mini` is the default for general OpenRouter audio tasks. It
does not support voice cloning, so managed recurring-character dialogue stays
on the configured provider; the bundled implementation is Pocket TTS Raven.

**Prices drift. Always re-verify live before writing a BOM** (Stage 4 of the
pipeline) and stamp the check date on the BOM.

## Live verification commands

```bash
curl -s https://openrouter.ai/api/v1/videos/models | jq '.data[] | select(.id=="minimax/hailuo-3")'
curl -s https://openrouter.ai/api/v1/images/models/openai/gpt-image-2/endpoints
curl -s https://openrouter.ai/api/v1/models/openai/gpt-audio-mini/endpoints
```

Check: `pricing_skus`, `supported_durations`, `supported_resolutions`,
`supported_aspect_ratios`, `supported_frame_images`. Adjust the storyboard to
match (trim durations, change resolution) **before** costing.

## Canonical BOM structure (`bom.json`)

`bom.json` is the source of truth for tools and UI. Use JSON numbers for
durations, rates, quantities, percentages, and costs; do not encode units or
currency symbols in numeric fields. `bom.md` is a human-readable rendering of
the same values and must not contain independent estimates.

Required summary contract (schema version 1):

```json
{
   "schema_version": 1,
   "currency": "USD",
   "pricing_verified": "2026-09-08",
   "estimates": {
      "recommended": {
         "scenario": "Workhorse 1080p",
         "base_cost_usd": 38.53,
         "retake_allowance_rate": 0.2,
         "retake_allowance_usd": 7.71,
         "total_usd": 46.24
      },
      "budget": {
         "scenario": "Budget 720p",
         "base_cost_usd": 12.79,
         "retake_allowance_rate": 0.2,
         "retake_allowance_usd": 2.56,
         "total_usd": 15.35
      },
      "serial_time": {
         "min_minutes": 35,
         "max_minutes": 110,
         "typical_minutes": 60
      }
   },
   "line_items": []
}
```

Keep the required keys exactly as shown. Add typed `project`, `models`,
`concurrent_time`, `exclusions`, and per-shot `line_items` when available.
Each line item should identify its shot, duration, quantity/rate inputs, and
calculated costs so totals can be independently checked. After writing both
files, compare every summary total and timing estimate before treating the BOM
as complete.

## Human-readable BOM structure (`bom.md`)

1. **Header**: models + unit prices + verification date; the config
   (resolution, audio, aspect).
2. **Per-shot line items table**: #, title, duration, image $, video $ (each
   priced tier), subtotal row. Video $ = per-second price × duration.
3. **Cost summary**: base total; **+20 % retake allowance** (failed jobs and
   creative re-rolls of weak clips); grand total. One re-roll of an 8 s 1080p
   clip = $0.64; start images are generated once and reused for free.
4. **Reference point**: what the previous/default models would have cost.
5. **Time estimate**: images ≈ 15–45 s each; clips ≈ 1–3 min each incl.
   polling; concat ≈ 2 min. Serial total and a 3-concurrent figure.
6. **Exclusions**: final edit/normalization, titles, music track;
   ffmpeg concat with native audio is included.
7. **Caveat**: verify actual spend via `usage.cost` in each clip's sidecar
   after the run; reconcile against the BOM.

Worked numbers (The-Repairman): 11 images $0.39 + 86 s @ $0.08/s = $6.88 →
base $7.27; with 20 % allowance ≈ **$8.72**. Serial wall clock ≈ 20–45 min.

## Cost discipline

- Always `--dry-run` first; it is free.
- Generate start images once; re-rolls only re-run clips (`--shots shot-NN`).
- Prompt fixes are free; generation is not — audit prompts before generating.
- Failed jobs: check `error` in the poll response before re-submitting.
