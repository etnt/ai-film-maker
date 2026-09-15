# AI Film Maker

Python command-line tools that generate images and video clips via OpenRouter.
They are **model-agnostic** — pass an OpenRouter model slug with `-m`.

- **`generate_image.py`** — generates or edits a single image from a prompt,
  with optional source/reference images.

- **`generate_video.py`** — generates a single clip: submits an async generation
  job (text-to-video or image-to-video with a start image), polls until finished,
  and downloads the resulting `.mp4`.

- **`run_storyboard.py`** — batch-drives whole film storyboards defined in a
  `storyboard.json` file: generates reference/identity-locking images and per-shot
  start images via the OpenRouter Image API, then renders every shot's clip by
  invoking `generate_video.py`. See `The-Repairman/storyboard.json` for a working example.

The Python code uses **only the standard library** (Python 3.10+). Managed
voice production additionally uses the local Raven executable and requires
`ffmpeg` plus `ffprobe` for shot mixing and final muxing.

## Setup

```bash
git clone --recurse-submodules https://github.com/etnt/ai-film-maker.git
cd ai-film-maker
export OPENROUTER_API_KEY=sk-or-v1-...   # https://openrouter.ai/settings/keys
```

Already cloned without `--recurse-submodules`? One command fixes it:

```bash
git submodule update --init --recursive
```

This pulls in `vendor/visual-skills` and the pinned, source-only
`vendor/pocket-tts-raven` runtime. The sibling `video` and `image`
prompt-craft skills (CC BY 4.0, see `vendor/visual-skills/NOTICE`) are exposed
to Cline via the symlinks in `.cline/skills/` (`video`, `image` →
`vendor/visual-skills/…`). Raven's native binaries and models are not stored in
Git; see `THIRD_PARTY_NOTICES.md` and the local voice section below.
(Windows: symlinks need `git config --global core.symlinks true` and Developer Mode.)


## Creating a storyboard (agent-driven)

You don't write a storyboard by hand — in Cline, just ask, e.g.:

> Create a storyboard according to the text in `The-Repairman/the-repairman.txt`,
> with a cost BOM — don't generate anything yet.

This triggers the bundled `storyboard-film` skill, which turns the
source text into a complete production package in a project directory
(`The-Repairman/` is a finished example):

1. **`storyboard.md` + `storyboard.json`** — the text is split into shots
   (synopsis, action, dialogue, camera, duration); `storyboard.json` is the
   machine-readable single source of truth. Every spoken line from the source
   is carried **verbatim** into exactly one shot — never paraphrased.
2. **`prompts/`** — one self-contained start-image prompt and one video prompt
   per shot. Prompt craft follows the vendored sibling skills `video` and
   `image` (dramaturgy, camera vocabulary, model-specific syntax) from
   `vendor/visual-skills`.
3. **`bom.json` + `bom.md`** — canonical machine-readable model choices and
  cost/time estimates, plus the corresponding human-readable report. Both
  include a retake allowance and live OpenRouter Models API verification.

At any point you can audit the result at zero cost with a table read-through:

```bash
python3 run_storyboard.py --play
```

## Local voice and shot audio

Managed voices use the pinned Pocket TTS Raven submodule to synthesize speech
locally. Only use a reference voice you own or have explicit permission to use,
record that basis in `consent`, and do not present synthetic speech as a genuine
recording.

Install FFmpeg first (`brew install ffmpeg` on macOS). Storyboards with
structured local voices can then run the offline validation gate. It reads only
local JSON, prompts, and reference audio:

```bash
python3 tools/setup_raven.py --validate-only
python3 run_storyboard.py --storyboard ./The-Repairman/storyboard.json \
  --validate-dialogue
```

The preflight verifies the pinned Raven source and macOS arm64 toolchain but
does not download models or compile native code. To install the native runtime
and hash-verified model set, explicitly accept the upstream model terms:

```bash
python3 tools/setup_raven.py --accept-model-terms
python3 tools/setup_raven.py --check-installation
```

The installer builds in isolation and publishes a versioned installation under
`~/Library/Caches/ai-video-generator/pocket-tts-raven/` only after a successful
server health check. Its schema-v2 manifest verifies every executable, runtime
library, model, and bundled notice by path, size, and SHA-256. Normal storyboard
runs never build or download models. The cache retains the legacy
`ai-video-generator` namespace after the repository rename so existing verified
installations remain reusable.
The accepted production profile defaults to int8 weights, temperature `0.20`,
four solver steps, automatic threads, and comma softening.

