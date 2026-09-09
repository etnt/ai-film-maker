# Stable Audio Open Small Ambience Implementation Plan

## Status

Phase 0 stopped at the listening gate. The pinned experiment harness generated
six technically valid fixed-seed candidates on MPS, but all were rejected as
underwater mumbling or wind-like noise rather than usable shot-03 ambience. No
production runtime or storyboard schema changes have been implemented.

A follow-up evaluation of Stable Audio 3 MLX `sm-sfx` passed for short,
single-event Foley but remained unreliable for compound prompts and subtle
continuous ambience. See
[`experiments/stable-audio-3-mlx-phase0/REVIEW.md`](../experiments/stable-audio-3-mlx-phase0/REVIEW.md).

## Updated Decision

Do not implement the planned `stable-audio-open-small` ambience provider.
Retain Pocket TTS Raven for character speech and FFmpeg for deterministic
mixing. Treat Stable Audio 3 MLX `sm-sfx` as a candidate source for isolated
Foley only: generate one concrete event per request, apply a listening gate,
trim the approved event, and layer it over a separate ambience source.

The remainder of this document preserves the original implementation design as
historical context; it is not approved for execution.

The first production slice targets continuous ambience beds for 1-11 second
shots. It uses the existing `Audio:` line in each video prompt as the canonical
text input, generates a deterministic 44.1 kHz stereo waveform in an isolated
local runtime, and normalizes it to an exact-duration 48 kHz stereo PCM16 WAV
before the existing shot mixer runs.

Shot 03 is the proof gate:

```text
Audio: low city hum, carpet-muffled movement, soft lamp buzz.
```

Its completed audio path will be:

```text
video prompt Audio: cue
        |
        v
Stable Audio Open Small worker
        |
        v
Deathworld/audio/ambience/shot-03.wav
        |
        + Jason dialogue at 0.75 seconds
        + Kerk dialogue at 6.5 seconds
        v
Deathworld/audio/mixes/shot-03.wav
        + silent raw video
        v
Deathworld/clips/final/shot-03.mp4
```

Do not replace Raven with this model. Speech, ambience, timed Foley, and music
remain separate production concerns.

## Requirements

- **REQ-AMB-001:** Generate ambience locally from the authoritative `Audio:`
  cue in a shot's video prompt.
- **REQ-AMB-002:** Use `stabilityai/stable-audio-open-small` as the initial
  provider and keep its dependency-heavy runtime outside the standard-library
  storyboard process.
- **REQ-AMB-003:** Require explicit acceptance of the gated model terms before
  downloading weights; normal storyboard runs must never install packages,
  download models, or imply license acceptance.
- **REQ-AMB-004:** Produce an exact shot-duration, 48 kHz, stereo PCM16 WAV that
  is directly compatible with `build_shot_mix`.
- **REQ-AMB-005:** Make generation reproducible from the model revision,
  prompt, duration, seed, settings, runtime manifest, and normalization policy.
- **REQ-AMB-006:** Reuse a generated WAV only when its fingerprint, checksum,
  format, and duration all validate.
- **REQ-AMB-007:** Publish generated WAVs and sidecars atomically and remove
  partial outputs after failures or interruption.
- **REQ-AMB-008:** Keep the model loaded across a selected batch instead of
  loading it once per shot.
- **REQ-AMB-009:** Integrate ambience generation into `--audio-only`, normal
  full runs, dry runs, `--shots`, and `--force-audio` without changing existing
  dialogue behavior.
- **REQ-AMB-010:** Preserve support for manually supplied `ambience_file` WAVs
  and for storyboards that do not configure generated ambience.
- **REQ-AMB-011:** Validate configuration, prompt cues, duration limits, paths,
  setup manifests, and output media offline before starting the model.
- **REQ-AMB-012:** Prove acceptable quality and runtime on shot 03 before
  enabling generation for the complete Deathworld storyboard.
- **REQ-AMB-013:** Document licensing, setup, cache locations, commands, schema,
  generated files, and the distinction between ambience and timed Foley.

## Scope

### Included in the first release

- Local text-to-audio ambience generation on macOS arm64.
- Stable Audio Open Small, pinned by Hugging Face model revision.
- Shot durations from 1 through 11 seconds.
- One deterministic ambience bed per configured shot.
- Exact-duration normalization and existing dialogue/mix/mux integration.
- One-off ambience generation for prompt development and listening review.
- Offline unit tests plus one opt-in installed-runtime integration test.

