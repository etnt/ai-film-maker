# Pocket TTS Raven Storyboard Integration Plan

## Status

Implementation started. The Phase 0 harness and automated results live under
[`experiments/pocket-tts-raven-phase0/`](../experiments/pocket-tts-raven-phase0/README.md).
Phase 0 is complete: automated macOS arm64 checks and manual listening review
both pass. Phase 1 is also complete: the pinned source submodule, installation
manifest contract, offline setup preflight, voice/dialogue validation,
fingerprints, WAV inspection, and stale-sidecar checks are implemented and
covered by local tests. The parent repository tracks no generated Raven
runtime, downloaded ONNX weights, or project voice assets.

This plan specializes the provider-neutral design in
[Character Voice Consistency Implementation Plan](character-voice-consistency-plan.md)
for a local, consent-based voice-cloning provider.

## Executive Conclusion

Reusing Pocket TTS Raven for storyboard character voices is technically
feasible. The reusable boundary is the upstream Raven C++ runtime and C API,
not the Flutter package itself.

The investigated implementation proves that Raven can:

- Clone a voice from 6-15 seconds of clean WAV or MP3 speech.
- Keep the voice local; no reference audio or generated speech is uploaded.
- Cache a voice embedding and conditioned KV state for later lines.
- Stream mono float32 PCM at 24 kHz.
- Run through a native CLI, an OpenAI-compatible local HTTP server, or a shared
  library intended for Python FFI.
- Generate complete IEEE float32 WAV files that can be validated and converted
  to the pipeline's canonical PCM16 dialogue format before mixing.

The recommended integration path is:

1. Prove the unmodified upstream CLI on macOS arm64 with one consented voice.
2. Use Raven's persistent local HTTP server as the first production adapter so
   the model stays loaded across all dialogue lines and native crashes remain
   outside the Python runner.
3. Add direct `ctypes` FFI only if HTTP/process overhead becomes material and a
   distributable shared-library package has been validated.

Do not import Flutter, Dart isolates, or the Android plugin into this project.
Their orchestration contains useful policies to port, but their packaging is
coupled to an Android app and another Flutter plugin's ONNX Runtime library.

## Investigation Scope

The source implementation was inspected under:

```text
/Users/ttornkvi/git/guten-speak/app/packages/pocket_tts_raven/
/Users/ttornkvi/git/guten-speak/app/lib/core/tts/
/Users/ttornkvi/git/pocket-tts-raven/
```

The relevant Raven source revision is pinned as:

```text
abd26158ab50f954616eaf42296b09c4856489d7
```

The local machine already has the main native prerequisites for an initial
macOS arm64 proof: Apple silicon, CMake 4.1.2, FFmpeg, and ffprobe. Raven's
model-preparation script additionally requires `uv`.

## Proven Reusable Capabilities

### Native API

The public `pocket_tts.h` API provides:

- Engine lifecycle: `ptt_create`, `ptt_create_ex`, `ptt_destroy`, and
  `ptt_warmup`.
- Streaming: `ptt_stream_start`, `ptt_stream_read`, `ptt_stream_poll`,
  `ptt_stream_stop`, and `ptt_stream_end`.
- Audio ownership: `ptt_free_audio`.
- Voice preparation: `ptt_encode_voice` and deferred encoder loading.
- Runtime tuning: temperature, comma softening, chunk size, and thread budget.
- Split latent/decoder APIs for advanced pipelines that the MVP does not need.

One engine handle is thread-compatible but not thread-safe. A handle must be
owned by one worker thread or process and reused serially. This matches the
storyboard runner's batch workload.

### Voice cloning and caching

The `voice` argument is a filename inside Raven's writable voices directory.
Passing a reference WAV or MP3 performs cloning implicitly on first use. Raven
creates two cache files under `voices/.cache/`:

```text
<voice-stem>.emb
<voice-stem>.kv
```

