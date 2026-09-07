# Cost, time and model selection (BOM)

## Default workhorse models (verified live 2026-09-07)

| Stage | Model | Price (live SKU) | Constraints |
|---|---|---|---|
| Start images | `bytedance-seed/seedream-5-0-lite` | $0.035 flat / image (2K, any ratio) | 2K/4K tiers, 16:9 supported |
| Video clips | `google/veo-3.1-lite` | $0.08/s @1080p w/ audio; $0.05/s @720p w/ audio; $0.03–0.05/s without | **4/6/8 s only**; 16:9, 9:16; first/last-frame i2v |

Fall back / step up (see the repo's model-comparison docs for the full menu):
draft in bulk → `bytedance/seedance-1-5-pro`; flagship quality →
`google/veo-3.1` ($0.40/s w/ audio) or `minimax/hailuo-3` ($0.13/s @2K);
per-image flagship → `openai/gpt-image-2` high ($0.13).

**Prices drift. Always re-verify live before writing a BOM** (Stage 4 of the
pipeline) and stamp the check date on the BOM.

## Live verification commands

```bash
curl -s https://openrouter.ai/api/v1/videos/models | jq '.data[] | select(.id=="google/veo-3.1-lite")'
curl -s https://openrouter.ai/api/v1/images/models/bytedance-seed/seedream-5-0-lite/endpoints
```

Check: `pricing_skus`, `supported_durations`, `supported_resolutions`,
`supported_aspect_ratios`, `supported_frame_images`. Adjust the storyboard to
match (trim durations, change resolution) **before** costing.

## BOM structure (`bom.md`)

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