### Deferred

- Timed Foley events such as a footstep at an exact action cue.
- Video-conditioned Foley generation.
- Automatic semantic splitting of one `Audio:` cue into multiple layers.
- Stable Audio Open 1.0 fallback for shots longer than 11 seconds.
- LiteRT conversion and native Arm optimization.
- Linux, Windows, hosted-provider, and commercial-provider adapters.
- Automatic candidate ranking. The proof harness may generate several seeded
  candidates, but production selects a recorded seed explicitly.

## Technical Context

The current mixer in `storyboard_media.py` already accepts an optional
`audio.ambience_file`, loops it when necessary, trims it to the shot duration,
resamples it to 48 kHz stereo, mixes dialogue at configured cue times, and
includes the ambience checksum in the mix fingerprint. That behavior remains
the downstream contract.

The missing layer is upstream generation. It must fit these repository
constraints:

- `run_storyboard.py` and validation remain standard-library Python.
- Model dependencies and weights are local, optional, and untracked.
- FFmpeg and ffprobe remain the media normalization and inspection tools.
- Generated files are safe to cache but are not treated as valid merely
  because they exist.
- The runner and `.cline/skills/storyboard-film/templates/run_storyboard.py`
  must remain byte-identical.

Stable Audio Open Small is approximately 497 million parameters and generates
up to 11 seconds of 44.1 kHz stereo audio. Its standard profile uses eight
sampling steps and CFG scale 1.0. The target machine is an Apple M1 Max with
64 GB unified memory. Begin with the supported CPU path; consider LiteRT only
after measuring the complete shot-03 workflow.

The Stability AI Community License permits research and personal use. Limited
commercial use is available below USD 1,000,000 aggregate annual revenue after
registration with Stability AI. Setup and documentation must retain the
upstream notice and explain that a separate license is required after crossing
that threshold.

## Architecture

```mermaid
graph LR
    A[storyboard.json] --> B[Ambience validator]
    C[shot video prompt] --> D[Audio cue parser]
    D --> B
    B --> E[Stable Audio provider adapter]
    E --> F[Isolated persistent JSONL worker]
    F --> G[Stable Audio Open Small]
    G --> H[Temporary 44.1 kHz stereo WAV]
    H --> I[FFmpeg normalize and trim]
    I --> J[Atomic ambience WAV and JSON sidecar]
    J --> K[Existing shot mixer]
    L[Raven dialogue WAVs] --> K
    K --> M[Exact-duration shot mix]
    N[Silent raw video] --> O[Existing muxer]
    M --> O
    O --> P[Final clip]
```

### Ownership boundaries

`storyboard_ambience.py` owns schema validation, prompt extraction,
fingerprints, cache decisions, WAV validation, atomic publication, and batch
orchestration. It must not import Torch, Stable Audio Tools, Hugging Face Hub,
NumPy, or torchaudio.

`ambience_providers/stable_audio_open_small.py` owns the standard-library
adapter and lifecycle for a persistent worker subprocess. It sends one JSON
request per line and receives one JSON result per line. Stderr is reserved for
diagnostics so model logs cannot corrupt the protocol.

`tools/stable_audio_worker.py` runs only under the isolated model environment.
It imports the heavyweight packages, loads the model once, handles requests
serially, writes only temporary source WAVs, and returns structured failures.
It does not parse storyboards, choose paths, normalize final media, or decide
cache validity.

`storyboard_media.py` continues to own deterministic mixing and muxing. Its
public ambience-file behavior should require no semantic change.

## Proposed Files

```text
generate_ambience.py
storyboard_ambience.py
ambience_providers/
  __init__.py
  stable_audio_open_small.py
tools/
  setup_stable_audio.py
  stable_audio_worker.py
tests/
  test_storyboard_ambience.py
  test_stable_audio_open_small.py
  test_stable_audio_integration.py
docs/
  stable-audio-open-small-implementation-plan.md
```

Existing files to update:

```text
run_storyboard.py
storyboard_audio.py
storyboard_media.py                 # tests or small shared helpers only
README.md
THIRD_PARTY_NOTICES.md
.gitignore
Deathworld/storyboard.json          # shot-03 proof first
.cline/skills/storyboard-film/SKILL.md
.cline/skills/storyboard-film/templates/run_storyboard.py
.cline/skills/storyboard-film/templates/storyboard.json
```

