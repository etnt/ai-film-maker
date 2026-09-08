# Character Voice Consistency Implementation Plan

## Status

Proposed implementation plan. No runtime support has been implemented yet.

## Problem

OpenRouter's general video API can enable or disable native audio, but it does
not expose a provider-neutral reusable voice asset. Separately generated video
jobs are stateless, so describing the same voice in every prompt cannot ensure
that a recurring character keeps the same voice across shots.

A few specialized models expose provider-specific controls. For example,
`heygen/avatar-iv` advertises `voice_id` and `voice_settings`, while some Wan
models advertise an `audio` passthrough input. These are useful optional paths,
but they are not a portable voice system for every video model.

The reliable solution is to treat each character's voice as a production asset:
generate dialogue with a stable TTS voice ID, store the resulting audio per
shot, render the visual clip without native dialogue, and combine picture and
audio in a deterministic post-production stage.

## Goals

- Give every speaking character a stable, reusable voice configuration.
- Preserve source dialogue verbatim and associate each line with one character.
- Generate reproducible, cacheable audio files before paid video rendering.
- Keep the core storyboard pipeline provider-neutral.
- Allow specialized video models to consume generated dialogue audio when they
  support it.
- Produce final clips with synchronized dialogue, ambience, and sound effects.
- Preserve the existing standard-library-only Python implementation where
  practical; use `ffmpeg`/`ffprobe` as explicit external runtime tools.
- Make every paid or destructive stage previewable and resumable.

## Non-goals

- Training or cloning a voice through OpenRouter. OpenRouter currently has no
  general voice-asset creation endpoint.
- Guaranteeing voice identity from prompt text or a video-generation seed.
- Building a digital audio workstation or a full nonlinear editor.
- Storing provider API keys or voice-training samples in `storyboard.json`.
- Silently cloning a real person's voice. A voice may only be used when the
  producer owns it or has explicit permission to use it.

## Recommended Architecture

```mermaid
graph LR
    A[storyboard.json] --> B[Dialogue validator]
    B --> C[TTS provider adapter]
    C --> D[audio/dialogue/*.wav]
    D --> E[Audio timeline builder]
    F[audio/music and SFX] --> E
    E --> G[audio/mixes/*.wav]
    A --> H[Silent video rendering]
    H --> I[clips/raw/*.mp4]
    G --> J[FFmpeg mux]
    I --> J
    J --> K[clips/final/*.mp4]
    D -. optional audio conditioning .-> H
```

The pipeline has three independent artifact classes:

1. **Voice definition**: a stable provider and `voice_id` for each character.
2. **Dialogue render**: one audio file and metadata sidecar for each dialogue
   segment.
3. **Shot mix**: a duration-matched audio track combined with the visual clip.

This separation allows a visual shot to be rerolled without paying to generate
speech again, or a voice to be changed without regenerating the start image.

## Proposed Storyboard Schema

### Project voice registry

Add `project.voices`. Keys should normally match keys in `project.characters`.
Do not place API keys in this object.

```json
{
  "project": {
    "characters": {
      "the_repairman": "...",
      "the_old_man": "..."
    },
    "voices": {
      "the_repairman": {
        "provider": "elevenlabs",
        "voice_id": "<provider voice id>",
        "model": "<provider model id>",
        "settings": {
          "stability": 0.75,
          "similarity_boost": 0.85
        }
      },
      "the_old_man": {
        "provider": "elevenlabs",
        "voice_id": "<provider voice id>",
        "model": "<provider model id>",
        "settings": {
          "stability": 0.8,
          "similarity_boost": 0.9
        }
      }
    }
  }
}
```

`provider`, `voice_id`, and `model` identify the voice asset. `settings` is an
opaque provider-specific object whose supported keys are validated by its
adapter. Secrets come from environment variables such as
`ELEVENLABS_API_KEY`, never from the storyboard.

### Structured dialogue

Add a `dialogue` array to each shot. This becomes the machine-readable source
of truth for speech; the `Says:` lines in video prompts remain human/model-facing
copies that must match it exactly.

