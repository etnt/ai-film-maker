# Stable Audio 3 MLX Foley Implementation Plan

## Status

In progress. Phase 0 model evaluation, Phase 1 approved-Foley mixing, Phase 2
isolated MLX setup and candidate generation, and Phase 3 review and promotion
are complete. The schema, deterministic mixer, CLIs, automated media coverage,
interactive review deck, and rendered shot-03 proof are implemented. The
project owner completed the shot-03 listening pass and refined its layer timing,
levels, and dialogue lip sync in the review deck. Stable Audio 3 MLX `sm-sfx`
produced plausible short, single-event Foley but did not reliably produce
compound scenes. Independently generated, narrowly scoped ambience layers are
also usable when reviewed separately. Phase 4 rollout is now underway on shot
01; wider storyboard coverage and production-mix integration remain open. See
[`stable-audio-3-mlx-evaluation.md`](stable-audio-3-mlx-evaluation.md).

This plan supersedes the execution phases in
[`stable-audio-open-small-implementation-plan.md`](stable-audio-open-small-implementation-plan.md).

## End Goal

Add a reproducible, human-reviewed Foley workflow to the storyboard pipeline:

1. Declare individual Foley cues with explicit timing and mix parameters.
2. Generate fixed-seed candidates locally with Stable Audio 3 MLX when needed.
3. Require a person to approve and trim a candidate before production use.
4. Normalize approved assets and record their provenance.
5. Mix approved Foley, dialogue, and a separately supplied ambience bed into an
   exact-duration shot track.
6. Reuse unchanged generation and mix outputs through validated fingerprints.

Creative sound design remains human-guided. Once assets, timestamps, and levels
are approved, assembly and mixing are deterministic and automatic.

## Interactive Review Deck

The linked shot deck also acts as a localhost audio review console when started
with `run_storyboard.py --review-deck`. Each dialogue, ambience, and SFX layer
has an independent player plus gain, timeline start/end, room size, distance,
stereo position, and wall material controls.
Rendering validates the complete shot, rebuilds its FFmpeg mix and final video,
atomically persists the accepted values in `storyboard.json`, and reloads the
video in place for another review pass.

The review server binds only to `127.0.0.1` and accepts constrained numeric
patches for existing layer IDs. It also exposes allowlisted shot-level actions
for voice generation, sound-candidate generation, candidate regeneration, and
candidate approval. Prompts, model settings, seeds, candidate directories, and
production target paths come from trusted storyboard data rather than browser
input. Candidate approval accepts only a declared candidate filename, explicit
trim bounds, and reviewer identity. It cannot run arbitrary commands. Static
`--create-deck` output remains a read-only artifact.

## Non-goals

- Generating a complete scene soundtrack from one prose prompt.
- Using one `sm-sfx` prompt as a compound or complete ambience bed; narrow,
  independently reviewed ambience layers remain eligible.
- Automatically splitting an `Audio:` paragraph into Foley events.
- Automatically approving, trimming, ranking, or publishing generated audio.
- Inferring precise event timing from video.
- Replacing Pocket TTS Raven for dialogue.
- Replacing FFmpeg for normalization, mixing, or muxing.

## Existing Foundation

The repository already provides the downstream pieces this plan should extend:

- `storyboard_audio.py` validates dialogue, paths, modes, and timing offline.
- `storyboard_media.build_shot_mix` places dialogue at `start_seconds`, loops an
  optional `audio.ambience_file`, emits an exact-duration 48 kHz stereo PCM16
  mix, and fingerprints its inputs.
- `run_storyboard.py` exposes dialogue validation, dialogue generation,
  audio-only generation, mix-only operation, dry runs, selected shots, and
  forced audio regeneration.
- The root runner and storyboard-film template copies are kept byte-identical.

The first implementation phase therefore extends the mixer with timed file
inputs. It does not begin with model installation.

## Architecture

