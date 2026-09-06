# Hailuo Video Generator

A Python script that generates video clips with **MiniMax Hailuo 3** (`minimax/hailuo-3-max`) via the [OpenRouter video-generation API](https://openrouter.ai/docs/guides/overview/multimodal/video-generation). It submits an async generation job (text-to-video or image-to-video with a start image), polls until finished, and downloads the resulting `.mp4`.

Uses **only the Python standard library** — no packages to install (Python 3.10+).

## Setup

```bash
export OPENROUTER_API_KEY=sk-or-v1-...   # https://openrouter.ai/settings/keys
```

## Usage

```bash
# Image-to-video: start image + context text file
python3 generate_video.py -i The-Repairman.jpeg -f the-repairman.txt \
    --duration 10 --resolution 768p --aspect-ratio 16:9 -o clip.mp4

# Text-to-video with an inline prompt
python3 generate_video.py -p "a neon sign in the rain, cinematic push-in"

# Preview the request without submitting (no cost)
python3 generate_video.py -i photo.jpg -f scene.txt --dry-run
```

At least one of `-f` (context text file) or `-p` (inline prompt) is required. The script prints job status while polling, then saves the video plus a sidecar `.json` with job metadata (job id, cost, parameters).

## Options

| Option | Description |
|---|---|
| `-i, --image FILE_OR_URL` | Start image (first frame); local files are base64-encoded |
| `--last-image FILE_OR_URL` | Optional last-frame keyframe |
| `-f, --prompt-file FILE` | File containing the context/prompt text |
| `-p, --prompt TEXT` | Inline prompt text |
| `-o, --output FILE` | Output `.mp4` path (default: auto-named) |
| `-m, --model SLUG` | Model slug (default: `minimax/hailuo-3-max`) |
| `--duration SEC` | Clip length in seconds |
| `--resolution RES` | e.g. `480p`, `768p` |
| `--aspect-ratio RATIO` | e.g. `16:9`, `9:16`, `1:1` |
| `--seed N` | Best-effort deterministic generation |
| `--no-audio` | Disable audio generation |
| `--truncate N` | Truncate prompt text to N characters |
| `--poll-interval SEC` | Seconds between status polls (default: 15) |
| `--timeout SEC` | Max wait for completion (default: 900) |
| `--api-key KEY` | API key (default: `$OPENROUTER_API_KEY`) |
| `--dry-run` | Print payload and exit without submitting |
| `-q, --quiet` | Suppress progress output |

## Model notes (minimax/hailuo-3-max)

- Resolutions: **480p** ($0.05/s) and **768p** ($0.08/s)
- Durations: **5–15 s** · Aspect ratios: **21:9, 16:9, 4:3, 1:1, 3:4, 9:16**
- Image input: first frame and/or last frame (image-to-video)
- Values outside these ranges are warned about, but still sent
