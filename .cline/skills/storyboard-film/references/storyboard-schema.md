# storyboard.json schema and runner contract

`storyboard.json` is the machine-readable single source of truth. Human docs
reference it; the runner consumes it. Template: `templates/storyboard.json`;
runner: `templates/run_storyboard.py`; offline audio contract:
`templates/storyboard_audio.py`; sound request and approval modules:
`templates/storyboard_sound.py`, `templates/storyboard_review.py`, and
`templates/foley_approval.py`; Stable Audio adapter:
`templates/stable_audio_3_mlx.py`; FFmpeg media pipeline:
`templates/storyboard_media.py` (copy all runtime companions into the project
directory).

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
    "image_model": "openai/gpt-image-2",
    "image_aspect_ratio": "16:9",
    "video_model": "minimax/hailuo-3",
    "video_resolution": "2K",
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
- The default OpenRouter models are `openai/gpt-image-2` for stills,
  `minimax/hailuo-3` for video, and `openai/gpt-audio-mini` for general audio
  generation. Managed reference-conditioned character dialogue uses the
  configured voice provider instead; the bundled provider is Pocket TTS Raven.
- `voices` (optional) maps character keys to managed voice definitions. The
  initial local provider shape is:
  `{"provider": "pocket_tts_raven", "voice_id": "<filename-safe-id>",
  "reference_audio": "<project>/voices/<file>.wav", "consent":
  {"basis": "<non-empty provenance basis>"}, "settings": {...}}`.
  Reference audio must stay inside the project, voice IDs must be unique, and
  Raven settings are limited to `precision`, `temperature`, `lsd_steps`,
  `threads`, and `soften_commas`.
- `reference_images` (optional but recommended) maps anchor keys to canonical
  identity/set images:
  `"<key>": {"prompt_file", "output_file", "model", "quality", "aspect_ratio",
  "input_images": [{"image": "<path>"}]}` — anchors are generated first
  (before any shot image) and are themselves allowed to be derived
  image-to-image from an approved still via `input_images`. For every map
  entry, `prompt_file` is required and must point to an existing, complete
  reference-anchor prompt created with the rest of the project prompts.
- Per-shot `start_image.references` (optional): list of
  `{"ref": "<anchor key>", "role": "Reference N defines <SUBJECT>: keep
  ... exactly identical."}`. The runner resolves the anchor, attaches it as
  an `input_references` entry, and appends the role sentences to the prompt.
  Shots without recurring subjects omit `references`.
- `assets` (optional) maps stable asset IDs to recurring identity-sensitive
  objects. Each asset requires `type`, `name`, and `description`; supported
  types are `character_prop`, `wearable`, `vehicle`, and `set_fixture`.
  Optional fields are `owner`, `attachment`, `references`, `constraints`, and
  `motion_constraints`. `attachment.body_part` is required when attachment is
  present; `placement` and `persistent` refine it. References use the same
  `{"ref": "<anchor key>", "role": "..."}` or safe direct-image form as
  shot references. Paths must resolve inside the storyboard base.
- Per-shot `start_image.assets` (optional) explicitly binds declared assets:
  `{"asset": "<asset ID>", "visibility": "featured|visible|partial|occluded",
  "shot_notes": "<shot-specific composition or action>"}`. Asset IDs may
  appear only once per shot. Ownership does not imply a binding.

## Shot object

