# OpenRouter Video Model Comparison

> Comparison of available video generation models on OpenRouter — best overall quality and best quality-per-price — based on **live data** from the OpenRouter Video Models API (see [openrouter-video-generation-howto.md](./openrouter-video-generation-howto.md) for API usage). 28 models available at time of writing (2026-09-07).

## Important pricing caveat

`pricing_skus` units differ by model:

* **`duration_seconds*` / `cents_per_*_second*` SKUs** — cost per second of output video, often tiered by resolution and audio. Cost per clip = per-second × duration.
* **`video_tokens` SKUs** (ByteDance Seedance) — billed per video token. Per-second estimates below assume Volcengine's documented Seedance token rates (~4,800 tokens/s @ 480p, ~8,600 @ 720p, ~24,800 @ 1080p) and are marked with `~` — verify actual cost via the `usage.cost` field in the poll response.

All costs below are **per second** at the listed resolution; audio is included where models support it.

## The landscape (cheapest → most expensive, per second)

| Model | Est. $/second | Notes |
|---|---|---|
| `bytedance/seedance-1-5-pro` | ~$0.01–0.03 (480p–1080p) | cheapest real generation; audio support |
| `bytedance/seedance-2.0-mini` | ~$0.03 @720p | 480p/720p only |
| `bytedance/seedance-2.0-fast` | ~$0.04 @720p | speed-optimized |
| `x-ai/grok-imagine-video` | $0.05 (480p) / $0.07 (720p) | +$0.002/image input |
| `heygen/avatar-iv` | $0.05 | talking-avatar specialist |
| `alibaba/wan-2.6` | $0.04 (480p t2v) – $0.15 (1080p i2v) | strong budget pick |
| `google/veo-3.1-lite` | $0.03–0.05 @720p / $0.05–0.08 @1080p | **audio included** |
| `bytedance/seedance-2.0` | ~$0.06 @720p / ~$0.19 @1080p / 4K SKU | audio support |
| `minimax/hailuo-2.3` | $0.0817 @1080p | |
| `alibaba/wan-3.0` | $0.05 (480p) / $0.10 (720p) / $0.20 (1080p) | up to **30s** clips |
| `kwaivgi/kling-v3.0-std` | $0.084 ($0.126 with audio) | |
| `minimax/hailuo-3-max` | $0.05 (480p) / $0.08 (768p) | 5–15s |
| `alibaba/happyhorse-1.1` | $0.0988 (720p) / $0.1278 (1080p) | |
| `bytedance/seedance-2.5` | ~$0.09 @720p | 4–30s, audio |
| `kwaivgi/kling-video-o1` | $0.112 | 5s/10s only |
| `kwaivgi/kling-v3.0-pro` | $0.112 ($0.168 with audio) | |
| `alibaba/wan-2.7` | $0.10 flat (720p–1080p) | 2–10s |
| `runway/gen-4.5` | $0.12 @720p | 2–10s |
| `alibaba/happyhorse-1.0` | $0.0988 (720p) / $0.1694 (1080p) | |
| `x-ai/grok-imagine-video-1.5` | $0.08 (480p) / $0.14 (720p) / $0.25 (1080p) | +$0.01/image input |
| `google/veo-3.1-fast` | $0.08–0.12 @720p–1080p / $0.25–0.30 @4K | audio support |
| `alibaba/wan-3.0-prime` | $0.068 (480p) / $0.14 (720p) / $0.28 (1080p) | up to **30s** |
| `minimax/hailuo-3` | $0.13 @2K (+$0.04/ref image) | the how-to's hero example |
| `black-forest-labs/flux-3-video` | $0.17 @720p / $0.29 @1080p | continuation SKUs cost more |
| `openai/sora-2-pro` | $0.30 @720p / $0.50 @1080p | 4–20s |
| `runway/aleph-2` | $0.28, min $0.56/clip | video-to-video **editing** |
| `google/veo-3.1` | $0.20 (no audio) / $0.40 (audio) / $0.40–0.60 @4K | flagship |
| `black-forest-labs/flux-video-upscale` | $0.075–0.105 per megapixel-second | upscale utility only |

## 🏆 Best overall quality

