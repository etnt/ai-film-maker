# storyboard.json schema and runner contract

`storyboard.json` is the machine-readable single source of truth. Human docs
reference it; the runner consumes it. Template: `templates/storyboard.json`;
runner: `templates/run_storyboard.py` (copy both into the project directory).

## Top level

```json
{
  "project": {
    "title": "...", "logline": "...",
    "source_text": "<repo-root-relative path>",
    "storyboard_doc": "<repo-root-relative path>",
    "created": "YYYY-MM-DD",
    "style_guide_file": "<repo-root-relative path>",
    "characters": { "the_old_man": "...", "the_repairman": "..." }
  },
  "defaults": {
    "image_model": "bytedance-seed/seedream-5-0-lite",
    "image_aspect_ratio": "16:9",
    "video_model": "google/veo-3.1-lite",
    "video_resolution": "1080p",
    "video_aspect_ratio": "16:9",
    "video_with_audio": true
  },
  "shots": [ ... ]
}
```

- **Path convention**: all paths are relative to the *repository root* (parent
  of the project directory) so `command` strings run from the repo root.
- `characters` holds the canonical identity descriptions; copy them verbatim
  into every image prompt.

## Shot object

```json
{
  "id": "shot-01",
  "title": "The Grin",
  "synopsis": "one-line story beat",
  "start_image": {
    "prompt_file": "<project>/prompts/shot-01-image.txt",
    "output_file": "<project>/images/shot-01.png",
    "model": "<image model>",
    "aspect_ratio": "16:9"
  },
  "video": {
    "prompt_file": "<project>/prompts/shot-01-video.txt",
    "start_image": "<project>/images/shot-01.png",
    "model": "<video model>",
    "duration": 8,
    "resolution": "1080p",
    "aspect_ratio": "16:9",
    "audio": true,
    "output_file": "<project>/clips/shot-01.mp4",
    "command": "python3 generate_video.py -i <img> -f <prompt> -o <out> -m <model> --duration N --resolution R --aspect-ratio A"
  }
}
```

Rules:
- `id` values are zero-padded and ordered; array order = edit order.
- `video.duration` must be a value the model actually supports (verify live).
- `command` must stay in sync with the structured fields (the runner builds
  its own argv from the fields; `command` is the human-facing equivalent).

## Runner contract (`run_storyboard.py`)

Stdlib-only Python 3.10+. The script can live anywhere (repo root or inside
the project directory). It reads `storyboard.json` (default: next to the
script; `--storyboard FILE` to override), then per selected shot:

**Base directory** — storyboard-relative paths resolve against the base
directory, which defaults to the *grandparent of the storyboard file*
(`storyboard.json`'s parent is the project directory; its parent is the repo
root in the standard layout). Override with `--base-dir DIR` for non-standard
layouts. The old convention of deriving the base from the script's own
location is gone — moving the script must not change path resolution.

1. **Start image**: if missing (or `--force-images`), POST the image prompt to
   `https://openrouter.ai/api/v1/images` with `{model, prompt, aspect_ratio}`;
   decode `data[0].b64_json` to `output_file`.
2. **Clip**: invoke `generate_video.py` (looked up in the base directory) with
   `-i <start_image> -f <prompt_file> -o <output_file> -m <model>
   --duration N --resolution R --aspect-ratio A` (+ `--no-audio` when
   `audio: false`).
3. Flags: `--dry-run` (print, submit nothing), `--shots ID[,ID…]`,
   `--images-only`, `--force-images`, `--base-dir`, `--api-key` (default
   `$OPENROUTER_API_KEY`).

Exit non-zero on the first failed shot (subprocess `check=True`) so failures
surface immediately; re-roll individual shots afterwards.