```json
{
  "id": "shot-02",
  "dialogue": [
    {
      "id": "shot-02-line-01",
      "character": "the_repairman",
      "text": "I quit.",
      "start_seconds": 0.8,
      "output_file": "The-Repairman/audio/dialogue/shot-02-line-01.wav"
    },
    {
      "id": "shot-02-line-02",
      "character": "the_old_man",
      "text": "You cannot quit.",
      "start_seconds": 3.4,
      "output_file": "The-Repairman/audio/dialogue/shot-02-line-02.wav"
    }
  ],
  "audio": {
    "mode": "postproduction",
    "ambience_file": "The-Repairman/audio/ambience/office.wav",
    "mix_file": "The-Repairman/audio/mixes/shot-02.wav",
    "output_file": "The-Repairman/clips/shot-02.mp4"
  },
  "video": {
    "audio": false,
    "output_file": "The-Repairman/clips/raw/shot-02.mp4"
  }
}
```

Rules:

- `dialogue[].character` must resolve to `project.voices`.
- `dialogue[].text` must exactly match the assigned source line and the
  corresponding `Says:` text in the video prompt.
- `start_seconds` is relative to the start of the shot and defaults to `0`.
- Dialogue IDs and output paths must be unique.
- The rendered segment must end within `video.duration`, allowing a configurable
  tail margin such as 250 ms.
- `audio.mode` is one of `native`, `postproduction`, or `conditioned`.
- `native` preserves the current behavior and cannot guarantee voice identity.
- `postproduction` renders silent video and muxes managed speech afterwards.
- `conditioned` supplies managed speech to a compatible video provider, then
  still validates the returned clip and optionally replaces/mixes its audio.

## File Layout

```text
<Project>/
  audio/
    dialogue/
      shot-02-line-01.wav
      shot-02-line-01.json
    ambience/
      office.wav
    mixes/
      shot-02.wav
      shot-02.json
  clips/
    raw/
      shot-02.mp4
    final/
      shot-02.mp4
```

Each dialogue sidecar should record the provider, model, voice ID, settings,
input-text hash, request/job ID when available, duration, output format, and
cost. The sidecar allows exact cache validation without storing credentials.

## Command-Line Contract

Extend `run_storyboard.py` with explicit stages:

```bash
python3 run_storyboard.py --validate-dialogue
python3 run_storyboard.py --voices-only
python3 run_storyboard.py --audio-only
python3 run_storyboard.py --clips-only
python3 run_storyboard.py --mix-audio
python3 run_storyboard.py --shots shot-02,shot-03 --force-audio
python3 run_storyboard.py --dry-run --audio-only
```

Proposed behavior:

| Switch | Behavior |
|---|---|
| `--validate-dialogue` | Validate voice references, verbatim text coverage, timing, and output-path uniqueness without network calls. |
| `--voices-only` | Generate missing dialogue segments and stop. |
| `--audio-only` | Generate dialogue, build shot mixes, and stop before video generation. |
| `--clips-only` | Render raw visual clips without generating or mixing speech. |
| `--mix-audio` | Build mixes and mux existing raw clips into final clips. |
| `--force-audio` | Regenerate dialogue even when its sidecar hash matches. |
| `--voice-provider` | Optional run-level provider override for testing; voice IDs still come from the registry. |

A normal full run with managed voices should execute:

1. Validate dialogue and voice configuration.
2. Generate missing dialogue audio.
3. Confirm dialogue fits the shot durations.
4. Generate reference and start images.
5. Render raw clips with native audio disabled.
6. Build shot audio mixes.
7. Mux final clips.

The existing `--shots` selection must apply consistently to every new stage.
Existing artifacts should be reused unless their content hash changes or a
matching force flag is supplied.

## Component Design

### 1. Dialogue validation

Add pure validation functions to `run_storyboard.py` or a small
`storyboard_audio.py` module if the runner becomes unwieldy.

Checks should include:

- Every dialogue character has a voice configuration.
- Every dialogue entry has a stable ID and non-empty text.
- Output paths remain inside the configured base directory.
- Dialogue text is represented verbatim in the shot's video prompt.
- Segment start times are non-negative and ordered.
- Generated segment durations fit the shot.
- Native video dialogue is disabled for `postproduction` mode.
- Selected shots and referenced voice keys exist.

The first implementation should not infer speakers by parsing natural-language
`Says:` lines. Existing projects should be migrated once to structured dialogue
and then validated against the prompts.

### 2. TTS provider interface

Define a narrow adapter protocol:

```python
class VoiceProvider(Protocol):
    def synthesize(self, request: VoiceRequest) -> VoiceResult:
        ...
```

`VoiceRequest` should contain text, voice ID, model, settings, output format,
and an idempotency key where supported. `VoiceResult` should contain audio
bytes or a downloaded path plus provider metadata and cost.

Start with one provider adapter selected after confirming the desired provider
and account. Keep HTTP transport in the standard library, following the retry
and error-reporting conventions already used by `generate_video.py`.

