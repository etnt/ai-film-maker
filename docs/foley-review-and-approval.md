# Foley Review and Approval

Stable Audio 3 MLX output is a candidate, not a production asset. Promotion
requires a person to select one candidate, choose explicit trim bounds, and
record their identity. The approval command does not rank or select audio.

## Review Gate

Listen to the raw candidate without relying on its prompt, then audition it
against the intended picture and dialogue. Approve only when all checks pass:

- The event is immediately recognizable and matches one concrete action.
- There is no speech, voice-like sound, music, repetition, or dominant
  unrelated event.
- There is no clipping, edge click, codec artifact, or excessive room sound.
- The useful event has trim points that do not cut its attack or decay.
- The event timing supports the visible action.
- Its spectrum and level can sit beneath dialogue without masking words.
- The model license and intended use are acceptable for the project.

Reject ambiguous candidates. Generate a new fixed-seed set instead of repairing
a semantically wrong event with processing.

When the token-protected review server is running, the shot page provides the
same gate directly: listen to each candidate, enter explicit trim bounds and
the reviewer name, then select **Approve**. The server accepts only a candidate
filename listed by the request's report and always publishes to the trusted
storyboard `target_file`.

Select **Generate new candidates** when the set fails review. Regeneration uses
the next seed block recorded after the current report and atomically swaps the
directory only after the replacement report and all candidates are complete.
The current set survives any generation or publication failure.

## Promote A Candidate

Keep the candidate beside its generated `report.json`; approval requires both.
Use seconds from the beginning of the raw candidate:

```bash
python3 approve_foley.py \
  --candidate Project/audio/candidates/shot-10-armchair-creak/candidate-02.wav \
  --trim-start 1.15 \
  --trim-end 3.05 \
  --fade-in 0.01 \
  --fade-out 0.05 \
  --reviewer "Reviewer Name" \
  --output Project/audio/sfx/shot-10-armchair-creak.wav
```

`--trim-start`, `--trim-end`, `--reviewer`, and `--output` are mandatory.
Fades default to zero and must fit inside the trimmed duration. The command
refuses an existing WAV or sidecar unless `--force` is explicit.

The command verifies the raw candidate against its report, trims and fades with
FFmpeg, resamples without peak normalization, and publishes these files as one
approval unit:

- `<name>.wav`: stereo, 48 kHz, PCM16 production audio.
- `<name>.json`: reviewer, date, source/report checksums, prompt, seed, pinned
  model/runtime revisions, trim/fades, normalization policy, output checksum,
  and provenance fingerprint.

Publication uses same-directory staging and restores replaced files if either
final rename fails. A failed FFmpeg command or malformed output publishes
nothing.

## Verify Provenance

Run verification while the raw candidate set is available:

```bash
python3 approve_foley.py \
  --verify Project/audio/sfx/shot-10-armchair-creak.json
```

Verification fails if the candidate, candidate report, editorial values,
normalization policy, output path, or output WAV no longer matches the recorded
approval. Normal storyboard validation and mixing do not require the MLX
runtime or raw candidate tree.

## Storage Policy

Raw `audio/candidates/` trees remain ignored because they are review workspace
and can be regenerated from fixed seeds. An approved WAV is a canonical
production input. Commit the approved WAV and adjacent provenance JSON together
when the model license and repository media policy permit binary assets. Never
commit one without the other.

The machine-readable contracts are:

- `schemas/foley-candidate-report.schema.json`
- `schemas/foley-approved-asset.schema.json`