```mermaid
flowchart LR
    A[storyboard.json audio.sfx] --> B[Offline validator]
    B --> C{Approved file exists?}
    C -->|yes| D[Deterministic shot mixer]
    C -->|no| E[Candidate generator command]
    E --> F[Stable Audio 3 MLX sm-sfx]
    F --> G[Candidate WAVs and provenance]
    G --> H[Human review and trim]
    H --> I[Approved canonical Foley WAV]
    I --> D
    J[Dialogue WAVs] --> D
    K[Separate ambience WAV] --> D
    D --> L[Exact-duration shot mix]
    L --> M[Final video mux]
```

Generation and production mixing are intentionally separate. A normal mix run
must never install packages, download weights, invoke a model, or select a
candidate implicitly.

## Storyboard Contract

Add optional timed Foley entries under the existing shot-level `audio` object:

```json
{
  "audio": {
    "mode": "postproduction",
    "ambience_file": "Deathworld/audio/ambience/shot-03.wav",
    "ambience_gain_db": -24.0,
    "sfx": [
      {
        "id": "chair-creak",
        "file": "Deathworld/audio/sfx/shot-03-chair-creak.wav",
        "start_seconds": 0.4,
        "gain_db": -10.0,
        "fade_in_seconds": 0.01,
        "fade_out_seconds": 0.1
      }
    ],
    "mix_file": "Deathworld/audio/mixes/shot-03.wav",
    "output_file": "Deathworld/clips/final/shot-03.mp4"
  }
}
```

Each production `sfx` entry contains:

- `id`: non-empty and unique within the shot.
- `file`: approved local WAV path contained by the storyboard project root.
- `start_seconds`: explicit non-negative placement on the shot timeline.
- `end_seconds`: optional shot-relative end; the source plays naturally when
  omitted.
- `gain_db`: optional finite gain, default `0.0`.
- `room_size`: optional `0–100` reflection timing and tail, default `0` (dry).
- `reverb_amount`: optional `0–100` equal-power dry/reflection balance. Existing
  entries with nonzero room size and no amount use `50` for compatibility.
- `distance`: optional `0–100` air-absorption and proximity filtering, default
  `0` (close/unfiltered).
- `position`: optional `-100–100` stereo balance, default `0` (center).
- `wall_material`: optional `0–100` reflected-signal damping from soft to hard,
  default `0`; it has no audible effect without room reflections.
- `fade_in_seconds`: optional non-negative fade, default `0.0`.
- `fade_out_seconds`: optional non-negative fade, default `0.0`.

The first release does not place generation prompts or mutable candidate state
inside production `sfx` entries. The storyboard describes approved mix inputs,
not requests awaiting editorial decisions.

## Validation Contract

Offline validation must reject:

- A non-array `audio.sfx` value.
- Unknown fields in an SFX entry.
- Missing, empty, or duplicate IDs.
- Unsafe or missing file paths.
- Non-WAV or unreadable assets.
- Negative, non-finite, or out-of-shot start times.
- Non-finite gain values outside a documented conservative range.
- Negative fades or fades longer than the source asset.
- An explicit event end outside the shot timeline. With no `end_seconds`, the
  source plays naturally and any tail beyond the shot boundary is cropped.
- Reuse of an output path as an input path.

Validation should inspect media without importing MLX or requiring model
weights. `--validate-dialogue` should be generalized to `--validate-audio`, with
the old flag retained as a compatibility alias for at least one release.

## Mixing Contract

Extend `build_shot_mix` to treat each approved SFX file as another explicit
FFmpeg input:

1. Inspect and checksum each source WAV.
2. Resample to 48 kHz and convert to stereo float samples in the filter graph.
3. Apply gain and edge fades.
4. Delay by `start_seconds`.
5. Mix with dialogue and optional ambience without automatic normalization.
6. Apply the existing final limiter.
7. Pad or trim only the final mix to the exact shot duration.
8. Publish the PCM16 WAV and sidecar atomically.