The Raven setup is currently supported on macOS arm64. Model weights,
transformed ONNX files, prebuilt native binaries, and voice references are not
distributed by this repository. See
`docs/pocket-tts-raven-distribution-review.md` for model attribution, consent
requirements, and the release gate.

Generate one line directly, or synthesize all selected storyboard dialogue:

```bash
python3 generate_voice.py --voice ./Project/voices/character.wav \
  --text "The signal is clean." --output ./Project/audio/test.wav
python3 run_storyboard.py --storyboard ./Project/storyboard.json --voices-only
python3 run_storyboard.py --storyboard ./Project/storyboard.json \
  --voices-only --shots shot-02,shot-03 --force-audio
```

### Storyboard voice configuration

Declare each reusable voice under `project.voices`, then assign structured
dialogue and explicit raw, mix, and final paths to managed shots:

```json
{
  "project": {
    "voices": {
      "character": {
        "provider": "pocket_tts_raven",
        "voice_id": "character-v1",
        "reference_audio": "Project/voices/character.wav",
        "consent": { "basis": "recorded by and used with permission of ..." }
      }
    }
  },
  "shots": [
    {
      "id": "shot-01",
      "dialogue": [
        {
          "id": "shot-01-line-01",
          "character": "character",
          "text": "The exact line found in the video prompt.",
          "start_seconds": 0.75,
          "output_file": "Project/audio/dialogue/shot-01-line-01.wav"
        }
      ],
      "audio": {
        "mode": "postproduction",
        "mix_file": "Project/audio/mixes/shot-01.wav",
        "output_file": "Project/clips/final/shot-01.mp4"
      },
      "video": {
        "audio": false,
        "duration": 5,
        "output_file": "Project/clips/raw/shot-01.mp4"
      }
    }
  ]
}
```

The dialogue text must appear verbatim in the shot's video prompt. Dialogue is
placed at `start_seconds` without time stretching; lines cannot overlap unless
`audio.allow_overlap` is explicitly enabled, and the final line must leave a
0.25-second tail. Dialogue entries can also set `gain_db` and an optional
shot-relative `end_seconds`.

Postproduction audio supports one ambience bed plus reviewed, timed SFX:

```json
{
  "audio": {
    "ambience_file": "Project/audio/ambience/room-tone.wav",
    "ambience_gain_db": -24.0,
    "ambience_start_seconds": 0.0,
    "ambience_end_seconds": 5.0,
    "sfx": [
      {
        "id": "door-close",
        "file": "Project/audio/sfx/door-close.wav",
        "start_seconds": 1.4,
        "end_seconds": 2.2,
        "gain_db": -8.0,
        "room_size": 35,
        "reverb_amount": 45,
        "distance": 20,
        "position": -30,
        "wall_material": 70,
        "fade_in_seconds": 0.02,
        "fade_out_seconds": 0.1
      }
    ]
  }
}
```

All start/end values use the shot timeline, and gains can range from `-60` to
`+12` dB. SFX `end_seconds` is optional: when omitted, the source plays for its
natural duration and any tail beyond the shot boundary is cropped. Explicit
ends trim the source without stretching it. Fades must fit within the audible
portion of the source.

Dialogue and SFX entries also accept five optional acoustic controls. Ambience
uses the same names with an `ambience_` prefix, such as
`ambience_room_size`. Neutral defaults leave the source unchanged:

- `room_size` (`0–100`): dry to large hall; controls reflection timing and tail.
- `reverb_amount` (`0–100`): dry to fully wet; controls the balance between
  direct sound and room reflections.
- `distance` (`0–100`): close to far; rolls off highs and proximity bass.
- `position` (`-100–100`): left to right stereo placement.
- `wall_material` (`0–100`): soft to hard; controls high-frequency damping on
  the reflected signal only.

Room processing uses independent dry and reflected branches with an equal-power
blend. Existing entries that have `room_size` but omit `reverb_amount` retain a
compatibility value of `50`; new dry entries default to `0`.

These reviewed values are included in mix fingerprints. Changing any control
therefore rebuilds the mix and final clip deterministically.

### Shot-page sound requests

