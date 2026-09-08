# OpenRouter Image Model Comparison

> Comparison of available image generation models on OpenRouter — best overall quality and best quality-per-price — based on **live data** from the OpenRouter Image Models API (see [openrouter-image-generation-howto.md](./openrouter-image-generation-howto.md) for API usage). 50 models available at time of writing (2026-09-07).

## Important pricing caveat

The endpoints API returns pricing in two forms (as the how-to describes under `pricing` → `unit`):

* **`unit: "image"`** — flat per-image cost (e.g. Seedream, Flux, Recraft)
* **`unit: "token"`** — billed per output-image token (OpenAI, Google, Microsoft). Cost per image = tokens × token price. For these, per-image cost is estimated using standard token counts (e.g. `openai/gpt-image-2` at 1536×864 high quality = 4,175 tokens → 4,175 × $0.00003 = **$0.13**, exactly matching the how-to's documented example, which validates the math).

## The landscape (cheapest → most expensive, per image)

| Model | Est. cost/image | Notes |
|---|---|---|
| `openai/gpt-image-1-mini` | ~$0.003 (med) / ~$0.01 (high) | cheapest usable quality |
| `google/gemini-2.5-flash-image` | ~$0.019 (flex) / ~$0.039 | "Nano Banana 1", cheap editing |
| `openai/gpt-image-2` | ~$0.008 (low) / ~$0.033 (med) / ~$0.13 (high) | quality knob = price knob |
| `qwen/qwen-image-3` | $0.03 (1K **and** 2K!) | flat, resolution-tiered free |
| `google/gemini-3.1-flash-lite-image` | ~$0.034 | budget Nano Banana |
| `recraft/recraft-v4.1` / `recraft/recraft-v4-styles` | $0.035 | |
| `bytedance-seed/seedream-5-0-lite` | $0.035 | |
| `bytedance-seed/seedream-4.5` | $0.04 | proven workhorse |
| `qwen/qwen-image-3-pro` | $0.04 (1K) / $0.075 (2K) | |
| `x-ai/grok-imagine-image-2.0` | $0.04–0.08 (1K–2K, quality tiers) | |
| `bytedance-seed/seedream-5-0-pro` | $0.045 | **flagship at mid price** |
| `google/gemini-3.1-flash-image` (Nano Banana 2) | ~$0.067 (1K–2K) | SOTA editing |
| `black-forest-labs/flux.2-pro` | $0.03 | |
| `black-forest-labs/flux.2-max` | $0.07 | |
| `sourceful/riverflow-v2.5-pro` | $0.13–0.17 (up to 4K) | |
| `google/gemini-3-pro-image` | ~$0.13 (1K–2K) / ~$0.24 (4K) | flex provider: ~$0.067 |
| `openai/gpt-image-1` | ~$0.04 (med) / ~$0.17 (high) | older, superseded by gpt-image-2 |
| `recraft/recraft-v4.1-pro` | $0.21 | design/vector specialist |
| `recraft/*-vector` models | $0.05–0.30 | only option for SVG vectors |

## 🏆 Best overall quality

1. **`bytedance-seed/seedream-5-0-pro`** ($0.045) — ByteDance's flagship; top-tier photorealism and prompt adherence at roughly a third of the price of comparable frontier models. Also the only one of the top tier supporting 4K at no extra cost.
2. **`google/gemini-3-pro-image`** (~$0.13, or ~$0.067 via the `flex` endpoint) — Google's best; exceptional text rendering and 14 reference images for editing workflows.
3. **`google/gemini-3.1-flash-image` / "Nano Banana 2"** (~$0.067) — Google's own description: "Pro-level visual quality at Flash speed." In practice it competes with Gemini 3 Pro Image quality.
4. **`openai/gpt-image-2`** (~$0.13 at high quality) — best-in-class instruction following and text rendering, plus native streaming and `n` up to 10; you pay proportionally less at medium/low quality.
5. **`black-forest-labs/flux.2-max`** ($0.07) — strongest Flux tier, great for photoreal and typography.
6. Special mentions: `recraft/recraft-v4.1-pro` ($0.21) for brand/design work, and the recraft vector models if you need **SVG output**.

## 💰 Best quality-per-price (value picks)

| Pick | Cost | Why |
|---|---|---|
| **`bytedance-seed/seedream-4.5`** | $0.04 | The benchmark value pick — near-flagship quality, 4K support, image editing, at flat per-image pricing |
| **`bytedance-seed/seedream-5-0-lite`** | $0.035 | Newer generation than 4.5 at an even lower price — arguably the single best ratio on the platform |
| **`qwen/qwen-image-3`** | $0.03 (1K & 2K) | Same price at 2K as 1K — excellent for high-res on a budget |
| **`google/gemini-2.5-flash-image`** (flex provider) | ~$0.019 | Cheapest respectable quality + editing; pin `provider.only: ["google-ai-studio/flex"]` |
| **`google/gemini-3.1-flash-image`** (Nano Banana 2) | ~$0.067 | The quality jump vs. 2.5-flash justifies 3.5× the price; still half of Gemini 3 Pro |
| **`openai/gpt-image-2` at `quality: "medium"`** | ~$0.033 | Most of the high-quality tier's accuracy at a quarter of the cost |
| **`black-forest-labs/flux.2-klein-4b`** | $0.014 | Cheapest "real" Flux, fine for drafts/bulk generation |

## Practical recommendation

* **Default workhorse:** `openai/gpt-image-2` at `quality: "medium"` (~$0.033); use `bytedance-seed/seedream-5-0-lite` or `seedream-4.5` for lower-cost flat pricing
* **Best quality regardless of price:** `bytedance-seed/seedream-5-0-pro` → `google/gemini-3-pro-image` → `openai/gpt-image-2` (high)
* **Bulk/draft generation:** `black-forest-labs/flux.2-klein-4b` ($0.014) or `openai/gpt-image-1-mini` (~$0.003–0.01)
* **Image editing / multi-reference:** `google/gemini-3.1-flash-image` (14 refs) or `openai/gpt-image-2` (16 refs)
* **Vector/SVG output:** the `recraft` vector variants (only models that output `image/svg+xml`)

## Reproducing this analysis

Data was pulled live from:

```bash
# All image models with capabilities
curl "https://openrouter.ai/api/v1/images/models"

# Per-endpoint pricing and capabilities for each model
curl "https://openrouter.ai/api/v1/images/models/{model_id}/endpoints"
```

**Caveats:** "Quality" here combines documented capabilities (resolution tiers, reference-image counts, editing, streaming), provider positioning, and the how-to's own benchmark (gpt-image-2 at $0.13) — models were not benchmarked empirically by generating images. Token-based per-image estimates depend on resolution/quality settings; verify exact cost per request via the `usage.cost` field in the API response, and per-model capabilities via the endpoints endpoint as the how-to describes.

Pricing and model availability change frequently — re-check the endpoints API before committing to a model for production use.