The mix fingerprint must include, in stable list order, every SFX ID, relative
path, SHA-256, source duration, start time, gain, and fade value. Any source or
parameter change invalidates reuse.

Ambience remains a separate optional layer. Add `ambience_gain_db` so its
reviewed level is explicit and fingerprinted rather than baked into an
unrecorded manual edit. `ambience_start_seconds` and
`ambience_end_seconds` optionally constrain its shot-relative range. Dialogue
entries likewise accept optional `gain_db` and `end_seconds` values. All three
layer types support the five acoustic controls; ambience stores them with an
`ambience_` prefix. The mixer maps distance to high/low-pass filters, room size
to early-reflection delay and decay, reverb amount to an equal-power dry/wet
blend, wall material to reflected-only high-frequency damping, and position to
static stereo balance. Every value participates in the mix fingerprint.

## Candidate Generation Contract

Provide a manual command for isolated candidate generation:

```bash
python3 generate_foley.py \
  --prompt "the creaking sound of a heavy man sitting down in a leather arm chair" \
  --duration 5 \
  --seed 4203 \
  --candidates 3 \
  --output-dir Deathworld/audio/candidates/shot-03-chair-creak
```

The command should:

- Require an explicitly installed and validated Stable Audio 3 MLX runtime.
- Use the pinned `sm-sfx` DiT and `same-s` decoder.
- Default to five seconds, eight steps, and CFG 1.0.
- Generate one concrete event per prompt.
- Use explicit or deterministically derived candidate seeds.
- Preserve raw candidates without silently choosing one.
- Record prompt, seed, model and runtime revisions, settings, timings, memory,
  WAV metadata, clipping measurements, and checksums in a report.
- Fail rather than publish partial or malformed candidates.

Generated candidate directories remain untracked. The command does not update
`storyboard.json` and does not promote a candidate into production.

## Approval and Trimming Contract

Promotion is an explicit editorial operation. A focused command may assist:

```bash
python3 approve_foley.py \
  --candidate Deathworld/audio/candidates/shot-03-chair-creak/candidate-02.wav \
  --trim-start 1.15 \
  --trim-end 3.05 \
  --output Deathworld/audio/sfx/shot-03-chair-creak.wav
```

The approval step should:

- Require the candidate report and verify the source checksum.
- Trim with FFmpeg using explicit boundaries supplied by the reviewer.
- Add short explicit fades when requested.
- Normalize format to 48 kHz stereo PCM16 without peak-normalizing loudness.
- Write the approved WAV and provenance sidecar atomically.
- Record reviewer, review date, source checksum, trim bounds, output checksum,
  prompt, seed, model revision, runtime revision, and normalization policy.
- Refuse to overwrite an approved asset unless `--force` is supplied.

The reviewer still decides whether the event is recognizable, clean, free of
unwanted voices or music, and appropriate for the scene.

## Runtime Contract

The Stable Audio 3 runtime remains isolated from the repository interpreter.
Setup should pin:

- Runtime source revision `779434a908193105335fd8d833418603625b2859`.
- Weight revision `da6edc54ddba10bfd79a077102ded687f80e882b`.
- `sm-sfx` DiT, `same-s` encoder/decoder, and T5Gemma weights only.
- Python and MLX package versions recorded by the evaluation.

Use the Hugging Face cache for model weights and a platform cache for the
runtime environment and installation manifest. On the evaluated network,
disable Xet and use standard HTTPS because Xet/CAS returned HTTP 403.

Normal storyboard validation and mixing must work when this runtime is absent.
Only candidate generation depends on MLX.

## CLI Behavior

Revise the audio commands around the generation/approval boundary:

- `--validate-audio`: validate dialogue, ambience, approved SFX, timing, paths,
  and output contracts without loading a model.
- `--voices-only`: retain current dialogue generation behavior.
- `--audio-only`: generate/reuse dialogue, then mix approved ambience and SFX;
  do not generate Foley candidates.