Shots may declare `sound_requests` for authored cues that do not yet have an
approved production WAV. Each request has a stable `id`, `kind`, `provider`,
literal one-line `prompt`, and `target_file`. Isolated Foley requests using
`stable_audio_3_mlx` and separately generated ambience layers also declare
`output_dir`, `duration_seconds`, `seed`, and `candidate_count`. Provider
`external` means that no automatic candidate generator is configured: the
Studio shows the cue while a reviewed recorded, library, reused, or separately
generated WAV is supplied at the target path.

When the local review server is running, each missing supported sound cue has
its own **Generate candidates** button on the shot page. Generated candidates
appear with audio players, trim controls, a reviewer field, and an **Approve**
button. Approval validates the selected file against its report and publishes
the 48 kHz production WAV plus provenance sidecar at the storyboard's trusted
`target_file`; the browser cannot choose that path.

If none is suitable, **Generate new candidates** advances to the next unused
seed block. The current candidate set remains available until its complete
replacement has generated successfully. Prompts, model settings, seed
progression, and paths are resolved by the trusted backend. Stable Audio 3 MLX
remains unsuitable for a compound scene prompt; ambience must be requested as
one independently reviewable layer, such as city hum, rather than a complete
soundscape.

The same deterministic action is available from the command line:

```bash
python3 run_storyboard.py --storyboard Project/storyboard.json \
  --shots shot-01 --generate-sound-candidates service-tube-chime
```

### Foley candidate generation

Stable Audio 3 MLX candidate generation is an explicit, isolated workflow for
Apple Silicon. Normal storyboard validation and mixing never load MLX or access
the network. First inspect the host without downloading anything, then install
the pinned runtime after reviewing and accepting the Stability AI Community
License:

```bash
python3 tools/setup_stable_audio_3_mlx.py --validate-only
python3 tools/setup_stable_audio_3_mlx.py --accept-model-terms
python3 tools/setup_stable_audio_3_mlx.py --check-installation
```

The installer publishes a versioned runtime under the platform cache, pins the
evaluated runtime and weight revisions, installs Python 3.11.5 with MLX 0.32.2,
and downloads only `sm-sfx`, SAME-S, and T5Gemma weights. Hugging Face remains
the canonical weight cache; the runtime uses validated symlinks rather than a
second copy.

Generate one literal sound event per candidate set:

```bash
python3 generate_foley.py \
  --prompt "the creaking sound of a heavy person sitting in a leather armchair" \
  --duration 5 \
  --seed 4203 \
  --candidates 3 \
  --output-dir Project/audio/candidates/shot-10-armchair-creak
```

Candidate directories are ignored by Git. Each successful set contains raw
44.1 kHz stereo PCM16 WAVs and `report.json` with fixed seeds, pinned model and
runtime identity, settings, elapsed time, peak memory when available, media
metadata, clipping measurements, and checksums. Publication is atomic: a failed
or malformed generation leaves no partial candidate set. Generation never
updates the storyboard or promotes an asset into a production mix.

After listening review, promote one selected candidate with explicit trim
bounds and reviewer identity:

```bash
python3 approve_foley.py \
  --candidate Project/audio/candidates/shot-10-armchair-creak/candidate-02.wav \
  --trim-start 1.15 \
  --trim-end 3.05 \
  --fade-in 0.01 \
  --fade-out 0.05 \
  --reviewer "Reviewer Name" \
  --output Project/audio/sfx/shot-10-armchair-creak.wav

python3 approve_foley.py \
  --verify Project/audio/sfx/shot-10-armchair-creak.json
```

Approval verifies the candidate report and checksum, then publishes a 48 kHz
stereo PCM16 WAV and adjacent provenance JSON atomically. It does not apply
peak loudness normalization. Existing assets require `--force`. Raw candidate
trees remain ignored; reviewed production WAVs and their provenance sidecars
are eligible for version control and must be kept together. See
`docs/foley-review-and-approval.md` for the listening gate and
`schemas/foley-*.schema.json` for the machine-readable contracts.

### Voice and audio workflow

```bash
# 1. Validate schema, references, prompt parity, timing, and paths offline
python3 run_storyboard.py --storyboard ./Project/storyboard.json --validate-dialogue

# 2. Generate/reuse individual dialogue WAVs only
python3 run_storyboard.py --storyboard ./Project/storyboard.json --voices-only

# 3. Generate dialogue and build exact-duration shot mixes, but no video
python3 run_storyboard.py --storyboard ./Project/storyboard.json --audio-only

# 4. Render raw visual clips without touching speech or mixes
python3 run_storyboard.py --storyboard ./Project/storyboard.json --clips-only

# 5. Rebuild/reuse mixes and mux existing raw clips into final voiced clips
python3 run_storyboard.py --storyboard ./Project/storyboard.json --mix-audio
```