Provider adapters must:

- Read credentials only from environment variables or an explicit CLI secret.
- Reject unknown settings rather than silently ignoring them.
- Avoid retrying a potentially accepted billable POST unless the provider
  offers idempotency keys.
- Normalize output to mono or stereo PCM WAV at a documented sample rate before
  mixing.
- Write the audio and sidecar atomically so interrupted requests do not leave a
  valid-looking partial artifact.

### 3. Cache and reproducibility

Calculate a SHA-256 fingerprint from:

- Dialogue text.
- Provider and model.
- Voice ID.
- Canonically serialized voice settings.
- Requested output format and sample rate.

Reuse a dialogue file only when its sidecar fingerprint matches. A changed line
or voice setting should invalidate only the affected segment and downstream
shot mix, not visual assets or unrelated shots.

### 4. Timing and duration validation

Use `ffprobe` to measure generated segment and video durations. Fail before
video generation when a line cannot fit its assigned shot.

MVP timing policy:

- Place each segment at `start_seconds`.
- Do not time-stretch voices automatically.
- Require segments in a shot not to overlap unless `allow_overlap` is explicit.
- Require the final segment to end before `video.duration - tail_margin`.
- Report the minimum shot duration needed when validation fails.

A later phase may support provider speaking-rate controls or high-quality
bounded time stretching, but it should never silently truncate dialogue.

### 5. Shot audio mixing

Use FFmpeg filters to place each dialogue segment on the shot timeline and mix
optional ambience/SFX:

- Normalize all inputs to a common sample rate and channel layout.
- Apply `adelay` from `start_seconds`.
- Mix with `amix`.
- Pad or trim the final mix to exactly `video.duration`.
- Apply conservative loudness normalization and prevent clipping.
- Write a mix sidecar containing input fingerprints and the exact FFmpeg argv.

Commands must be constructed as argument arrays, not shell strings. Validate
`ffmpeg` and `ffprobe` availability once at startup and print installation
guidance when unavailable.

### 6. Video rendering modes

#### Post-production mode: default

Pass `--no-audio` to `generate_video.py`. The visual prompt should describe
mouth movement and performance but should not ask the model to invent a voice.
After generation, mux the deterministic shot mix into the raw clip.

This is the most portable mode and guarantees the audible voice identity. It
does not guarantee perfect lip synchronization.

#### Conditioned mode: optional provider extension

For providers that accept audio input, add a provider-specific mapping from the
shot mix to OpenRouter's `provider.options`. Confirm the live model's
`allowed_passthrough_parameters` before submission and validate the exact
provider payload against its current documentation.

Initial candidates are Wan models advertising an `audio` passthrough field.
This path must remain opt-in because support and semantics differ by provider.

#### Talking-avatar mode: optional provider extension

For `heygen/avatar-iv`, map a configured provider voice to its advertised
`voice_id` and `voice_settings` passthrough fields. This is appropriate for
portrait/talking-head shots, not a replacement for the general cinematic
pipeline. Voice creation or enrollment remains an upstream provider operation.

### 7. Final mux

For post-production mode, combine the raw video stream and shot mix without
re-encoding video where possible:

```bash
ffmpeg -i clips/raw/shot-02.mp4 -i audio/mixes/shot-02.wav \
  -map 0:v:0 -map 1:a:0 -c:v copy -c:a aac -shortest \
  clips/final/shot-02.mp4
```

If a generated clip contains unwanted native audio, omit that stream explicitly.
Verify the final output has one video stream, one audio stream, and the expected
duration before considering the shot complete.

## Implementation Phases

### Phase 0: Provider and policy decision

- Select the first TTS provider and verify voice-ID, output-format, pricing,
  idempotency, and usage-rights behavior against current provider docs.
- Decide whether voices are stock, custom synthetic, or consented clones.
- Record environment-variable names and retention/privacy requirements.
- Decide the canonical WAV sample rate and channel layout.

Exit criterion: one approved voice can be generated manually with known cost,
rights, and stable settings.

### Phase 1: Schema and validation

- Extend the storyboard template and schema documentation with `project.voices`,
  per-shot `dialogue`, and `audio` mode.
- Add `--validate-dialogue`.
- Migrate one existing project without generating audio.
- Update `--play` and `--create-deck` to read structured dialogue and display
  assigned speakers while checking prompt parity.

Exit criterion: malformed voice/dialogue data fails locally with actionable
errors, and every source line remains covered exactly once.