- `--mix-audio`: perform no generation; require existing approved inputs, build
  mixes, and mux existing raw clips.
- `--force-audio`: retain dialogue regeneration behavior and force mix rebuilds;
  do not regenerate or replace approved Foley assets.
- `--dry-run`: report dialogue generation/reuse and mix inputs/reuse, including
  every SFX placement and level.
- `--shots`: constrain validation, dialogue, mixing, and muxing consistently.
- `--review-deck`: serve the linked deck on localhost with editable mix
  controls, explicit save/remix actions, and trusted shot-level controls for
  dialogue generation, sound-candidate generation, and candidate approval.

Candidate generation and approval remain explicit editorial actions. They are
available through focused commands and through allowlisted actions in the
token-protected review server; normal validation, mixing, and rendering never
select or generate candidates implicitly.

## Implementation Phases

### Phase 0: Model feasibility

- [x] Pin and install Stable Audio 3 MLX on the target Apple Silicon Mac.
- [x] Evaluate abstract ambience, compound events, and single-event Foley.
- [x] Record performance, media validity, clipping, and listening outcomes.
- [x] Approve the model only for short, reviewed, single-event Foley.

Exit result: qualified pass documented in
[`stable-audio-3-mlx-evaluation.md`](stable-audio-3-mlx-evaluation.md).

### Phase 1: Approved Foley mixing

- [x] Define and validate the `audio.sfx[]` and `ambience_gain_db` schema.
- [x] Extend `build_shot_mix` with timed SFX, gain, fades, fingerprints, cache
  invalidation, atomic output, and exact-duration enforcement.
- [x] Add `--validate-audio` while retaining `--validate-dialogue` as an alias.
- [x] Update runner and storyboard-film template copies together.
- [x] Add automated media fixtures for timed SFX and layered ambience mixing.
- [x] Configure and render shot 03 with three independently generated authored
  layers: low city hum, carpet-muffled movement, and soft lamp buzz.
- [x] Add the token-protected localhost review deck with per-layer gain,
  start, and end controls, atomic storyboard persistence, mix rebuilding, and
  in-place final-video refresh.
- [x] Add per-layer room size, distance, stereo position, and wall material
  controls with validated deterministic FFmpeg mappings and fingerprints.
- [x] Add independent reverb amount, split room processing into direct and
  reflected branches, and limit wall-material damping to reflections.
- [x] Verify dialogue, authored sound layers, final balance, and lip sync beneath
  the shot-03 final video with the project owner.

Exit criteria: an existing approved Foley WAV can be validated, placed,
fingerprinted, mixed, reused, invalidated, and muxed without any model runtime.

Automated FFmpeg tests now prove exact-duration output, SFX-only and layered
ambience/SFX mixes, timing, gain, fades, source checksums, cache reuse, and
invalidation. Shot 03 now supplies a rendered production proof using separately
generated city-hum, carpet-movement, and lamp-buzz files. Its media and cache
behavior pass technical validation, and the project owner approved the final
balance and dialogue lip sync after iterative review-deck adjustments. Blank
SFX ends now retain natural source duration while cropping safely at the shot
boundary. `Deathworld` shot 10 remains a natural future proof target for the
accepted armchair-creak profile because its authored audio calls for that event,
but it has not yet been rendered.

### Phase 2: Isolated MLX setup and generation

- [x] Implement an explicit setup command with platform, disk, dependency,
  license, revision, model-access, and installation-manifest checks.
- [x] Install the pinned runtime outside the repository environment.
- [x] Download only the required `sm-sfx`, SAME-S, and T5Gemma weights.
- [x] Implement a structured subprocess boundary for generation.
- [x] Implement `generate_foley.py` with fixed seeds, candidate reports, media
  checks, clipping checks, atomic publication, and actionable failures.
- [x] Prove multiple serial requests reuse one validated installation and
  publish one all-or-nothing candidate set in automated runtime-boundary tests.