A normal run performs the whole managed pipeline: validate, synthesize/reuse
dialogue, build/reuse shot mixes, generate images and silent raw clips, then mux
the final voiced clips. `--audio-only` and `--mix-audio` need no OpenRouter API
key. Use `--shots` with any stage to limit work, and `--force-audio` to force
dialogue resynthesis. Downstream mixes and clips are still reused when their
content fingerprints match.

Generated media is intentionally separated:

```text
Project/
  audio/dialogue/    # one PCM16 WAV and JSON sidecar per line
  audio/mixes/       # exact-duration 48 kHz stereo WAV and mix sidecar per shot
  clips/raw/         # silent visual generations; safe to reroll independently
  clips/final/       # raw video plus deterministic AAC shot audio
```

Every mix and final clip has a fingerprint sidecar. Reuse requires matching
inputs and a successful `ffprobe` stream/duration check, so interrupted or
corrupt artifacts are rebuilt. `--create-deck` creates `Project/deck/index.html`,
a production-studio overview that is useful as soon as the external storyboard
exists. It derives progress from the actual project files, lays out the path
through visual anchors, dialogue, raw clips, ambience and reviewed Foley,
mixing, and final review, and links to every shot page. Missing media appears as
pending work instead of preventing the deck from opening. Each shot page shows
its prompt, voice and timing details, playable layers and mix, final-clip
status, and a link back to the studio overview.

When served with `--review-deck`, each shot page also offers controls for its
missing configured outputs: dialogue voice WAVs, the raw video clip, the shot
audio mix, and the final muxed clip. Every action is constrained to that shot
through the same token-protected allowlist as the Studio controls; raw video
generation still requires an explicit paid-action confirmation. Completed
outputs are omitted after refresh, while downstream controls stay disabled
until their voice, reviewed sound-layer, raw-video, and mix prerequisites are
ready. Ambience and Foley source creation remain separate because candidate
sounds must be reviewed and promoted before the deterministic mix can use them.

When the project contains `bom.json` (or a legacy `bom.md`), the studio also
shows a compact Budget desk with the recommended and budget grand totals,
serial production-time estimate, pricing verification date, and a link to the
full BOM. Recorded raw-clip
`usage.cost` values are summed separately so estimates are never confused with
the partial actual spend captured by available sidecars.

### Recurring visual assets

Declare identity-sensitive recurring props, wearables, vehicles, and set
fixtures in `project.assets` instead of repeating their canonical appearance in
shot prompts. Each asset names its type and canonical description, may identify
an owner and anatomical attachment, and points to one or more approved entries
from `project.reference_images`. Bind it only to shots where it matters through
`start_image.assets`, with a visibility value and shot-specific notes:

```json
{
  "project": {
    "assets": {
      "kerk_left_arm_gun": {
        "type": "character_prop",
        "name": "Kerk's left-arm gun",
        "description": "A long industrial gun worn inside the left forearm.",
        "owner": "kerk_pyrrus",
        "attachment": {"body_part": "left_forearm", "placement": "inside", "persistent": true},
        "references": [{"ref": "kerk_gun_sheet", "role": "Canonical gun design."}],
        "constraints": ["Keep the gun on the anatomical left forearm."],
        "motion_constraints": ["Do not morph or detach it during motion."]
      }
    }
  },
  "shots": [{
    "start_image": {
      "assets": [{"asset": "kerk_left_arm_gun", "visibility": "featured", "shot_notes": "Show both straps."}]
    }
  }]
}
```

`--dry-run` validates asset IDs, bindings, paths, references, and constraints
before generation. `--refs-only` creates missing canonical anchors;
`--images-only` reuses existing anchors and start frames unless
`--force-images` is supplied. Generated candidates are not approved merely
because generation succeeded: inspect them, promote the chosen anchor, then
regenerate only affected start frames with `--shots`.