The embedding avoids re-encoding the reference audio. The KV snapshot avoids
repeating the expensive voice-conditioning step. The cache is automatically
invalidated when the source voice file changes, but the storyboard integration
must also invalidate it when the model manifest or engine revision changes.

### Output contract

Raven emits mono float32 PCM at 24,000 Hz. The first integration should request
or encode mono 16-bit PCM WAV at 24,000 Hz and treat that format as the
canonical dialogue artifact. FFmpeg can resample later while building a shot
mix if the final delivery format requires 48 kHz.

### Desktop build and serving

Upstream already includes:

- A CMake CLI target named `pocket-tts` for macOS, Linux, and Windows.
- A `BUILD_SHARED_LIB` option for Python and other FFI consumers.
- A macOS universal ONNX Runtime 1.23.2 download with a pinned SHA-256.
- Pinned SentencePiece and `dr_libs` dependencies.
- A local HTTP server with an OpenAI-compatible `POST /v1/audio/speech`
  endpoint and `GET /health`.
- A hash-verified model preparation pipeline.

This removes the need to design a new native wrapper for the first milestone.

## Reusable Code Versus App-Specific Code

### Reuse or vendor after review

- Raven's native source, CMake configuration, public C header, model preparation
  tools, local patches, license, and third-party notices.
- The sibling project's structured failure categories and synthesis-profile
  fields as design references.
- Its text normalization, implausibly long output detection, phrase retry,
  trim/fade, atomic WAV publication, and cache invalidation policies, ported to
  Python tests and helpers rather than copied as Dart.

### Do not extract

- Flutter plugin metadata and generated Dart FFI bindings.
- Dart isolate RPC and Flutter lifecycle code.
- Android Gradle, NDK, and arm64-only packaging.
- The unversioned ONNX Runtime link stub that relies on `sherpa_onnx` to supply
  `libonnxruntime.so` at app runtime.
- Guten-Speak UI, scheduler, playback, database, and app-storage classes.
- Bundled narrator voice samples unless their ownership and intended reuse are
  explicitly approved for this project.

### Reimplement at the storyboard boundary

- Character-to-reference-voice registry.
- Dialogue line requests and deterministic output paths.
- Provider process management and health checks.
- Audio and metadata cache fingerprints.
- Duration validation, shot mixing, and final video muxing.
- Consent/provenance metadata for every cloned voice.

## Extraction Options

| Option | Advantages | Costs and risks | Decision |
|---|---|---|---|
| Invoke the CLI once per line | Smallest proof; no binding code | Reloads roughly 165 MB of models per line; poor batch throughput | Use only for Phase 0 smoke tests |
| Persistent local HTTP server | Keeps models warm; standard-library HTTP client; process isolation; OpenAI-compatible endpoint | Requires server lifecycle, port selection, health checks, and stderr capture | Recommended MVP |
| Python `ctypes` shared library | No local port; direct streaming and cancellation; standard-library Python | Native crash takes down runner; ABI and dynamic-library packaging are harder; memory ownership must be exact | Later optimization |
| Dart CLI or Flutter service | Reuses existing Dart orchestration | Pulls an unrelated runtime and Android-oriented package into a Python CLI | Reject |

The HTTP adapter should bind only to `127.0.0.1`, select an unused local port,
and be launched as a child process. It is an implementation detail of the
local provider, not a network service exposed to the LAN.

## Target Architecture

```mermaid
graph LR
    A[storyboard.json] --> B[Dialogue validator]
    B --> C[Raven provider adapter]
    C --> D[Managed Raven server process]
    D --> E[Pocket TTS models]
    D --> F[Character reference WAV]
    D --> G[audio/dialogue/*.wav.part]
    G --> H[WAV validator and atomic publish]
    H --> I[audio/dialogue/*.wav]
    I --> J[FFmpeg shot mix]
    K[Silent raw video] --> L[FFmpeg mux]
    J --> L
    L --> M[Final shot clip]
```

Add a provider adapter behind the `VoiceProvider` boundary proposed in the
general voice plan:

```text
run_storyboard.py
generate_voice.py
storyboard_audio.py
voice_providers/
  __init__.py
  pocket_tts_raven.py
```

`generate_voice.py` and `run_storyboard.py` must use the same provider,
validation, fingerprint, and atomic-output code. The standalone command is a
manual and diagnostic entry point, not a separate implementation.

## Final Deliverable and Ownership Boundary

The completed feature consists of four layers with explicit ownership:

1. **This repository** owns the Python workflow, Raven adapter, setup command,
   validation and safety policies, tests, version manifests, and notices.
2. **A pinned Raven Git submodule** owns the native source, CLI/server, C API,
   CMake build, model-preparation tools, and upstream notices.
3. **The local installation cache** owns compiled binaries, native libraries,
   downloaded and transformed models, and an installation manifest.
4. **Each storyboard project** owns consented reference recordings, voice
   provenance, dialogue definitions, generated dialogue WAVs, mixes, and final
   clips. Derived Raven `.emb` and `.kv` files remain ignored caches.

### Tracked repository contents

The target tracked layout is:

```text
generate_voice.py
run_storyboard.py
storyboard_audio.py
voice_providers/
  __init__.py
  pocket_tts_raven.py
tools/
  setup_raven.py
vendor/
  pocket-tts-raven/          # pinned Git submodule, source only
tests/
  test_storyboard_audio.py
  test_pocket_tts_raven.py
THIRD_PARTY_NOTICES.md
```

The submodule approach is the selected source strategy because this repository
already uses a pinned submodule for `vendor/visual-skills`. It preserves Raven's
source history and notices without copying a partial C++ snapshot or depending
on an undeclared sibling checkout. The submodule must point to reviewed revision
`abd26158ab50f954616eaf42296b09c4856489d7` for the initial implementation.

### Setup-time and generated contents

The following must not be committed:

- Pocket TTS ONNX weights and transformed model graphs.
- ONNX Runtime binaries and other compiled native dependencies.
- The `pocket-tts` executable, dynamic libraries, and CMake build tree.
- Raven `.emb` and `.kv` voice caches.
- Temporary WAVs, setup logs, and native process logs.
- Personal voice recordings unless deliberately managed as private project
  assets with documented consent and repository-access controls.

Generated dialogue and final mixes are project artifacts. A project may choose
to version approved production audio, but intermediate files and Raven caches
remain ignored by default.

### Local installation layout

On macOS, setup should install into the user cache rather than the repository:

```text
~/Library/Caches/ai-video-generator/pocket-tts-raven/
  abd26158/
    bin/
      pocket-tts
      libonnxruntime.dylib
    models/
    manifest.json
```

The manifest records the full Raven revision, executable and model hashes,
ONNX Runtime version, dependency pins, platform, architecture, build options,
and model-terms acceptance timestamp. Later platforms should use their normal
per-user cache location while preserving the same logical layout.

### Final user workflow

Setup is explicit and separate from normal storyboard execution:

```bash
git submodule update --init --recursive
python3 tools/setup_raven.py --accept-model-terms
python3 generate_voice.py --voice voices/character.wav \
  --text "A short test line." --output dialogue.wav
python3 run_storyboard.py --validate-dialogue
python3 run_storyboard.py --voices-only
python3 run_storyboard.py --audio-only
```

`tools/setup_raven.py` must not interpret a normal run as acceptance of model
terms. It displays the model source, applicable license/prohibited-use notice,
download and installed sizes, and requires `--accept-model-terms` before model
download or transformation.

The setup command then:

1. Verifies the supported platform and native prerequisites.
2. Verifies the Raven submodule revision and source cleanliness.
3. Builds Raven and its pinned dependencies in a temporary build directory.
4. Runs Raven's hash-verified model preparation only after explicit acceptance.
5. Installs binaries and models atomically into the versioned user cache.
6. Writes the installation manifest and runs a non-cloning health check.