## Storyboard Contract

Keep `audio.ambience_file` as the mixer input and add a generation declaration.
Do not duplicate the prose cue from the video prompt in JSON.

```json
{
  "audio": {
    "mode": "postproduction",
    "ambience": {
      "provider": "stable_audio_open_small",
      "model": "stabilityai/stable-audio-open-small",
      "seed": 1203,
      "steps": 8,
      "cfg_scale": 1.0
    },
    "ambience_file": "Deathworld/audio/ambience/shot-03.wav",
    "mix_file": "Deathworld/audio/mixes/shot-03.wav",
    "output_file": "Deathworld/clips/final/shot-03.mp4"
  }
}
```

The associated `video.prompt_file` supplies the exact `Audio:` cue. Validation
requires exactly one non-empty cue for generated ambience. The parser reads the
cue text until the next recognized section marker (`Says:`, `Ends`, or
`Duration:`), preserving wrapped text while collapsing whitespace for model
input and fingerprinting.

Provider defaults may live under `project.ambience_defaults` once more than one
shot uses the same profile:

```json
{
  "project": {
    "ambience_defaults": {
      "provider": "stable_audio_open_small",
      "model": "stabilityai/stable-audio-open-small",
      "steps": 8,
      "cfg_scale": 1.0
    }
  }
}
```

Shot values override project defaults. A shot must still provide an explicit
seed so an approved result cannot silently change when shot order changes.

Manual ambience remains valid: an `ambience_file` without an `ambience` object
means "use this existing file; do not generate it." No ambience object and no
ambience file preserve the current dialogue-over-silence behavior.

## Runtime and Setup Contract

The initial setup command is explicit:

```bash
python3 tools/setup_stable_audio.py --validate-only
python3 tools/setup_stable_audio.py --accept-model-terms
python3 tools/setup_stable_audio.py --check-installation
```

Setup performs these steps:

1. Verify macOS arm64, Python, FFmpeg, disk space, and a usable Hugging Face
   login for the gated repository.
2. Display the model ID, pinned revision, Stability AI Community License
   summary, download/install estimate, and local cache destination.
3. Require `--accept-model-terms`; never infer acceptance from an existing Hugging
   Face login or a normal generation command.
4. Create a versioned virtual environment and install pinned inference-only
   dependencies without modifying the repository interpreter.
5. Download the pinned model snapshot into the Hugging Face cache.
6. Start the worker, load the model, run a short non-production smoke
   generation, and verify the resulting WAV.
7. Atomically publish an installation manifest only after every check passes.

Use the platform cache rather than the repository:

```text
~/Library/Caches/ai-video-generator/stable-audio-open-small/
  <runtime-version>/
    venv/
    manifest.json
    smoke-test.wav
```

The manifest records:

- Schema and installer-policy versions.
- Model repository and immutable revision.
- Python and package versions.
- Worker and setup-script SHA-256 values.
- Platform and architecture.
- Model snapshot path and required-file checksums where available.
- Terms-acceptance timestamp and license identifier.
- Smoke-test result and media metadata.

Normal generation validates the manifest and fails with the exact setup command
when installation is absent or stale. It does not repair the environment
implicitly.

## Generation and Cache Contract

Each request contains:

```json
{
  "request_id": "shot-03",
  "prompt": "low city hum, carpet-muffled movement, soft lamp buzz.",
  "duration_seconds": 10.0,
  "seed": 1203,
  "steps": 8,
  "cfg_scale": 1.0,
  "output_file": "/absolute/path/to/source.part.wav"
}
```

The worker validates the request, uses a request-local seeded Torch generator,
and returns the source WAV metadata. The parent process then uses FFmpeg to:

- Resample to 48,000 Hz.
- Preserve stereo output.
- Remove non-finite or invalid media through probing failure.
- Apply a short fade-in and fade-out to avoid edge clicks.
- Pad only within a small encoder-rounding tolerance and trim to the exact shot
  duration.
- Encode PCM signed 16-bit little-endian WAV.

Do not loop generated ambience during normalization. A successful model result
must cover the requested duration. The existing mixer's loop behavior remains
useful for deliberately supplied short ambience assets, but generated assets
must independently satisfy the exact-duration contract.

The sidecar fingerprint includes:

- Sidecar schema, text policy, generation policy, and normalization policy
  versions.