The static Studio deck is read-only for visual assets. When served with
`--review-deck`, the overview becomes an asset manager: it can edit an existing
asset's metadata and constraints, update its existing shot bindings, generate
isolated reference candidates, and explicitly approve a selected candidate.
Generation writes a timestamped image and checksum report beneath
`images/candidates/assets/<asset-id>/`; it never replaces the canonical anchor.
Approval requires a reviewer name, verifies the report and checksum, versions
the previous canonical image beneath `images/versions/assets/<asset-id>/`, and
writes an `.asset.json` provenance sidecar before publishing the candidate.

Each shot page shows its bound assets, visibility, notes, constraints, and safe
local thumbnails. `Anchor not generated` means the configured output is absent,
while `Invalid` means the reference cannot be resolved safely. The editor is
intentionally constrained to existing assets and bindings; adding references,
paths, assets, or bindings remains an explicit storyboard authoring change.

Generate a blinded quality/performance comparison between Raven's upstream
profile and the four-step production candidate with one or more explicitly
consented references:

```bash
python3 tools/compare_raven_profiles.py \
  --voice character=./Project/voices/character.wav
```

Open `experiments/raven-profile-comparison/index.html` for the listening review;
leave `profile-key.json` unopened until scoring is complete.

The persistent HTTP adapter remains the production default after comparison
with Raven's optional C ABI. To reproduce the server baseline or compare an
out-of-tree shared-library build, run:

```bash
python3 tools/benchmark_raven_adapters.py \
  --voice ./Project/voices/character.wav \
  --ffi-library /path/to/libpocket_tts.dylib
```

See `docs/pocket-tts-raven-adapter-benchmark.md` for the measured result and why
direct FFI remains benchmark-only.

To actually create the video clips in the storyboard you use the
`run_storyboard.py` script that reads `storyboard.json` and produces
`images/` and then `clips/` (next section).

**Example:**

```bash
python3 run_storyboard.py --video-model 'minimax/hailuo-3' --video-resolution 2K \
                          --shots shot-01 --storyboard ./The-Repairman/storyboard.json
```

### Interactive audio balancing

For interactive audio balancing, serve the deck locally:

```bash
python3 run_storyboard.py \
  --storyboard Deathworld/storyboard.json \
  --review-deck
```

The browser opens on the production-studio overview. When served with
`--review-deck`, its workflow cards can validate audio, generate start frames,
generate dialogue, render raw clips, build mixes, and mux final clips directly.
Only one allowlisted action runs at a time; the page shows its captured output
and refreshes artifact-derived status after completion. Actions that can invoke
paid image or video APIs require browser confirmation. Foley candidate review
and promotion remain manual so generated sounds cannot enter production without
human approval.

Open a shot from the shot floor to use individual players plus gain, start/end,
room size, reverb amount, distance, position, and wall material controls for
dialogue, ambience, and SFX.
**Render mix** validates the edited values, rebuilds
the existing FFmpeg mix and final clip, writes the accepted settings to the
storyboard atomically, and reloads the video in place. The server binds only to
`127.0.0.1`; use `--review-port` to select another port or
`--no-open-browser` to suppress automatic browser launch.

<a href="screenshots/interactive-review-1.jpeg"><img src="screenshots/interactive-review-1.jpeg" alt="Interactive Review screenshot" width="19%"></a>
<a href="screenshots/interactive-review-2.jpeg"><img src="screenshots/interactive-review-2.jpeg" alt="Interactive Review screenshot" width="19%"></a>


## Single image: `generate_image.py`

```bash
# Text-to-image
python3 generate_image.py -p "A brass airlock, cinematic light" -o airlock.png

# Image edit using a prompt file and source image
python3 generate_image.py \
  -f Deathworld/prompts/shot-02-reverse-start-image.txt \
  -i Deathworld/images/shot-03.png \
  -o Deathworld/images/candidates/shot-02-reverse-start-candidate-02.png \
  --aspect-ratio 16:9 --quality medium

# Inspect the payload without submitting or requiring an API key
python3 generate_image.py -f edit.txt -i source.png -o candidate.png --dry-run
```

Repeat `-i` to supply multiple references. The default model is
`openai/gpt-image-2`; override it with `-m`. Existing outputs are protected by
default, and can only be replaced by passing `--force`.


## Single clip: `generate_video.py`

```bash
# Image-to-video: start image + context text file
python3 generate_video.py -i The-Repairman.jpeg -f the-repairman.txt \
  --duration 10 --resolution 2K --aspect-ratio 16:9 -o clip.mp4

# Text-to-video with an inline prompt
python3 generate_video.py -p "a neon sign in the rain, cinematic push-in"

# Preview the request without submitting (no cost)
python3 generate_video.py -i photo.jpg -f scene.txt --dry-run
```