- [x] Run an opt-in fixed-seed generation through the installed pinned runtime
  and verify the resulting report and WAVs.

Exit criteria: a clean machine can explicitly install the runtime and generate
reproducible candidate sets, while normal storyboard commands remain independent
of MLX and network access.

Exit result: the versioned installation validates with Python 3.11.5, MLX
0.32.2, and the four-file `sm-sfx`/SAME-S/T5Gemma bundle at the pinned model
revision. A five-second seed-4203 armchair-creak proof produced valid stereo
44.1 kHz PCM16 with zero clipped samples. Two serial door-latch candidates at
seeds 5203 and 5204 completed in 2.86 and 1.32 seconds, respectively, with
approximately 1.10 GB recorded peak RSS. Repeating the complete set produced
identical WAV SHA-256 values (`0fa07fdef70fcf66f91859cd2eb5d7957df35caae3877a84de27129488152494`
and `9cc0da602e08ddf568a7f82bc74f98eda2640f2ef6f452cc09d4f5e4342a7d3a`),
confirming bit-for-bit fixed-seed reproducibility on the pinned installation.

### Phase 3: Review and promotion

- [x] Define the candidate report and approved-asset provenance schemas.
- [x] Implement `approve_foley.py` with checksum verification, explicit trim
  bounds, optional fades, format normalization, and atomic publication.
- [x] Add review documentation and listening criteria.
- [x] Prove that changing the source, trim, normalization policy, or output
  invalidates provenance checks.
- [x] Keep candidates ignored while defining whether approved Foley WAVs are
  stored in Git or reproduced as project build artifacts.

Exit criteria: a reviewed candidate can become a canonical production asset
without manual, unrecorded FFmpeg steps.

Exit result: `approve_foley.py` verifies the selected candidate and generation
report, requires reviewer identity and explicit trim bounds, applies optional
fades, and atomically publishes a 48 kHz stereo PCM16 WAV with an adjacent
provenance sidecar. Automated tests cover source/report checksums, provenance
fingerprints, malformed reports, overwrite protection, forced replacement,
failed-FFmpeg cleanup, and exact media normalization. Raw candidates remain
ignored; approved WAVs and sidecars are versionable production inputs when
licensing permits. An end-to-end CLI proof promoted the real seed-4203 Phase 2
candidate into a disposable two-second asset, verified its provenance, and
confirmed `pcm_s16le`, 48 kHz, stereo output before removing the proof files.
The shot review page now provides the same trusted approval path beside each
candidate player. It also regenerates complete candidate sets with the next
deterministic seed block, retains the current set if generation fails, and
refreshes automatically after a successful action.

### Phase 4: Storyboard rollout (in progress)

- [x] Classify each storyboard `Audio:` cue as dialogue, ambience, discrete
  Foley, music, or native video sound.
- [x] Split eligible Foley and narrow ambience layers into independently
  reviewable, single-layer generation prompts.
- [ ] Generate and review candidates cue by cue.
- [ ] Record approved files, timestamps, gain, and fades in `storyboard.json`.
- [ ] Run audio-only and mix-only workflows across selected shots.
- [ ] Review every final mix beneath dialogue before wider rollout.

Current rollout checkpoint:

- All 23 Deathworld shots now use deterministic postproduction audio: silent
  raw visual clips under `clips/raw`, exact-duration mixes under
  `audio/mixes`, and final muxes under `clips/final`.
- The storyboard declares 67 independently reviewable `sound_requests` across
  the full sequence. Spoken dialogue remains managed by the voice pipeline;
  ambience, Foley, and the authored nonverbal chuckle remain separate review
  decisions. No candidate is promoted automatically.
- Shot 01 declares four trusted `sound_requests`: casino city hum, distant
  traffic drones, ice shifting in a stein, and the service-tube chime.
- All four requests have generated candidate sets and approved WAVs with
  provenance sidecars.