Normal synthesis never invokes CMake, downloads models, or accepts licenses
implicitly. If installation is absent or incompatible, it fails with the exact
setup command needed. `POCKET_TTS_RAVEN_BIN`, `POCKET_TTS_RAVEN_MODELS`, and
`POCKET_TTS_RAVEN_BASE_URL` remain supported development overrides.

## Proposed Storyboard Configuration

Use a stable character key and an explicit local reference file. Do not use a
person's display name as the native cache key.

```json
{
  "project": {
    "voices": {
      "the_repairman": {
        "provider": "pocket_tts_raven",
        "voice_id": "the-repairman-v1",
        "reference_audio": "The-Repairman/voices/the-repairman-v1.wav",
        "consent": {
          "basis": "owner",
          "recorded_at": "<ISO-8601 date>",
          "notes": "Original fictional-character voice recorded for this project."
        },
        "settings": {
          "precision": "int8",
          "temperature": 0.2,
          "lsd_steps": 4,
          "threads": 0,
          "soften_commas": true
        }
      }
    }
  }
}
```

The investigated app selected int8, temperature 0.20, and four solver steps
after listening tests. Upstream currently defaults to int8, temperature 0.7,
and one solver step. Treat the app profile as a starting candidate, not a
universal truth: compare both profiles using the actual character voices before
freezing project defaults.

Validation rules:

- `reference_audio` must resolve inside the storyboard project by default.
- The source must be a readable WAV or MP3 containing one consented speaker.
- Recommended speech duration is 6-15 seconds with little noise or dead air.
- `voice_id` must contain only a conservative filename-safe character set.
- Two registry entries may share a reference only when explicitly intended.
- Unknown Raven settings must fail validation instead of being ignored.
- Consent basis must be present before cloning; acceptable values and required
  evidence should be documented as project policy.

## Artifact Layout

```text
<Project>/
  voices/
    the-repairman-v1.wav
    the-repairman-v1.json
    .raven-cache/
      <engine-and-model-profile>/
        the-repairman-v1.emb
        the-repairman-v1.kv
  audio/
    dialogue/
      shot-02-line-01.wav
      shot-02-line-01.json
    mixes/
      shot-02.wav
      shot-02.json
```

Keep Raven's cache directory out of the checked-in creative assets unless the
team intentionally chooses to version binary caches. The default should be to
ignore and regenerate `.emb` and `.kv` files.

The dialogue sidecar must contain:

- Sidecar schema version.
- Dialogue ID, character key, and exact text hash.
- Provider and voice ID.
- Reference-audio SHA-256.
- Engine revision, ONNX Runtime version, and model-manifest SHA-256.
- Precision, temperature, solver steps, threads, and comma policy.
- Text and audio policy versions.
- Output sample rate, channels, sample format, sample count, and duration.
- Generation timings and retry count.
- Final synthesis fingerprint.

Do not store the consent record itself only in a generated sidecar; the voice
registry or its referenced provenance file remains the source of truth.

## Model and Runtime Lifecycle

### Source and build

Phase 0 built from the pinned sibling Raven checkout. Production setup will use
the pinned `vendor/pocket-tts-raven` Git submodule and install compiled outputs
into the versioned per-user cache described above. It must never depend on an
arbitrary sibling checkout or Raven's moving main branch.

Build example for the smoke test:

```bash
cmake -B .build -DCMAKE_BUILD_TYPE=Release
cmake --build .build -j
./tools/prepare_models.sh
./pocket-tts "A short test line." voices/character.wav output.wav
```

The implementation must record exact source and model revisions. CMake network
fetches must remain hash-pinned, and a release package must include all required
third-party notices. The setup tool must preserve Phase 0's workaround for the
upstream CMake combination of a raw `dr_libs` commit and `GIT_SHALLOW TRUE` by
fetching that exact commit and passing it through CMake's
`FETCHCONTENT_SOURCE_DIR_DR_LIBS` override.

### Server management