At least one of `-f` (context text file) or `-p` (inline prompt) is required.
The script prints job status while polling, then saves the video plus a sidecar
`.json` with job metadata (job id, cost, parameters).

### Options

| Option                     | Description                                   |
|----------------------------|-----------------------------------------------|
| `-i, --image FILE_OR_URL`  | Start image (first frame); local files are base64-encoded |
| `--last-image FILE_OR_URL` | Optional last-frame keyframe |
| `-f, --prompt-file FILE`   | File containing the context/prompt text |
| `-p, --prompt TEXT`        | Inline prompt text |
| `-o, --output FILE`        | Output `.mp4` path (default: auto-named) |
| `-m, --model SLUG`         | Model slug (default: `minimax/hailuo-3`) |
| `--duration SEC`           | Clip length in seconds |
| `--resolution RES`         | e.g. `2K`, `1080p` (model-dependent) |
| `--aspect-ratio RATIO`     | e.g. `16:9`, `9:16`, `1:1` |
| `--seed N`                 | Best-effort deterministic generation |
| `--no-audio`               | Disable audio generation |
| `--provider-options JSON`  | Provider-specific passthrough options as JSON |
| `--truncate N`             | Truncate prompt text to N characters |
| `--poll-interval SEC`      | Seconds between status polls (default: 15) |
| `--timeout SEC`            | Max wait for completion (default: 900) |
| `--index N`                | Output index if the model returns multiple clips (default: 0) |
| `--api-key KEY`            | API key (default: `$OPENROUTER_API_KEY`) |
| `--job-id ID`              | Resume an already-submitted job instead of creating a new one (requires `-o`) |
| `--dry-run`                | Print payload and exit without submitting |
| `-q, --quiet`              | Suppress progress output |

### Resuming an existing job

Jobs are billed when submitted, so a crashed or interrupted run does not have
to be re-paid. Every failure that happens after submission (poll network error,
timeout, failed download) prints the exact resume command:

```bash
python3 generate_video.py --job-id <JOB_ID> -o The-Repairman/clips/shot-01.mp4
```

This re-attaches to the existing job, polls it, and downloads the finished
clip — no new job is submitted. The job id is also stored in the sidecar `.json`
next to each generated clip.


## Storyboard pipeline: `run_storyboard.py`

For every shot in the storyboard it:

1. Validates and synthesizes/reuses structured dialogue for managed-voice shots,
  then builds exact-duration audio mixes.
2. Ensures the reference anchor images exist (character/set sheets); if missing,
   generates them via the OpenRouter Image API from their prompts.
3. Ensures the shot's start image exists; if missing, generates it with the
   shot's image prompt plus any configured reference images (identity locking)
   passed as `input_references`.
4. Renders each managed shot's silent raw clip by invoking `generate_video.py`,
  then muxes its deterministic mix into the final clip. Native-audio shots keep
  their existing direct-render behavior.

Existing images and clips are kept — re-running only fills in what's missing.

```bash
python3 run_storyboard.py --dry-run                     # preview, zero cost
python3 run_storyboard.py --play                        # table read-through of the storyboard, zero cost
python3 run_storyboard.py --validate-dialogue           # offline voice/dialogue validation
python3 run_storyboard.py --voices-only                 # generate/reuse managed dialogue audio
python3 run_storyboard.py --audio-only                  # dialogue + exact-duration mixes, no video
python3 run_storyboard.py --clips-only                  # raw visual clips only
python3 run_storyboard.py --mix-audio                   # mix + mux existing raw clips
python3 run_storyboard.py --refs-only                   # only reference anchors
python3 run_storyboard.py --images-only                 # anchors + start stills, no clips
python3 run_storyboard.py                               # anchors + stills + clips
python3 run_storyboard.py --shots shot-04,shot-05       # only these shots
python3 run_storyboard.py --force-images                # regenerate existing images
python3 run_storyboard.py --video-model minimax/hailuo-3 --shots shot-01
```

Paths in `storyboard.json` are relative to the base directory, which defaults
to the parent of the storyboard's project directory (the repository root in
the standard layout). Override with `--base-dir`.

### Options