```json
{
  "id": "shot-01",
  "title": "The Grin",
  "synopsis": "one-line story beat",
  "sound_requests": [
    {
      "id": "service-chime",
      "kind": "foley",
      "provider": "stable_audio_3_mlx",
      "prompt": "a single soft chime from a small brass service panel",
      "target_file": "<project>/audio/sfx/shot-01-service-chime.wav",
      "output_dir": "<project>/audio/candidates/shot-01-service-chime",
      "duration_seconds": 2,
      "seed": 4102,
      "candidate_count": 3
    },
    {
      "id": "city-hum",
      "kind": "ambience",
      "provider": "stable_audio_3_mlx",
      "prompt": "continuous muffled city hum heard through a hotel window",
      "target_file": "<project>/audio/ambience/shot-01-city-hum.wav",
      "output_dir": "<project>/audio/candidates/shot-01-city-hum",
      "duration_seconds": 8,
      "seed": 4103,
      "candidate_count": 3
    }
  ],
  "dialogue": [
    {
      "id": "shot-01-line-01",
      "character": "the_repairman",
      "text": "Verbatim source dialogue.",
      "start_seconds": 0.8,
      "output_file": "<project>/audio/dialogue/shot-01-line-01.wav"
    }
  ],
  "audio": {
    "mode": "postproduction",
    "ambience_file": "<project>/audio/ambience/shot-01.wav",
    "mix_file": "<project>/audio/mixes/shot-01.wav",
    "output_file": "<project>/clips/final/shot-01.mp4"
  },
  "start_image": {
    "prompt_file": "<project>/prompts/shot-01-image.txt",
    "output_file": "<project>/images/shot-01.png",
    "model": "<image model>",
    "quality": "medium",
    "aspect_ratio": "16:9",
    "references": [{"ref": "character_anchor", "role": "Canonical character identity."}],
    "assets": [{"asset": "left_arm_tool", "visibility": "featured", "shot_notes": "Show both straps."}]
  },
  "video": {
    "prompt_file": "<project>/prompts/shot-01-video.txt",
    "start_image": "<project>/images/shot-01.png",
    "input_mode": "first_frame",
    "model": "<video model>",
    "duration": 8,
    "resolution": "1080p",
    "aspect_ratio": "16:9",
    "audio": true,
    "output_file": "<project>/clips/raw/shot-01.mp4",
    "command": "python3 generate_video.py -i <img> -f <prompt> -o <out> -m <model> --duration N --resolution R --aspect-ratio A"
  }
}
```

Rules:
- `id` values are zero-padded and ordered; array order = edit order.
- `dialogue[].character` resolves to `project.voices`; dialogue IDs and output
  paths are unique, text appears verbatim in the video prompt, and start times
  are non-negative and ordered.
- `audio.mode` is `native`, `postproduction`, or `conditioned`.
  `postproduction` requires `video.audio: false` so generated voices do not
  compete with model-native speech. Managed shots use `audio.mix_file` for the
  exact-duration PCM16 WAV and `audio.output_file` for the final voiced clip;
  `audio.ambience_file` is optional. Keep `video.output_file` as the raw visual
  clip so a visual reroll cannot overwrite an accepted final clip.
- `sound_requests` describes missing source material separately from approved
  `audio` inputs. IDs use lowercase letters, digits, and hyphens; paths remain
  inside the project. `stable_audio_3_mlx` is allowed for isolated `foley` or
  one independently reviewable `ambience` layer and requires a one-line
  prompt, output directory, duration from 1 to 30 seconds, deterministic seed,
  and 1–20 candidates. It is not used for compound scene soundscapes. Provider
  `external` means no automatic candidate generator is configured and a
  reviewed source must be supplied at `target_file`. Candidate generation
  never mutates `audio.sfx` or promotes a production WAV.
- Managed dialogue is placed at `start_seconds` without time stretching.
  Lines may not overlap unless `audio.allow_overlap` is true, and the last line
  must leave the default 0.25-second tail margin.
- `video.duration` must be a value the model actually supports (verify live).
- `video.input_mode` is `first_frame` (default), `references`, or
  `reverse_frame_pair`. Flag shots where a recurring character is absent from
  the opening frame and enters or is revealed as reverse frame-pair candidates,
  especially when exact identity or final blocking matters.
- `reverse_frame_pair` requires `video.end_image`. `video.start_image` remains
  the intended forward opening frame and `video.end_image` is the intended
  forward final frame. The generator receives them in reverse order, the video
  prompt describes that backward generation direction, and the runner reverses
  the result with FFmpeg. Use `video.audio: false` and build audio in
  postproduction.