- All four approved assets now have explicit initial placement, gain, fades,
  and acoustic settings in the production `audio.sfx` list. Shot-scoped audio
  validation passes, and the first deterministic eight-second 48 kHz stereo
  PCM16 mix and fingerprint sidecar have been built.
- Shot 01 has a generated eight-second Hailuo raw clip and a verified final
  mux containing one H.264 video stream and one AAC postproduction stream.
  The initial timing and balance remain provisional until listening review is
  signed off. Candidate generation, approval, placement, and mix review remain
  open for shots 02–23.

Exit criteria: selected shots rebuild deterministically from approved layers,
and no generated candidate enters a production mix without recorded approval.

## Test Strategy

### Offline unit tests

- Schema types, defaults, unknown fields, and duplicate IDs.
- Safe paths, missing files, and input/output collisions.
- Timing bounds, source duration, gain range, and fade constraints.
- SFX fingerprint stability and invalidation for every field.
- FFmpeg filter construction for zero, one, and multiple SFX entries.
- Mix reuse, forced rebuild, corrupt sidecars, and corrupt output WAVs.
- Existing dialogue-only and ambience-only behavior.
- Runner/template parity and all command-mode combinations.

### Media integration tests

- Mono and stereo SFX inputs with differing sample rates.
- Placement accuracy for a transient at a known timestamp.
- Gain and fade behavior within documented tolerances.
- Exact final duration, 48 kHz, stereo, PCM16, and one audio stream.
- Simultaneous dialogue, ambience, and SFX without clipping after limiting.

### Opt-in model tests

- Installation manifest and pinned file checks.
- One short fixed-seed generation with valid WAV metadata.
- Candidate report completeness and checksum verification.
- Two requests through one runtime lifecycle.
- Clear skip behavior when MLX or weights are unavailable.

### Listening gates

- The event is recognizable without seeing its prompt.
- No unintended speech, voices, music, repetition, or unrelated dominant cue.
- No objectionable clipping, edge click, codec artifact, or excessive room
  coloration.
- Timing supports the visible action.
- Gain and spectrum do not harm dialogue intelligibility.

## Acceptance Criteria

The first production-capable release is complete when:

1. Storyboards can declare zero or more approved timed Foley files per shot.
2. Offline validation rejects unsafe, missing, malformed, or mistimed entries.
3. The mixer deterministically combines dialogue, optional ambience, and SFX
   into an exact-duration 48 kHz stereo PCM16 WAV.
4. Mix fingerprints include every source checksum and mix parameter.
5. Unchanged runs reuse valid mixes; source or parameter changes rebuild them.
6. Normal validation and mixing require no MLX runtime or network access.
7. Candidate generation uses the pinned Stable Audio 3 MLX runtime and records
   complete reproducibility metadata.
8. Candidate promotion requires explicit human selection and trim bounds.
9. One proof shot passes technical validation and listening review beneath
   dialogue before rollout.
10. Existing dialogue-only storyboards retain their current behavior.

## Deferred Work

- Impulse-response room profiles using FFmpeg `afir`. This requires approved IR
  WAV assets, path validation, checksums, channel rules, normalization,
  provenance/licensing, a review-deck selector, and a deterministic fallback.
- Dynamic position automation using timed position keyframes and an explicit
  interpolation curve; the current Position control remains static per layer.
- Binaural headphone rendering using FFmpeg `headphone`. This requires approved
  HRIR assets, checksums, channel mapping, and a headphone-specific output and
  listening-review mode.
- Stereo Width. Defer until phase and mono-translation risks are measured,
  especially for dialogue.
- Automatic audio-cue decomposition.
- Video-conditioned Foley or automatic synchronization.
- Automatic candidate ranking or semantic quality scoring.
- Loudness targeting beyond explicit reviewed gains and final limiting.
- A generated continuous-ambience provider.
- Music generation and mixing policy.
- Hosted providers and non-Apple-Silicon inference backends.