For `--voices-only` and `--audio-only`:

1. Resolve the configured Raven executable and model directory.
2. Start one child server on loopback with a selected unused port.
3. Capture stdout/stderr to a run log without suppressing native errors.
4. Poll `/health` with a bounded startup timeout.
5. Generate selected lines serially through `/v1/audio/speech`.
6. Validate and atomically publish each line independently.
7. Terminate the child gracefully; force-kill only after a bounded timeout.

Support an explicit external base URL for development, but reject non-loopback
URLs unless a separate opt-in flag is supplied. Reference voice paths and audio
must not be sent to an accidental remote service.

### Voice enrollment

Copy or normalize each reference into a private runtime voices directory using
the stable `voice_id` filename. Pre-encode selected voices with
`ptt_encode_voice` or a one-line warmup before paid video work begins. A failed
voice enrollment must stop before any OpenRouter request.

When the reference-audio hash, model manifest, or engine revision changes,
remove that voice's `.emb` and `.kv` cache before regeneration.

## Audio Safety and Quality Policies

Port the following proven safeguards before generating a full storyboard:

- Normalize text consistently and version that policy.
- Reject NaN, infinite, empty, or out-of-range PCM samples.
- Bound plausible output duration from input text.
- If output runs implausibly long, split at phrase boundaries and retry each
  phrase a bounded number of times.
- Trim leading/trailing near-silence while retaining a short speech pad.
- Apply short raised-cosine fades to avoid clicks between dialogue segments.
- Write to a sibling `.part` file, validate it, flush it, and rename atomically.
- Never leave a final cacheable WAV after cancellation or failure.

Reference recordings should be conditioned before enrollment: downmix to mono,
trim dead air, detect near-silence, normalize conservatively, and reject severe
clipping or obviously poor signal-to-noise ratio. Keep the original reference
unchanged and write a normalized derivative with its own hash when needed.

## Cache Fingerprint

Hash a canonical JSON object containing every input that can alter generated
audio:

```text
sidecar schema
dialogue text
voice ID
reference-audio SHA-256
engine revision
ONNX Runtime version
model-manifest SHA-256
precision
temperature as scaled integer
solver steps
thread policy
comma-softening policy
sample rate and output format
text-policy version
audio-policy version
```

Raven currently seeds generation from wall-clock time, so output bytes are not
fully reproducible. The fingerprint guarantees correct cache invalidation, not
bit-identical regeneration. The sidecar should say this explicitly.

## CLI Contract

Retain the switches proposed by the general voice plan and add local runtime
configuration:

```bash
python3 run_storyboard.py --validate-dialogue
python3 run_storyboard.py --voices-only
python3 run_storyboard.py --audio-only
python3 run_storyboard.py --voices-only --shots shot-02,shot-03
python3 run_storyboard.py --voices-only --force-audio
```

Suggested environment/configuration surface:

| Setting | Purpose |
|---|---|
| `POCKET_TTS_RAVEN_BIN` | Path to the pinned `pocket-tts` executable |
| `POCKET_TTS_RAVEN_MODELS` | Path to the prepared model directory |
| `POCKET_TTS_RAVEN_BASE_URL` | Optional externally managed local server for development |

No API key is required. Raven synthesis must work without `OPENROUTER_API_KEY`.
Dry-run and dialogue validation must not start the native process.

## Licensing, Consent, and Distribution Gate

The investigated components have different obligations:

| Component | Observed terms |
|---|---|
| Raven C++ runtime | MIT; preserve license and copyright notice |
| ONNX Runtime | MIT |
| SentencePiece | Apache-2.0; preserve license and NOTICE obligations |
| `dr_libs` | Public domain or MIT-0 choice |
| Pocket TTS model weights | CC-BY-4.0 plus upstream gated prohibited-use terms |

The full model weights were intentionally not distributed in the investigated
Raven source repository. Its preparation script downloads hash-pinned upstream
artifacts and transforms them locally. Follow the same rule for the proof.