| Option                       | Description                               |
|------------------------------|-------------------------------------------|
| `--storyboard FILE`          | Storyboard JSON (default: `storyboard.json` next to the script; if absent, the single `*/storyboard.json` project file one level below the script) |
| `--base-dir DIR`             | Base directory for storyboard-relative paths |
| `--shots ID[,ID...]`         | Only process the given shot ids |
| `--refs-only`                | Generate only the reference anchor images |
| `--images-only`              | Generate anchors + start images; never render clips |
| `--play`                     | Print a shot-by-shot read-through (synopsis, dialogue, audio cues) and exit; nothing is generated, no API key needed |
| `--validate-dialogue`        | Validate local voice/dialogue schema, files, prompt parity, timing, and paths; no API key or Raven runtime needed |
| `--voices-only`              | Generate or reuse selected managed dialogue WAVs; no OpenRouter API key needed |
| `--audio-only`               | Generate/reuse dialogue and build exact-duration shot mixes; no OpenRouter API key needed |
| `--clips-only`               | Render raw visual clips without generating or mixing managed speech |
| `--mix-audio`                | Build/reuse mixes and mux existing raw clips into final clips; no OpenRouter API key needed |
| `--force-audio`              | Regenerate selected dialogue WAVs even when their sidecars match |
| `--force-images`             | Regenerate anchors and start images even if they exist |
| `--image-model SLUG`         | Override the image model for anchors and start images |
| `--video-model SLUG`         | Override the video model used for clips |
| `--video-duration SEC`       | Override clip duration (must be supported by the model) |
| `--video-resolution RES`     | Override clip resolution, e.g. `2K`, `1080p` |
| `--video-aspect-ratio RATIO` | Override clip aspect ratio, e.g. `16:9` |
| `--api-key KEY`              | API key (default: `$OPENROUTER_API_KEY`) |
| `--dry-run`                  | Print what would be generated, submit nothing |
| `--fail-fast`                | Stop after the first failed shot (default: keep going and summarise) |

### Failure handling

A failed shot does not abort the run: the remaining shots are still processed,
and at the end a summary lists what failed (exit code 1). Re-run with the
same `--shots` list to retry only the failed ones — existing clips are kept.
Use `--fail-fast` to stop at the first failure instead.

## Error handling & retries

- Transient failures (connection resets, timeouts, HTTP 408/409/425/429/5xx)
  are retried automatically with exponential backoff — status polls and downloads
  aggressively, submissions never (a timed-out submit may have been accepted;
  retrying could create a duplicate, double-billed job).
- HTTP errors are reported with the status code, the server's error text, and
  a plain-language hint (e.g. 401 → check API key, 402 → insufficient credits,
  429 → rate limited, 5xx → provider outage).
- Jobs that fail server-side print the full status JSON; anything that fails
  after submission tells you how to resume with `--job-id` instead of re-submitting.

## Model notes (default models)

- Images: `openai/gpt-image-2` (`quality: medium` unless overridden)
- Video: `minimax/hailuo-3` at **2K**, **5–15 s**, with aspect ratios
  **21:9, 16:9, 4:3, 1:1, 3:4, 9:16** and first/last-frame input
- General OpenRouter audio: `openai/gpt-audio-mini`; it does not clone voices,
  so recurring-character dialogue uses the configured managed provider
  (Pocket TTS Raven in the bundled pipeline)
- Values outside these ranges are warned about, but still sent

Other models (e.g. `bytedance/seedance-2.0`) have their own supported ranges
and pricing — check the model's page on [openrouter.ai](https://openrouter.ai/models?category=video) before use.

## Acknowledgment

The `video` and `image` prompt-craft skills vendored in `vendor/visual-skills`
(and exposed as Cline skills via the symlinks in `.cline/skills/`) are
**[Visual Skills](https://github.com/smixs/visual-skills)** by
**Serge Shima** — [sergeshima.com](https://sergeshima.com) ·
[aimasters.me](https://aimasters.me) · [t.me/aimastersme](https://t.me/aimastersme) —
licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

Their cinematic dramaturgy (distilled from Walter Murch, Akira Kurosawa,
David Fincher, Steven Spielberg and others) and their exact model prompt
syntax (Seedance, Kling, Veo, Nano Banana, GPT Image) underpin the prompt
standards used by this project's storyboard pipeline. The skills are used
unmodified, pinned via git submodule; see `vendor/visual-skills/NOTICE`.

## License

MPL-2.0