- Shot ID and normalized `Audio:` cue.
- Model repository and immutable revision.
- Duration, seed, steps, and CFG scale.
- Runtime-manifest digest and relevant package versions.
- Worker-script digest.
- FFmpeg normalization arguments.
- Final WAV path, SHA-256, duration, sample rate, channels, and sample format.

Reuse requires every fingerprint field to match, the WAV checksum to match,
and an independent media probe to confirm exact duration, one audio stream,
48 kHz, stereo, and PCM16. A corrupt WAV or sidecar causes regeneration rather
than reuse.

## CLI and Runner Behavior

Add a focused manual command:

```bash
python3 generate_ambience.py \
  --prompt "low city hum, carpet-muffled movement, soft lamp buzz" \
  --duration 10 --seed 1203 \
  --output Deathworld/audio/ambience/shot-03.wav
```

The command uses the same provider, fingerprint, normalization, and atomic
publication code as storyboard generation. An optional `--candidates 3` mode
writes seed-labelled alternatives for listening review but does not choose one
automatically.

Extend storyboard commands as follows:

- `--validate-dialogue`: preserve its current meaning and behavior.
- Add `--validate-audio`: validate dialogue plus generated/manual ambience
  configuration, prompt cues, paths, timing, and local files without loading a
  model.
- Add `--ambience-only`: generate or reuse configured ambience WAVs and exit.
- `--audio-only`: generate/reuse ambience, generate/reuse dialogue, then build
  exact-duration mixes.
- `--mix-audio`: never generate; require configured ambience/dialogue files and
  rebuild/reuse mixes and final muxes.
- Normal run: generate/reuse ambience before dialogue and mixing.
- `--force-audio`: regenerate both dialogue and generated ambience. A later
  release may split this into more granular force flags if needed.
- `--dry-run`: show cue source, output path, model, seed, and whether each stage
  would generate or reuse without loading the model.
- `--shots`: constrain ambience exactly as it constrains dialogue and media.

The batch opens one provider worker for all selected generated-ambience shots
and closes it cleanly on success, failure, or interruption. One failed shot is
reported with its shot ID and structured error; normal fail-fast/summary policy
continues to apply.

## Prompt Policy

The initial implementation sends the normalized `Audio:` cue faithfully. It
may add one versioned provider suffix:

```text
Realistic dry cinematic ambience and Foley. No music, no speech, no voices.
```

The suffix must be visible in the sidecar and fingerprint. It must not be
silently changed because prompt-policy changes invalidate approved audio.

For shot 03, the proof should compare at least these two forms:

```text
low city hum, carpet-muffled movement, soft lamp buzz.
```

```text
Interior apartment at night. Continuous low distant city traffic hum through
closed windows, faint steady electrical lamp buzz, one person rising and taking
two soft muffled steps on thick carpet. Realistic dry cinematic ambience and
Foley. No music, no speech, no voices.
```

The second is expected to produce better semantic separation, but adopting it
requires changing the authoritative `Audio:` cue in the video prompt rather
than hiding a rewritten prompt in code.

## Implementation Phases and Tasks

### Phase 0: Reproducibility and listening proof

- [x] **T001 [Plan:0.1]** Record the model ID, immutable revision, license URL,
  expected package versions, and disk estimate in
  `experiments/stable-audio-open-small-phase0/README.md`.
- [x] **T002 [Plan:0.2]** Build a disposable local harness under
  `experiments/stable-audio-open-small-phase0/` that generates 10-second shot-03
  candidates without changing production code.
- [x] **T003 [Plan:0.3]** Generate at least three fixed-seed candidates from the
  literal and expanded shot-03 prompts and record load time, generation time,
  peak memory where practical, output format, and failures.
- [x] **T004 [Plan:0.4]** Perform a blinded listening review for prompt fidelity,
  unwanted music/speech, continuity, edge artifacts, stereo quality, and
  suitability beneath dialogue.
- [x] **T005 [Plan:0.5]** Select and record the production seed/profile. Stop the
  implementation if no candidate provides an acceptable low-level ambience
  bed after mixing beneath dialogue.

Phase 0 exit criteria: one approved shot-03 ambience candidate; reproducible
seed and settings; measured runtime acceptable for offline batch generation;
license and gated-access workflow understood.

### Phase 1: Setup and isolated worker

- [ ] **T006 [Plan:1.1]** Implement offline platform, dependency, disk, login,
  and gated-access preflight in `tools/setup_stable_audio.py`.