Public model redistribution, downloadable binary bundles, and model-derived
artifacts are blocked until the current upstream model card and prohibited-use
terms have been reviewed for this project's distribution route. Local technical
feasibility does not imply redistribution permission.

Every cloned voice must be owned by the producer or backed by explicit lawful
consent. The project must prohibit non-consensual cloning, impersonation,
deception, fraud, harassment, and privacy-invasive use. A production workflow
should also make synthetic voice use clear wherever audiences could reasonably
mistake it for a genuine recording.

## Implementation Phases

### Phase 0: Reproducible macOS smoke test

Implementation: [harness](../experiments/pocket-tts-raven-phase0/README.md) and
[results](../experiments/pocket-tts-raven-phase0/RESULTS.md). Completed on
2026-09-08; automated checks and manual listening review both pass.

- Confirm `uv` and the Apple C++ toolchain are available.
- Check out the pinned Raven revision and verify a clean source tree.
- Build the unmodified CLI and prepare the hash-verified int8 models.
- Use a project-owned 6-15 second voice sample.
- Render one short line to WAV and validate format, duration, and intelligibility.
- Repeat the line to verify `.emb` and `.kv` cache creation and warm-start gain.
- Record build commands, artifact hashes, model size, peak memory, startup time,
  first-audio latency, generation time, and real-time factor.

Exit criterion: one consented voice produces an intelligible 24 kHz mono WAV on
macOS arm64 twice, with the second run using valid voice caches.

### Phase 1: Provider contract and offline tests (complete)

Implemented on 2026-09-08 in `storyboard_audio.py`, `voice_providers/`,
`tools/setup_raven.py`, and `tests/`. The offline test suite and both existing
storyboards pass without a Raven installation or OpenRouter key.

- Add the pinned Raven source submodule and required third-party notices.
- Define the local installation manifest and cache-location contract.
- Add the offline validation mode for `tools/setup_raven.py`; model download and
  native compilation remain a later executable step.
- Add the structured voice/dialogue schema from the general voice plan.
- Implement pure validation and canonical synthesis fingerprints.
- Define structured local-provider failures such as runtime missing, model
  invalid, voice invalid, startup timeout, synthesis failure, output too long,
  invalid WAV, and shutdown timeout.
- Add test fixtures for schema validation, fingerprints, WAV inspection, and
  stale sidecar rejection without running Raven.

Exit criterion: all invalid configurations fail locally and no test needs a
model download or OpenRouter key.

### Phase 2: Managed Raven provider MVP

Completed on 2026-09-08. The pinned runtime now installs into the versioned user
cache after an isolated build, hash-verified model preparation, relocatability
fixup, staged health check, and atomic publication. A real macOS arm64 Raven
integration test synthesized a consented project-owned reference through one
managed server; the second batch reused the canonical PCM16 WAV and sidecar.

- Complete `tools/setup_raven.py` for explicit model-terms acceptance, pinned
  build/model preparation, atomic installation, and health verification.
- Implement child-process startup, loopback port selection, `/health` polling,
  bounded shutdown, and log capture.
- Implement the OpenAI-compatible speech request with standard-library HTTP.
- Stage references into Raven's writable voice directory by stable voice ID.
- Generate `.part` WAV files, validate them, and atomically publish them with
  complete JSON sidecars.
- Add `generate_voice.py` as a standalone entry point over the same provider.
- Add `--voices-only`, `--force-audio`, and `--shots` behavior.
- Reuse one server across the selected batch.

Exit criterion: changing one line regenerates only that line; changing a voice
or synthesis setting invalidates all and only its dependent lines.

Implemented coverage includes provider lifecycle and loopback enforcement,
reference staging with native-cache invalidation, process-profile compatibility,
float32-to-PCM16 normalization, atomic WAV/sidecar publication, selective cache
reuse, `generate_voice.py`, and runner `--voices-only`/`--force-audio` support.

### Phase 3: Quality hardening (complete)