- `references` uses the shot image, explicit `video.references`, and bound
  asset references as visual guidance without locking the first frame. It is
  available only on models supported by the runner.
- `command` must stay in sync with the structured fields (the runner builds
  its own argv from the fields; `command` is the human-facing equivalent).

## Runner contract (`run_storyboard.py`)

Stdlib-only Python 3.10+. The script can live anywhere (repo root or inside
the project directory). It reads `storyboard.json` (default: next to the
script; if absent, the single `*/storyboard.json` project file one level
below the script; `--storyboard FILE` to override), then per selected shot:

**Base directory** — storyboard-relative paths resolve against the base
directory, which defaults to the *grandparent of the storyboard file*
(`storyboard.json`'s parent is the project directory; its parent is the repo
root in the standard layout). Override with `--base-dir DIR` for non-standard
layouts. The old convention of deriving the base from the script's own
location is gone — moving the script must not change path resolution.

0. **Reference anchors**: before any shot, every entry in
   `project.reference_images` is generated if missing (or `--force-images`),
  by reading its required `prompt_file`, including its own `input_images` when
  configured. `--refs-only` does not create prompt text; a missing prompt file
  is an invalid/incomplete production package.
1. **Visual assets**: validate declarations and selected-shot bindings before
   visual generation. Resolve legacy shot references first, then bound asset
   references, deduplicate shared image paths, and append binding roles plus
   canonical still constraints to the image prompt. The review deck reports
   coverage and `ready`, `anchor not generated`, or `invalid` reference states;
   it does not author or approve assets.
2. **Start image**: if missing (or `--force-images`), POST the image prompt to
   `https://openrouter.ai/api/v1/images` with `{model, prompt (+ binding
   reference-role block), aspect_ratio}` plus `input_references` (base64
   data URLs) when the shot declares `references`;
   decode `data[0].b64_json` to `output_file`.
2. **Clip**: invoke `generate_video.py` (looked up in the base directory) with
   `-i <start_image> -f <prompt_file> -o <output_file> -m <model>
   --duration N --resolution R --aspect-ratio A` (+ `--no-audio` when
   `audio: false`).
3. **Managed audio**: synthesize cached dialogue WAVs, build a 48 kHz stereo
  shot mix with FFmpeg, and mux it with the raw video while copying the video
  stream and encoding one AAC audio stream. Mix and mux sidecars fingerprint
  every input and preserve the exact FFmpeg argv.
4. Flags: `--dry-run` (print, submit nothing), `--shots ID[,ID…]`,
   `--refs-only` (only generate reference anchors), `--images-only`
   (anchors + start images, no clips), `--force-images`, `--base-dir`,
  `--create-deck` (write one HTML page per selected shot to the storyboard
  project's `deck/` directory using existing start images and video prompts),
   `--play` (print a shot-by-shot table read-through — synopsis, `Says:`
   dialogue, audio/SFX cues, end frames — then exit; nothing is generated,
   no API key needed, honors `--shots`),
  `--validate-dialogue` (offline validation of voice references, consent,
  settings, dialogue IDs/text/timing, prompt parity, and output paths; no API
  key or Raven runtime required),
  `--voices-only` (synthesize/reuse dialogue WAVs), `--audio-only` (synthesize
  dialogue and build mixes), `--clips-only` (render raw visual clips only),
  `--generate-sound-candidates REQUEST_ID` with exactly one `--shots ID`
  (generate the declared review-only candidate set),
  `--mix-audio` (build/reuse mixes and mux existing raw clips), and
  `--force-audio` (force dialogue resynthesis; downstream media still reuses
  matching content fingerprints),
   `--image-model/--video-model/--video-duration/--video-resolution/
   --video-aspect-ratio` (override the structured fields for one run;
   overrides must still respect the model's live constraints),
   `--api-key` (default `$OPENROUTER_API_KEY`).

Exit non-zero on the first failed shot (subprocess `check=True`) so failures
surface immediately; re-roll individual shots afterwards.
