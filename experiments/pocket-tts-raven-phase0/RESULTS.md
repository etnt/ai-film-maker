# Phase 0 Results

## Status

Phase 0 completed on 2026-09-08. Automated checks and manual listening review
both passed.

## Test input

- Host: Apple silicon macOS.
- Raven revision: `abd26158ab50f954616eaf42296b09c4856489d7`.
- Raven source state: clean outside generated `models/` artifacts.
- Reference: project-author-owned `reginald-ashworth.wav` from the sibling
  Guten-Speak project, referenced in place and not copied into this repository.
- Reference duration: 11.964 seconds.
- Text: `The road ahead is more dangerous than it looks.`
- Profile: Raven upstream defaults, int8 precision, temperature 0.7, one solver
  step, and automatic thread count.

## Automated results

| Measurement | Cold run | Warm run |
|---|---:|---:|
| Output duration | 2.40 s | 2.39 s |
| Process wall time | 1.057 s | 0.477 s |
| Model load time | 0.29 s | 0.30 s |
| Native generation time | 0.72 s | 0.15 s |
| First audio | 618 ms | 43 ms |
| Process RTF | 0.440 | 0.199 |
| Peak RSS | 1,563,410,432 bytes | 427,720,704 bytes |

Warm wall-clock speedup was 2.217x. Raven's warm profile reported both
`encode_voice.cache_load` and `voice_kv_restore`.

Both generated files passed these checks:

- RIFF/WAVE structure is complete.
- One channel at 24,000 Hz.
- IEEE float32 samples are finite.
- Audio contains a non-empty data chunk.

The cold run created an embedding cache of 618,528 bytes and a KV cache of
7,422,644 bytes. Their hashes and modification times remained unchanged during
the warm run, showing that Raven reused rather than regenerated them.

The prepared model directory contained 11 files totaling 296,495,849 bytes.
The harness recorded a canonical aggregate manifest hash and individual file
hashes in its ignored `workspace/report.json`.

## Build finding

The pinned upstream CMake file sets `GIT_SHALLOW TRUE` while requesting
`dr_libs` by raw commit SHA. A normal CMake shallow clone could not check out
that non-tip revision. The harness now fetches the exact same commit into its
isolated workspace and supplies it with
`FETCHCONTENT_SOURCE_DIR_DR_LIBS`. Raven source remains unchanged.

The macOS build also emits Apple Accelerate deprecation warnings for the legacy
CBLAS interface. They do not prevent compilation or synthesis, but should be
reviewed before treating warnings as errors or moving to a newer SDK.

## Output finding

The Raven CLI writes IEEE float32 WAV (`format 3`), not PCM16 WAV. This matches
the native runtime's documented float32 PCM contract. The Phase 0 validator
accepts and validates this format. A later storyboard provider should convert
atomically to the project's canonical PCM16 dialogue format before mixing.

## Manual listening review

The project owner reviewed these ignored local artifacts on 2026-09-08:

```text
workspace/generated/cold.wav
workspace/generated/warm.wav
```

The review confirmed:

- Both lines are intelligible and complete.
- The generated voice resembles the consented reference sufficiently for the
  intended fictional character.
- Cold and warm runs preserve the same recognizable speaker identity.
- There is no runaway noise, leading burst, truncation, or obvious artifact.

The generated files were judged to sound correct without requiring a profile
comparison. The Phase 0 exit criterion is satisfied and Phase 1 may begin.