Completed on 2026-09-08. The implementation normalizes quote glyphs,
rejects output longer than `text.length / 10 + 4` seconds, retries rejected
utterances as at most 80-character phrases (two attempts each), inserts 80 ms
between retry phrases, trims at 2% of peak with 5 ms speech padding, and applies
8 ms raised-cosine fades. Text and audio policy versions are both `2`, so no
Phase 2 sidecar is reused under these rules.

WAV references are staged as generated 24 kHz mono PCM16 derivatives. Staging
downmixes channels, trims at 2% of peak, normalizes the 99th-percentile
magnitude toward 0.9 with gain clamped to 1-12x, and rejects effective silence
or more than 1% near-full-scale samples. The source remains unchanged, and the
marker records source hash, staged hash, and policy version. MP3 references
remain pass-through until an explicit decoder dependency is selected.

HTTP errors now classify missing references as `voice_invalid`, model/runtime
messages as `model_invalid`, and request expiration as `request_timeout`.
Timeouts stop a managed child, while all failure and interruption paths remove
attempt and `.part` files before a sidecar can be published.

The repeatable blinded harness at `tools/compare_raven_profiles.py` generated a
five-line Reginald Ashworth set under `experiments/raven-profile-comparison/`.
For this run, profile A averaged 0.258 seconds/request and RTF 0.077; profile B
averaged 0.609 seconds/request and RTF 0.171. The blinded listening review
selected profile B for its better sound despite its 2.36x generation time.
Production defaults are therefore frozen at int8, temperature 0.20, four solver
steps, automatic threads, and comma softening. The verdict is recorded beside
the corpus in `listening-review.json`. A second consented character remains
recommended cross-voice coverage rather than a blocker for this profile.

- Port text normalization, output-duration bounds, phrase retries, trim/fade,
  reference conditioning, and native failure classification.
- Add cancellation and interrupted-run tests.
- Compare upstream's default 0.7/one-step profile with the investigated app's
  0.20/four-step profile using a blinded listening set for each character.
- Freeze one profile and policy version only after quality and performance pass.

Exit criterion: the selected profile is intelligible and recognizably stable
across short, long, punctuated, and emotionally varied lines without runaway
outputs or truncated cache artifacts.

### Phase 4: Storyboard audio and video integration (complete)

Implemented in `storyboard_media.py`, `run_storyboard.py`, and the matching
storyboard-film templates. The media layer now validates non-overlapping line
placement and a 0.25-second tail margin, produces exact-duration 48 kHz stereo
PCM16 mixes, fingerprints every input in atomic sidecars, and reuses unchanged
outputs. Final muxing maps exactly one raw video stream and one mix stream,
copies video when possible, encodes AAC audio, and validates stream counts and
duration with ffprobe.

The runner exposes `--audio-only`, `--clips-only`, and `--mix-audio`; normal
managed-voice runs synthesize dialogue before paid visual generation and mux
only after the raw clip succeeds. Review-deck pages show each line's character,
voice ID, start time, dialogue cache state, playable audio, mix state, and final
clip state. Offline tests cover overlap/tail failures, exact duration, sidecar
reuse, and a two-shot sequence. The opt-in native integration test also passed
with one accepted Raven voice synthesized across two shots, followed by real
FFmpeg mix and mux validation.

- Build duration-correct shot mixes with FFmpeg.
- Render managed-voice shots with video-native dialogue disabled.
- Mux shot audio into raw clips and validate final streams and duration.
- Add voice, timing, and cache status to `--create-deck` output.
- Exercise one complete multi-shot dialogue sequence in an existing project.

Exit criterion: the same character remains audibly consistent across separate
shots, and rerolling visuals does not regenerate unchanged speech.

### Phase 5: Packaging and optional FFI

- [x] Complete the model-license and distribution review before publishing
  assets.
- [x] Publish a schema-v2 local installation manifest with a closed SHA-256
  inventory of executables, runtime libraries, model files, and notices.
