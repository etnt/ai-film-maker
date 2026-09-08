# Pocket TTS Raven Phase 0

This directory contains the reproducible macOS arm64 proof described in
[`docs/pocket-tts-raven-storyboard-integration-plan.md`](../../docs/pocket-tts-raven-storyboard-integration-plan.md).
It is intentionally separate from `run_storyboard.py`: Phase 0 must prove the
native runtime, voice cloning, cache behavior, and output contract before the
production runner gains a voice-provider abstraction.

No model or voice asset is stored here. Use only a reference recording you own
or have explicit lawful consent to clone. Do not use generated speech for
impersonation, deception, fraud, harassment, or privacy-invasive content.

## What the harness does

`run_smoke_test.py`:

1. Requires macOS arm64, CMake, `uv`, and Apple's `clang++`.
2. Requires the Raven checkout to be at pinned revision
  `abd26158ab50f954616eaf42296b09c4856489d7` and its source to be clean by
  default. Generated files under `models/` are recorded separately.
3. Validates that the reference is a 6-15 second WAV.
4. Builds Raven out of tree unless `--skip-build` is used.
5. Optionally invokes Raven's hash-verified model preparation script.
6. Copies the reference into an isolated writable voice directory.
7. Clears only that staged voice's cache and synthesizes the same line twice.
8. Requires Raven to create non-empty `.emb` and `.kv` caches and reuse them
   unchanged on the warm run.
9. Validates both outputs as mono WAV at 24 kHz. Raven currently writes IEEE
  float32 WAV; PCM16 is also accepted for compatibility with other builds.
10. Writes hashes, model size, timings, peak RSS, real-time factors, cache
    evidence, and raw native logs to `workspace/report.json`.

The pinned Raven CMake file combines `GIT_SHALLOW TRUE` with a raw `dr_libs`
commit, which a normal shallow clone cannot check out. The harness fetches that
exact commit into `workspace/dependencies/` and supplies it through CMake's
`FETCHCONTENT_SOURCE_DIR_DR_LIBS` override. This changes neither upstream source
nor the dependency revision.

The script cannot judge intelligibility or speaker similarity. A successful
automated run therefore has status `awaiting_manual_listening_review` until a
person listens to both generated WAV files.

## Run

From the repository root:

```bash
python3 experiments/pocket-tts-raven-phase0/run_smoke_test.py \
  --raven-dir ../pocket-tts-raven \
  --voice /path/to/owned-reference.wav \
  --voice-id character-v1 \
  --prepare-models
```

Model preparation downloads roughly 165 MB of hash-verified Pocket TTS model
artifacts into the Raven checkout and performs deterministic graph rewrites.
It requires accepting and complying with the current upstream model terms. Do
not publish the resulting weights or transformed artifacts from this proof.

After the first successful run, reuse the build and prepared models with:

```bash
python3 experiments/pocket-tts-raven-phase0/run_smoke_test.py \
  --raven-dir ../pocket-tts-raven \
  --voice /path/to/owned-reference.wav \
  --voice-id character-v1 \
  --skip-build
```

Generated evidence is written under:

```text
workspace/
  bin/
  build/
  generated/
    cold.wav
    warm.wav
  logs/
    cold.log
    warm.log
  voices/
    character-v1.wav
    .cache/
      character-v1.emb
      character-v1.kv
  report.json
```

## Manual acceptance

Listen to `workspace/generated/cold.wav` and `warm.wav`, then assess:

- Both files are intelligible and complete.
- Both resemble the consented reference speaker sufficiently for the intended
  fictional character.
- Cold and warm outputs preserve the same recognizable voice identity.
- Neither output contains runaway noise, leading bursts, truncation, or other
  obvious artifacts.

Record the decision in a separate review note or a copy of `report.json`.
`workspace/` is disposable and ignored by Git.

## Useful options

| Option | Purpose |
|---|---|
| `--models-dir PATH` | Use prepared models outside `<raven-dir>/models` |
| `--workspace PATH` | Put all generated evidence in another disposable directory |
| `--text TEXT` | Override the representative line synthesized twice |
| `--skip-build` | Reuse `workspace/bin/pocket-tts` |
| `--allow-dirty` | Permit an intentional modified Raven checkout and record that fact |

The harness intentionally has no option to bypass the pinned revision check.
Changing Raven revisions is a reviewed update to this experiment and its plan.