1. **`google/veo-3.1`** ($0.40/s with audio) — the flagship: best physics, cinematography, and native audio, up to 4K. 4/6/8s clips only.
2. **`openai/sora-2-pro`** ($0.30–0.50/s) — OpenAI's best; excellent world simulation and creative motion, longest OpenAI durations (up to 20s), 1080p.
3. **`minimax/hailuo-3`** ($0.13/s at 2K) — remarkably good quality at a mid-tier price; reference-image support; the model OpenRouter features in its own docs hero.
4. **`kwaivgi/kling-v3.0-pro`** ($0.112/s) — best-in-class human motion and action sequences.
5. **`bytedance/seedance-2.5`** (~$0.09/s) — ByteDance's flagship; strong prompt adherence and multi-shot coherence, up to 30s.
6. **`alibaba/wan-3.0-prime`** ($0.14/s @720p) — Alibaba's best tier; the only top-quality model offering 30-second clips.
7. Special mentions: `runway/gen-4.5` ($0.12/s) for consistent character/brand work and `runway/aleph-2` for **video-to-video editing** (the only editing model); `black-forest-labs/flux-3-video` for long-form with cheap continuations.

## 💰 Best quality-per-price (value picks)

Approximate **5-second 720p clip cost** (with audio where supported) in parentheses:

| Pick | Est. $/5s @720p | Why |
|---|---|---|
| **`google/veo-3.1-lite`** | ~$0.40 @1080p (~$0.25 @720p) | Veo quality at ~1/8 flagship price, **with audio** — the standout value |
| **`minimax/hailuo-3`** | $0.65 @2K | Near-flagship 2K output for less than a 720p Veo 3.1 clip |
| **`bytedance/seedance-2.0`** | ~$0.30 | Excellent quality; audio; 4K-capable family |
| **`alibaba/wan-3.0`** | $0.50 | 1080p at $0.20/s and durations up to 30s |
| **`minimax/hailuo-3-max`** | $0.40 @768p | Hailuo quality at budget resolution |
| **`kwaivgi/kling-v3.0-std`** | $0.42 | Kling motion quality without the pro price |
| **`x-ai/grok-imagine-video`** | $0.35 | Cheapest brand-name tier; great for drafts and social clips |
| **`bytedance/seedance-1-5-pro`** | ~$0.05–0.15 | The cheapest full-featured model (audio, 1080p) — ideal for bulk generation |
| **`alibaba/wan-2.6`** | $0.40 | Cheap t2v; i2v slightly pricier than wan-3.0 |

## Practical recommendation

* **Default workhorse:** `minimax/hailuo-3` (2K, native audio, $0.13/s); use `google/veo-3.1-lite` for lower-cost 720p/1080p generation
* **Best quality regardless of price:** `google/veo-3.1` → `openai/sora-2-pro` → `kwaivgi/kling-v3.0-pro`
* **Long clips (20–30s):** `alibaba/wan-3.0-prime`, `alibaba/wan-3.0`, or `bytedance/seedance-2.5`
* **Bulk/draft generation:** `bytedance/seedance-1-5-pro` (~$0.01–0.03/s) or `x-ai/grok-imagine-video`
* **Image-to-video:** `alibaba/wan-2.7` (frame_images), `kwaivgi/kling-v3.0-pro` (strong i2v), `x-ai/grok-imagine-video` (cheapest i2v)
* **Video editing / transformation:** `runway/aleph-2` (only video-to-video model)
* **Talking avatars:** `heygen/avatar-iv`
* **Upscaling existing footage:** `black-forest-labs/flux-video-upscale`

## Reproducing this analysis

Data was pulled live from:

```bash
# All video models with capabilities and pricing SKUs
curl "https://openrouter.ai/api/v1/videos/models"
```

Unlike the Image API, video pricing comes back directly in each model's `pricing_skus` — no per-endpoint lookup needed. Cross-check selection guidance with the [Video Generation Cookbook](https://openrouter.ai/docs/cookbook/video-generation/choose-video-model).

**Caveats:** "Quality" here combines documented capabilities (resolution tiers, duration ranges, audio, reference-image support), provider positioning, and the models OpenRouter itself showcases — models were not benchmarked empirically by generating videos. Seedance per-second figures are estimates from token-based SKUs (see caveat above); all other prices are straight from `pricing_skus`. Verify actual spend via the `usage.cost` field in the poll response or webhook payload.

Pricing and model availability change frequently — re-check the Video Models API before committing to a model for production use.