- [x] Record that checksums are not publisher signatures and keep binary/model
  distribution blocked until a signing and release review is complete.
- [x] Benchmark direct `ctypes` against the server adapter.
- [x] Retain the server adapter: FFI was about 3.8% slower for median warm
  wall-clock synthesis and its small startup gain does not justify reduced
  crash isolation or additional packaging.
- [x] Declare macOS arm64 as the only currently supported platform; Linux and
  Windows remain future validation targets.

The engineering compliance decision is recorded in
`docs/pocket-tts-raven-distribution-review.md`. The benchmark method and results
are recorded in `docs/pocket-tts-raven-adapter-benchmark.md`.

Exit criterion: installation is documented and reproducible on every supported
platform, with no undeclared sibling-repository or dynamic-library dependency.

## Testing Strategy

### Unit tests without Raven

- Voice registry and dialogue validation.
- Filename/path containment and voice-ID sanitization.
- Canonical profile/fingerprint stability.
- Reference-audio and sidecar hash invalidation.
- WAV header/sample/duration validation.
- Atomic output behavior on simulated failures.
- Provider error mapping and retry limits.

### Native integration tests

- Missing executable, model, tokenizer, and voice.
- Valid cold and warm voice synthesis.
- Cache invalidation after reference or model change.
- Empty, very short, long, quoted, and punctuation-heavy text.
- Cancellation and forced server termination.
- Invalid/native-error response without a final WAV.
- Repeated requests through one persistent server.

### Acceptance corpus

Use at least two consented voices and a fixed set of lines covering:

- Character names and story-specific vocabulary.
- Questions, exclamations, commas, and quotation marks.
- Whispered or urgent direction, while recognizing that Raven may not reliably
  obey arbitrary performance instructions from text alone.
- Short interjections and lines near the maximum shot duration.
- Multiple lines by the same character across non-adjacent shots.

Record intelligibility, speaker similarity, unwanted artifacts, duration,
first-audio latency, total generation time, real-time factor, and peak memory.

## Risks and Mitigations

| Risk | Mitigation |
|---|---|
| Model or transformed-weight redistribution is not approved | Keep Phase 0 local and block packaging on legal review |
| Native process crashes or hangs | Use a child server, startup/request/shutdown timeouts, logs, and atomic outputs |
| Reference audio is noisy or non-consensual | Validate signal quality and require recorded provenance before enrollment |
| Voice identity varies across stochastic generations | Cache accepted renders, compare profiles, and support per-line review/regeneration |
| Long text runs away or truncates | Bound duration, split phrases, retry narrowly, and fail rather than publish implausible output |
| Model startup makes one-process-per-line too slow | Keep one server warm for the selected batch |
| Raven cache is stale after model changes | Scope cache by engine/model/reference hashes and purge on mismatch |
| HTTP server exposes voice synthesis unintentionally | Bind to loopback, choose an ephemeral port, and reject remote URLs by default |
| Upstream API or model pipeline changes | Pin source, dependencies, model hashes, and sidecar schema versions |
| Lip synchronization is imperfect | Use managed audio as source of truth; evaluate audio-conditioned video only as an optional provider path |

## Open Decisions

1. Which consented reference voices will be used for the first acceptance set?
2. Should normalized reference derivatives be project assets or generated
   cache entries?
3. Is server mode's WAV response sufficient for all required error details, or
   should a small upstream endpoint extension expose the synthesis profile and
   timings?
4. Which synthesis profile wins per character: upstream defaults, the
   Guten-Speak profile, or a new fixed compromise?
5. What disclosure text and consent evidence are required for released films?

## Recommended Next Deliverable

Phases 0 through 4 are complete. Profile B is the frozen production default
after blinded listening acceptance, and the managed-voice pipeline now carries
that identity through deterministic per-shot mixes and final clips. The next
deliverable is Phase 5 packaging and optional FFI evaluation, beginning with
the model-license and distribution review.