- [ ] **T007 [Plan:1.2]** Implement explicit terms acceptance, a pinned isolated
  environment, model download, smoke generation, and atomic manifest publication
  in `tools/setup_stable_audio.py`.
- [ ] **T008 [P] [Plan:1.3]** Add required model attribution and commercial-use
  conditions to `THIRD_PARTY_NOTICES.md` and setup output.
- [ ] **T009 [Plan:1.4]** Implement the JSONL request loop, one-time model load,
  deterministic generation, temporary output, and structured error responses in
  `tools/stable_audio_worker.py`.
- [ ] **T010 [Plan:1.5]** Implement manifest loading, worker lifecycle, timeout,
  stderr capture, request/response validation, and clean shutdown in
  `ambience_providers/stable_audio_open_small.py`.
- [ ] **T011 [P] [Plan:1.6]** Ignore local environments, model artifacts,
  temporary WAVs, logs, and generated candidate directories in `.gitignore`.

Phase 1 exit criteria: setup is explicit and idempotent; normal provider startup
performs no installation or download; one worker can generate two requests
without reloading the model; stale manifests fail with actionable guidance.

### Phase 2: Core ambience contracts

- [ ] **T012 [Plan:2.1]** Define provider-neutral request, result, and provider
  protocol types in `ambience_providers/__init__.py`.
- [ ] **T013 [Plan:2.2]** Implement `Audio:` cue extraction, schema merging,
  safe-path validation, 1-11 second duration validation, explicit seed checks,
  and manual/generated ambience distinctions in `storyboard_ambience.py`.
- [ ] **T014 [Plan:2.3]** Implement canonical fingerprints, sidecar validation,
  checksum verification, and cache decisions in `storyboard_ambience.py`.
- [ ] **T015 [Plan:2.4]** Implement FFmpeg normalization, media probing,
  exact-duration enforcement, fades, atomic WAV publication, and cleanup in
  `storyboard_ambience.py`.
- [ ] **T016 [Plan:2.5]** Implement selected-shot batch generation with a single
  provider lifecycle in `storyboard_ambience.py`.
- [ ] **T017 [Plan:2.6]** Implement `generate_ambience.py` as a thin manual and
  diagnostic entry point over the same production contracts.

Phase 2 exit criteria: fake-provider tests can prove deterministic generation,
reuse, invalidation, corruption recovery, exact media format, path safety, and
atomic cleanup without model access.

### Phase 3: Storyboard integration

- [ ] **T018 [Plan:3.1]** Add `--validate-audio`, `--ambience-only`, dry-run
  reporting, and selected-shot ambience helpers to `run_storyboard.py`.
- [ ] **T019 [Plan:3.2]** Generate ambience before dialogue/mixing in
  `--audio-only` and normal runs, while keeping `--mix-audio` generation-free
  and preserving manual ambience files.
- [ ] **T020 [Plan:3.3]** Make `--force-audio`, failures, shutdown, and summary
  output cover both dialogue and generated ambience without changing existing
  Raven cache behavior.
- [ ] **T021 [Plan:3.4]** Copy the completed runner to
  `.cline/skills/storyboard-film/templates/run_storyboard.py` and enforce byte
  parity in validation.
- [ ] **T022 [P] [Plan:3.5]** Extend
  `.cline/skills/storyboard-film/templates/storyboard.json` with a generated
  ambience example that remains valid without installed model weights.
- [ ] **T023 [Plan:3.6]** Update `Deathworld/storyboard.json` for shot 03 only,
  adding the provider declaration, approved seed, and
  `Deathworld/audio/ambience/shot-03.wav` output.

Phase 3 exit criteria: `--ambience-only --shots shot-03`, `--audio-only --shots
shot-03`, and `--mix-audio --shots shot-03` each have distinct, documented,
correct behavior; existing dialogue-only storyboards remain compatible.

### Phase 4: Verification and documentation

- [ ] **T024 [Plan:4.1]** Add parser, schema, path, duration, settings,
  fingerprint, reuse, stale-sidecar, corrupt-WAV, atomic-output, and fake-provider
  tests in `tests/test_storyboard_ambience.py`.
- [ ] **T025 [P] [Plan:4.2]** Add setup-manifest and JSONL worker protocol tests
  that do not import model dependencies in
  `tests/test_stable_audio_open_small.py`.