### Phase 2: Voice generation MVP

- Implement the provider protocol and first adapter.
- Add `--voices-only`, `--force-audio`, cache fingerprints, and sidecars.
- Generate one WAV per dialogue segment.
- Add retry, idempotency, cost reporting, and partial-run behavior consistent
  with the existing video runner.

Exit criterion: rerunning unchanged shots makes no paid TTS calls, while changing
one line regenerates only that line.

### Phase 3: Timing and shot mixes

- Add `ffprobe` duration inspection.
- Validate dialogue timing against clip durations.
- Implement FFmpeg timeline placement, ambience/SFX mixing, and exact-duration
  output.
- Add `--audio-only` and `--mix-audio`.

Exit criterion: every selected shot produces a duration-correct, unclipped WAV
mix with a reproducible sidecar.

### Phase 4: Silent video and final mux

- Route managed-voice shots to `clips/raw/` with `--no-audio`.
- Mux shot mixes into `clips/final/`.
- Ensure retries never discard a valid raw video or cached dialogue.
- Update final concatenation to consume `clips/final/`.

Exit criterion: a multi-shot scene preserves the same audible voice per
character and can be rebuilt without regenerating unchanged paid artifacts.

### Phase 5: Optional lip-sync/provider integrations

- Prototype Wan audio conditioning using its currently documented `audio`
  passthrough schema.
- Add HeyGen `voice_id` support for explicitly marked talking-avatar shots.
- Compare conditioned output against post-production muxing for lip sync,
  character fidelity, cost, and failure rate.
- Keep post-production mode as the fallback when capabilities change.

Exit criterion: optional modes are capability-checked at runtime and never
silently fall back to uncontrolled native voices.

## Testing Strategy

### Unit tests

- Schema validation for missing/unknown voices and malformed dialogue.
- Exact dialogue-to-prompt parity, including quotes and punctuation.
- Stable cache fingerprints and selective invalidation.
- Provider payload construction with mocked HTTP responses.
- Retry behavior and prevention of duplicate billable submissions.
- FFmpeg argv construction without shell interpolation.
- `--shots` filtering across voice, mix, render, and mux stages.

### Integration tests

- Fake TTS server returning fixture WAV files.
- Temporary two-shot storyboard with two recurring characters.
- Duration overflow detected before video submission.
- Audio mix contains expected streams and exact duration.
- Final MP4 contains one video and one audio stream.
- Interrupted run resumes from sidecars without repeated paid calls.

### Manual acceptance test

Produce at least three nonadjacent lines for each of two characters, listen in
random order without visuals, and verify that reviewers can consistently group
lines by character. Then review the final clips for timing, intelligibility,
lip-sync tolerance, and ambience balance.

## Operational and Security Requirements

- Never commit API keys, provider tokens, enrollment recordings, or unrestricted
  voice-cloning source material.
- Store only opaque voice IDs and non-secret settings in version control.
- Add generated `audio/`, `clips/raw/`, and `clips/final/` policy to `.gitignore`
  or document intentionally tracked deliverables.
- Record consent/provenance for custom voices outside public storyboard data.
- Treat dialogue text as provider-visible data and document provider retention.
- Pin the TTS model and settings in sidecars; provider defaults may change.
- Include TTS, mixing, and retake costs in `bom.md`.

## Documentation Updates Required During Implementation

- Update `README.md` with voice setup, environment variables, new switches, and
  FFmpeg prerequisites.
- Update the storyboard-film skill's schema, prompt standards, pipeline, BOM,
  and template storyboard.
- Teach prompt generation not to request an invented character voice when
  `audio.mode` is `postproduction`.
- Add a voice-consistency review gate before paid video rendering.
- Document the selected provider adapter and its exact supported settings.

## Open Decisions

1. Which TTS provider and voice catalog should the MVP support first?
2. Are custom cloned voices required, or are licensed stock voices sufficient?
3. Is precise lip sync required for every speaking shot, only close-ups, or not
   at all?
4. Should ambience/SFX continue to be generated natively and extracted, or be
   sourced entirely in post-production?
5. Should generated audio artifacts be committed, stored externally, or always
   regenerated from sidecars?
6. What loudness target and delivery format should final clips use?

## Recommended MVP Scope

Implement Phases 0 through 4 with one TTS provider and post-production muxing.
Do not make audio-conditioned video or HeyGen a dependency of the core pipeline.
That MVP provides the actual requirement -- stable character voices across
shots -- while keeping model-specific integrations optional and replaceable.