- [ ] **T026 [Plan:4.3]** Extend `tests/test_storyboard_media.py` to prove an
  exact-duration generated ambience WAV is included in the mix fingerprint and
  that changing it invalidates the mix.
- [ ] **T027 [Plan:4.4]** Extend `tests/test_run_storyboard_dialogue.py` or split
  runner tests to cover all new mode combinations, dry-run output, shot
  selection, provider reuse, and failure reporting.
- [ ] **T028 [Plan:4.5]** Add one opt-in installed-runtime test in
  `tests/test_stable_audio_integration.py`; skip it with a clear reason when the
  setup manifest is unavailable.
- [ ] **T029 [Plan:4.6]** Document setup, schema, commands, cache behavior,
  licensing, manual ambience compatibility, and generated file layout in
  `README.md` and the storyboard-film skill.
- [ ] **T030 [Plan:4.7]** Run Python syntax checks, the complete unit suite,
  runner/template parity, template JSON validation, editor diagnostics,
  `git diff --check`, and the opt-in model test on the target M1 Max.
- [ ] **T031 [Plan:4.8]** Listen to the final shot-03 mix and muxed clip at normal
  and dialogue-focused levels; record approval before expanding the schema to
  other Deathworld shots.

Phase 4 exit criteria: all offline checks pass; the installed-runtime test
produces a conforming WAV; shot 03 has an approved ambience/dialogue mix and a
final clip with one video and one audio stream of the intended duration.

### Phase 5: Controlled Deathworld rollout

- [ ] **T032 [Plan:5.1]** Classify each remaining Deathworld `Audio:` cue as
  continuous ambience, combined ambience/Foley, timed Foley, music, or native
  video audio.
- [ ] **T033 [Plan:5.2]** Configure only continuous or acceptably combined beds
  for local generation; leave timing-critical Foley deferred rather than
  allowing randomly placed effects.
- [ ] **T034 [Plan:5.3]** Generate fixed-seed candidates shot by shot, record the
  approved seed/profile in `storyboard.json`, and review each under dialogue.
- [ ] **T035 [Plan:5.4]** Run the complete audio-only pipeline and verify every
  generated ambience sidecar, mix sidecar, duration, checksum, and cache-reuse
  path before rendering or rerendering video.

## Validation Matrix

| Layer | Required checks |
|---|---|
| Cue parser | Single-line and wrapped cues; missing, empty, and duplicate `Audio:` sections; section-boundary handling |
| Schema | Defaults and overrides; manual versus generated ambience; provider/model/settings types; explicit seed; 1-11 second limit |
| Safety | Paths remain under the base directory; output differs from prompt/input; temporary paths are removed |
| Provider | One model load per batch; deterministic request seed; malformed JSON; worker crash; timeout; stderr diagnostics; clean shutdown |
| Cache | Matching reuse; prompt/seed/model/revision/settings/runtime/policy invalidation; corrupt sidecar; corrupt or replaced WAV |
| Media | Exact duration; 48 kHz; stereo; PCM16; fade policy; no unexpected streams; atomic publication |
| Runner | `--validate-audio`; `--ambience-only`; `--audio-only`; `--mix-audio`; normal run; dry run; force; selected shots; no configured ambience |
| Regression | Existing Raven generation, dialogue validation, manual ambience, mixing, muxing, templates, and stdlib-only runner imports |
| Listening | Prompt fidelity; no speech/music; stable room tone; no obvious seam or click; dialogue intelligibility; acceptable stereo image |

## Risks and Mitigations

### Apple Silicon performance

The published Python example selects CUDA or CPU and does not promise MPS
support. Start on CPU and measure. The 0.5B model, eight-step sampler, M1 Max,
and 64 GB memory make feasibility likely, but the plan does not assume a target
speed before Phase 0 evidence. LiteRT is an optimization milestone, not an MVP
dependency.

### Gated model and mutable dependencies

Pin the model by immutable revision and pin the isolated package set. Store no
token in repository files or manifests. A Hugging Face login grants download
access but is not treated as acceptance by this project.

### Prompt ambiguity and music leakage

Short cues can be underspecified, and combined cues do not define exact event
timing. Keep prompt text reviewable, use fixed candidate seeds, explicitly say
"No music, no speech, no voices" where appropriate, and reject rather than
automatically publish poor generations.

### Foley timing

Stable Audio generates a whole waveform from a caption; it does not guarantee
that footsteps align with Jason rising. Use the combined result only if the
shot-03 review passes. Otherwise narrow the first release to city hum and lamp
buzz and add a future `audio.sfx[]` timeline with independently generated or
recorded Foley clips.

### Loudness and dialogue masking

Peak normalization alone can make ambience too prominent. Keep generated beds
at a versioned conservative gain in the shot mixer or add an explicit
`audio.ambience_gain_db` schema field with a safe default. Do not bake an
unrecorded manual gain decision into the WAV.

### Long shots

Reject generated ambience above 11 seconds in the initial provider. Do not
silently loop or truncate at generation time. A later provider profile may use
Stable Audio Open 1.0 for up to 47 seconds or a reviewed crossfade-extension
policy.

## Acceptance Criteria

The first release is complete when:

1. Setup can install and validate a pinned Stable Audio Open Small runtime on
   the target M1 Max without changing the repository Python environment.
2. A normal run never downloads models, installs packages, or accepts terms.
3. Shot 03 produces a deterministic, exact 10-second, 48 kHz stereo PCM16
   ambience WAV and a complete fingerprint sidecar.
4. Repeating the same command reuses the ambience; changing the cue, seed,
   duration, settings, runtime, policy, or WAV contents invalidates reuse.
5. `--audio-only --shots shot-03` generates/reuses ambience and Raven dialogue,
   then builds the exact-duration mix.
6. `--mix-audio --shots shot-03` performs no generation and can mux the existing
   mix with the silent raw clip.
7. Existing storyboards with no ambience generation or a manual
   `ambience_file` retain their current behavior.
8. Offline tests pass without model weights or network access, and the opt-in
   installed-runtime test passes when setup is present.
9. Listening review confirms useful ambience, no unintended speech or music,
   no edge clicks, and intelligible Jason/Kerk dialogue in the final mix.

## Requirement Mapping

| Requirement | Plan items | Implementation evidence |
|---|---|---|
| REQ-AMB-001 | 2.2, 3.1, 3.2 | `storyboard_ambience.py`, `run_storyboard.py` |
| REQ-AMB-002 | 1.2, 1.4, 1.5 | `tools/setup_stable_audio.py`, `tools/stable_audio_worker.py`, `ambience_providers/stable_audio_open_small.py` |
| REQ-AMB-003 | 1.1, 1.2, 4.6 | Setup manifest, `README.md`, `THIRD_PARTY_NOTICES.md` |
| REQ-AMB-004 | 2.4, 2.5, 4.3 | Canonical ambience WAV, `storyboard_media.py` mix |
| REQ-AMB-005 | 2.3, 2.4 | Ambience JSON sidecar and policy constants |
| REQ-AMB-006 | 2.3, 4.1 | Cache validation tests and media probes |
| REQ-AMB-007 | 1.2, 2.4, 4.1 | Atomic manifest/WAV publication and cleanup tests |
| REQ-AMB-008 | 1.4, 1.5, 2.5 | Persistent JSONL worker and lifecycle tests |
| REQ-AMB-009 | 3.1, 3.2, 3.3, 4.4 | Runner modes and orchestration tests |
| REQ-AMB-010 | 2.2, 3.2, 4.3 | Manual ambience regression tests |
| REQ-AMB-011 | 1.1, 2.2, 4.1, 4.2 | Offline validators and setup-manifest tests |
| REQ-AMB-012 | 0.1-0.5, 3.6, 4.8 | Phase-0 report, shot-03 assets, listening approval |
| REQ-AMB-013 | 1.3, 4.6, 5.1 | Notices, `README.md`, storyboard-film skill |

## Follow-on Design: Timed Foley

After ambience beds are stable, add an explicit timeline instead of asking one
whole-shot generation to place transient effects correctly:

```json
{
  "audio": {
    "sfx": [
      {
        "id": "jason-rises",
        "prompt": "two soft muffled steps and clothing movement on thick carpet",
        "start_seconds": 0.2,
        "duration": 2.0,
        "seed": 1204,
        "output_file": "Deathworld/audio/sfx/shot-03-jason-rises.wav"
      }
    ]
  }
}
```

That extension should reuse the provider, setup, fingerprints, normalization,
and atomic output from this plan, while adding timeline placement to the mixer.
It is deliberately excluded from the ambience MVP so shot 03 can validate the
model and runtime with the smallest complete production path.