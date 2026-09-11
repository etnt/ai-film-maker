# Creating Reusable Voices and Integrating Voice-Over

## Status

Partially implemented. Provider-neutral speech delivery is implemented for the
existing managed voice path: storyboard lines accept `on_screen`, `off_screen`,
and `voice_over`; new lines may use `speaker`; legacy `character` lines remain
compatible; non-on-screen speech receives deterministic no-lip-sync prompt
instructions; and speaker/delivery metadata flows through synthesis sidecars,
mix fingerprints, and review labels.

Production-source selection, supplied recordings, formal audition and approval
records, and Kokoro preset selection and blending remain proposed. Kokoro is not
currently accepted by the storyboard validator or voice-provider registry.
Voice-over remains independent of local versus remote voice production.

This plan complements
[Character Voice Consistency Implementation Plan](character-voice-consistency-plan.md)
and
[Pocket TTS Raven Storyboard Integration Plan](pocket-tts-raven-storyboard-integration-plan.md).
Those documents own dialogue rendering and Raven runtime details. This document
owns how a producer creates, evaluates, approves, and registers a reusable voice
and how that voice is applied to on-screen, off-screen, and voice-over speech.

## Decision Summary

Support two distinct voice-creation paths behind the existing provider
boundary:

1. **Original recorded voice with Raven:** record an owned or explicitly
     consented performance, condition it, and use it as the character's reusable
     `reference_audio`. This path is implemented today and offers the strongest
     control over a genuinely original voice.
2. **Designed voice with Kokoro:** audition licensed presets, optionally define
     a deterministic weighted blend, and store the preset or blend recipe as the
     voice asset. This path avoids cloning a person but requires a new provider
     adapter and validator support.

Do not describe preset selection or vector blending as training. A blend is a
reproducible combination of existing model voice vectors, not a newly trained
speaker model and not proof of uniqueness.

Voice creation is independent of voice-over integration. A production may use
Raven, Kokoro, a future cloud TTS adapter, or approved recorded performances.
Whichever source is used, the same stable voice identity can serve a character's
visible dialogue and internal monologue.

## Voice-Over Integration Summary

The current pipeline already has most of the mechanics needed for voice-over:

- `project.voices` is a voice registry, despite often using character keys;
- `dialogue[]` selects a registry entry and supplies timed text and output paths;
- generated speech is mixed independently of the visual clip;
- `audio.mode: postproduction` disables native video audio and makes the local
    mix authoritative.

Delivery semantics are now implemented. Previously every line used a
`character` field and its text had to appear verbatim in the video prompt. That
remains the compatibility behavior for visible dialogue that needs lip movement,
while narration and internal monologue can use `speaker` plus a non-on-screen
delivery without placing their spoken text in the visual-model prompt.

Keep the existing storage and mixing path, but generalize a dialogue line into a
timed **speech segment**. Add `speaker`, `delivery`, and production-source
semantics while retaining legacy `character` entries.

Treat these as three independent axes:

| Axis | Question | Examples |
|---|---|---|
| Speaker identity | Who is speaking? | `mara`, `narrator`, `control_operator` |
| Delivery | How does speech relate to the picture? | `on_screen`, `off_screen`, `voice_over` |
| Production | Where does the audio come from? | managed local/cloud TTS, supplied recording |

Changing delivery does not create a new speaker or voice. Changing production
does not imply a different delivery.

## Voice Identity Registry

`project.voices` remains the shared identity registry for characters, narrators,
announcers, translators, radio operators, and other recurring voices. A speaker
does not need a corresponding `project.characters` entry, but a character may
use the same registry key for every form of speech.

Use role-oriented keys rather than shot-oriented keys:

```json
{
    "project": {
        "voices": {
            "narrator": {
                "provider": "pocket_tts_raven",
                "voice_id": "narrator-v1",
                "reference_audio": "Project/voices/narrator-v1.wav",
                "consent": {
                    "basis": "owner",
                    "recorded_at": "2026-09-11T12:00:00Z",
                    "notes": "Original narrator performance recorded for this project."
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

The same Raven and proposed Kokoro creation paths can produce voice-over, but
voice-over is not limited to either provider. A future cloud adapter or approved
supplied recording uses the same identity and delivery contract. The audition
corpus should add long-form narration lines, transitions across sentence
boundaries, proper nouns, and passages with sustained neutral delivery.

## Timed Speech Contract

Retain the `dialogue` array in the first release to avoid breaking existing
storyboards, mixers, sidecars, and review pages. New entries prefer `speaker`;
legacy entries may continue using `character`.

```json
{
    "id": "shot-01",
    "dialogue": [
        {
            "id": "shot-01-narration-01",
            "speaker": "narrator",
            "delivery": "voice_over",
            "text": "By dawn, the last transport had already gone.",
            "start_seconds": 0.35,
            "gain_db": -3.0,
            "output_file": "Project/audio/dialogue/shot-01-narration-01.wav"
        }
    ],
    "audio": {
        "mode": "postproduction",
        "mix_file": "Project/audio/mixes/shot-01.wav",
        "output_file": "Project/clips/final/shot-01.mp4"
    },
    "video": {
        "audio": false,
        "duration": 8,
        "output_file": "Project/clips/raw/shot-01.mp4"
    }
}
```

Each speech segment has exactly one of:

- `speaker`: preferred key into `project.voices` for all new content.
- `character`: compatibility alias for existing storyboards.

`delivery` is one of:

- `on_screen`: the speaker is visible and expected to perform the line. This is
    the default for legacy entries using `character`.
- `off_screen`: the speaker exists in the scene but is outside the frame, behind
    a door, or otherwise not visibly speaking.
- `voice_over`: non-diegetic narration or commentary added in postproduction.

The same character can switch delivery without switching voice identity:

```json
"dialogue": [
    {
        "id": "shot-07-mara-line-01",
        "speaker": "mara",
        "delivery": "on_screen",
        "text": "I know the way out.",
        "start_seconds": 0.6,
        "output_file": "Project/audio/dialogue/shot-07-mara-line-01.wav"
    },
    {
        "id": "shot-07-mara-thought-01",
        "speaker": "mara",
        "delivery": "voice_over",
        "text": "That was the first lie I told him.",
        "start_seconds": 3.2,
        "output_file": "Project/audio/dialogue/shot-07-mara-thought-01.wav"
    }
]
```

Both segments resolve `project.voices.mara`, so they use the same approved voice
configuration and preserve identity. Only the visual prompt and mix context
differ.

Do not infer delivery from whether a speaker key also exists in
`project.characters`; narrators can appear on screen in one shot and narrate
another. Delivery belongs to each speech segment.

An eventual schema revision may rename `dialogue` to `speech`, but that rename
provides no production value for the first release. The implementation
normalizes `speaker` and `character` through shared helpers so compatibility
branches do not spread through the pipeline.

## Production Source Contract

Delivery does not determine how speech is produced. Add an optional
`production.mode` to each speech segment:

- `managed`: synthesize through the provider configured in `project.voices`.
    This is the default and may be local or remote.
- `supplied`: use an existing approved WAV at `output_file`; do not invoke TTS.

```json
{
    "id": "shot-08-mara-thought-01",
    "speaker": "mara",
    "delivery": "voice_over",
    "production": {
        "mode": "supplied",
        "provenance_file": "Project/voices/approvals/mara-actor-session.json"
    },
    "text": "I should never have opened the door.",
    "start_seconds": 1.1,
    "output_file": "Project/audio/dialogue/shot-08-mara-thought-01.wav"
}
```

Supplied audio may be an actor recording, an externally generated render, or an
approved editorial asset. It must have documented rights and provenance, match
the declared text, pass the same WAV and duration checks, and remain immutable
for sidecar reuse. The pipeline records its file hash but does not regenerate it.

Provider location is a property of the registered voice adapter, not delivery.
For example, `pocket_tts_raven` and the proposed `kokoro` adapter are local;
future `elevenlabs` or other adapters may be remote. Secrets remain outside the
storyboard, and billable remote synthesis follows the same explicit dry-run and
idempotency policies as other paid generation.

A speaker that uses only supplied recordings may use a future `supplied` voice
registry provider containing a stable `voice_id` and provenance policy but no
synthesis settings. A character mixing managed and supplied segments retains one
speaker key; review must confirm that the supplied performance matches the
registered voice identity.

## Prompt Contract

Prompt validation and composition depend on `delivery`:

| Delivery | Text in video prompt | Visual instruction |
|---|---|---|
| `on_screen` | Required verbatim | Identify the visible speaker and preserve the existing lip-performance behavior. |
| `off_screen` | Not required | State that the voice source is outside the frame and visible characters must not lip-sync to it. |
| `voice_over` | Not required | State that narration is added in postproduction and no visible character speaks it. |

For non-on-screen delivery, the runner appends a deterministic block to the
video prompt rather than copying the narration text:

```text
Post-production speech constraints:
- narrator: voice-over narration. Do not depict the speaker talking; no visible
    character mouths or lip-syncs these words.
```

For an off-screen speaker, use:

```text
- control_room_operator: off-screen dialogue. Keep the speaker outside the
    frame; no visible character mouths or lip-syncs these words.
```

The actual spoken text remains authoritative in `storyboard.json` and the
generated WAV. Omitting it from the visual prompt does not weaken source-dialogue
coverage because audio validation checks the structured segment directly.

If a video provider accepts dialogue audio for performance conditioning, only
`on_screen` segments are eligible by default. `voice_over` remains in the final
postproduction mix and must not be sent as a lip-sync source. This rule applies
equally to synthesized and supplied audio.

## Timeline and Mixing Contract

All delivery and production types reuse the existing exact shot timeline:

1. Generate or resolve one canonical PCM16 WAV and sidecar per speech segment.
2. Place it at `start_seconds`, with optional `end_seconds` and `gain_db`.
3. Apply explicit fades and acoustic controls.
4. Mix it with other speech, ambience, and SFX.
5. Mux the exact-duration mix into the silent raw clip.

Default mix treatment differs by meaning, not by a hidden effect preset:

- `voice_over` defaults to dry, centered audio because it is outside the scene.
- `on_screen` and `off_screen` also retain neutral defaults, but authors may use
    room, distance, position, and wall controls to place them diegetically.
- no delivery type receives automatic compression, ducking, EQ, or reverb in the
    first release; reviewed values remain explicit and fingerprinted.

Narration may overlap ambience and SFX. Overlap between speech segments remains
forbidden unless the shot explicitly enables `audio.allow_overlap`. Automatic
music or ambience ducking is deferred until it can be represented as reviewed,
deterministic mix automation.

Long narration must be segmented at editorial boundaries. Each segment belongs
to one shot and must fit its duration with the existing tail margin. To carry one
sentence across a cut, use two shot-local segments with a shared optional
`continuity_group` and explicit text split; do not duplicate one WAV across shot
timelines or truncate it during muxing.

`delivery` does not change the synthesized waveform by itself. It is included in
the synthesis fingerprint so regenerated sidecars cannot retain stale delivery
metadata, and it is included in mix fingerprints because it affects review and
downstream prompt behavior. A future provider that uses delivery or performance
direction during synthesis can extend those effective fingerprint inputs.

`production.mode` does affect artifact resolution. Managed fingerprints include
the provider, model, voice, settings, and text as they do today. Supplied
fingerprints include the approved file hash, provenance-record hash, declared
speaker, and text hash. Replacing supplied audio invalidates the shot mix without
triggering synthesis.

## Voice-Over Review Experience

The Studio and shot pages should label each segment by speaker and delivery,
using **Voice-over**, **Off-screen**, or **On-screen** rather than presenting all
speech as character dialogue.

The shot page should provide:

- isolated playback of each voice-over segment;
- timing, trim, gain, and fade controls already used for dialogue;
- a visible warning if voice-over text has been inserted into a visual prompt as
    a `Says:` instruction;
- final-mix playback to judge narration against ambience and SFX;
- continuity links for adjacent segments with the same `continuity_group`.

The project voice inventory should include voice-over-only speakers and show
provider, stable voice ID, provenance basis, approval status, and reference
readiness exactly as it does for character voices.

## Voice-Over Validation

Offline validation must reject:

- entries that contain both `speaker` and `character`, or neither one;
- unknown speaker keys;
- unsupported or non-string `delivery` values;
- unsupported production modes or malformed production objects;
- managed segments whose speaker has no synthesis-capable provider;
- supplied segments with a missing WAV, missing provenance record, mismatched
    approved text, unsafe path, or stale hash;
- `on_screen` text missing verbatim from the video prompt;
- a `voice_over` or `off_screen` segment represented as a visible `Says:` cue;
- invalid or reused `continuity_group` values when adjacent text splits cannot
    be ordered unambiguously;
- any existing timing, path, overlap, duration, voice, or output error.

Validation should warn, rather than fail, when a voice-over speaker also appears
in `project.characters`; that can be intentional. Dry runs report speech counts
by delivery and show the prompt instructions that will be appended without
starting TTS or making API calls.

## Backward Compatibility

- Existing `dialogue[].character` entries behave exactly as `on_screen` speech.
- Existing entries without `production` behave as `managed` speech.
- Existing version-1 sidecars are regenerated under sidecar schema version 2.
    Version-2 sidecars remain reusable when normalized speaker, delivery, voice,
    text, and synthesis inputs are unchanged.
- Existing `--validate-dialogue`, `--voices-only`, and `--audio-only` flags keep
    their names for at least one compatibility release.
- New user-facing text may say "speech" while accepting the established CLI
    names.
- A later migration command may rewrite `character` to `speaker`, but normal
    execution must not edit storyboards automatically.

## Implementation Surface

Keep normalization and policy out of provider adapters:

- `storyboard_audio.py` normalizes `speaker` and `character`, validates delivery
    and timing, selects voice definitions, and emits synthesis metadata. Managed
    segments are sent through the existing provider path. Production-source and
    supplied-segment handling remain pending.
- `storyboard_media.py` continues placing WAV inputs on the timeline; it adds
    normalized speaker and delivery values to the stable mix fingerprint.
- `run_storyboard.py` composes the effective video prompt in memory. When a shot
    has off-screen or voice-over segments, `render_clip` reads the authored prompt,
    appends the deterministic postproduction-speech block, and passes the result
    through the existing `generate_video.py --prompt` option instead of
    `--prompt-file`.
- `generate_video.py` remains unaware of storyboard speech semantics; it accepts
    the already composed prompt.
- `storyboard_review.py` updates timing exactly as it does today and preserves
    immutable speaker and delivery fields while applying constrained edits.

The implementation does not write generated prompt files beside the authored
prompts. Recording the SHA-256 of the effective composed prompt in a dedicated
video sidecar remains pending.

## Goals

- Turn a character brief into a stable, reusable local voice definition.
- Keep voice creation separate from per-line dialogue synthesis.
- Make audition candidates reproducible and comparable.
- Require human approval before a voice enters production.
- Record source, model revision, settings, rights basis, and review decision.
- Reuse the existing `project.voices`, dialogue fingerprint, mixing, and review
    pipeline.
- Keep reference recordings and generated speech local by default when using a
    local provider, without making locality a voice-over requirement.
- Make changing a voice invalidate only affected dialogue and downstream mixes.

## Non-goals

- Cloning a real person without explicit permission.
- Claiming that a Kokoro blend is globally unique.
- Automatically choosing a voice from a prose character description.
- Training or fine-tuning a new TTS model in the first release.
- Committing downloaded model weights, runtime caches, or rejected auditions.
- Replacing the existing human dialogue and final-mix review.

## Character Voice Brief

Create a short brief before generating candidates. Avoid references such as
"sound exactly like" a living actor or another identifiable person. Describe
performance properties instead:

```text
Character: the-repairman
Age impression: late 40s to early 60s
Register: low-mid
Texture: dry and slightly worn, not gravelly
Pace: deliberate, with short pauses
Energy: restrained under pressure
Accent/language: General American English
Avoid: announcer cadence, exaggerated villainy, breathy delivery
```

The brief guides auditioning but is not a production voice asset. The approved
provider configuration is the source of truth.

## Path A: Create a Raven Reference Voice

Use this path when the production can record an original performance and has a
documented right to synthesize from it.

### Recording Requirements

- Record one speaker in a quiet, dry room with no music or effects.
- Use 6-15 seconds of clean speech as the initial target.
- Include natural vowels, consonant clusters, sibilants, and plosives.
- Prefer a steady, representative performance over extreme emotion.
- Avoid clipping, aggressive denoising, long silence, and room reverb.
- Preserve the original recording; create a conditioned derivative rather than
    destructively editing the source.

Store the approved reference under the storyboard project:

```text
<Project>/voices/the-repairman-v1.wav
```

The current pipeline accepts WAV or MP3, requires the file to remain inside the
storyboard project, and records its SHA-256 in synthesis fingerprints. WAV is
preferred for an approved production reference.

### Smoke Test

Use the existing local Raven command before registering the voice:

```bash
python3 tools/setup_raven.py --check-installation
python3 generate_voice.py \
    --voice Project/voices/the-repairman-v1.wav \
    --voice-id the-repairman-v1 \
    --text "The signal is clean, but I do not trust it." \
    --output Project/audio/voice-auditions/the-repairman-v1.wav
```

Start with the accepted production profile: int8 precision, temperature `0.2`,
four LSD steps, automatic thread count, and comma softening. Profile changes
must be auditioned; they are part of the voice identity used by the cache.

### Storyboard Registration

This is supported by the current validator:

```json
{
    "project": {
        "voices": {
            "the_repairman": {
                "provider": "pocket_tts_raven",
                "voice_id": "the-repairman-v1",
                "reference_audio": "Project/voices/the-repairman-v1.wav",
                "consent": {
                    "basis": "owner",
                    "recorded_at": "2026-09-11T12:00:00Z",
                    "notes": "Original fictional-character performance recorded for this project."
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

`voice_id` is a stable technical identifier, not a person's display name. Use a
new version such as `the-repairman-v2` when the approved source recording or
creative identity changes materially.

## Path B: Design a Kokoro Voice

Use this path when a licensed built-in voice is acceptable and recording a
reference speaker is unnecessary. The proposed workflow supports either one
preset or a weighted blend of presets.

Kokoro voice names encode language/accent family and a voice name, for example
`af_heart`, `am_michael`, `bf_emma`, or `bm_george`. Read the complete list from
the pinned model revision rather than copying it into this document. Language
support and pronunciation quality must be evaluated per character.

As verified on 2026-09-11, the Hugging Face repository
`hexgrad/Kokoro-82M` identifies itself as text-to-speech, advertises an
Apache-2.0 tag, and resolves to revision
`f3ff3571791e39611d31c381e3a41a3af07b4987`. Production setup must pin a
reviewed revision and separately review the model card, voice files, dependency
licenses, and distribution terms. A moving repository default is not a
production pin.

### Preset Workflow

1. Filter presets by the required language and pronunciation behavior.
2. Render the same fixed audition corpus for each candidate.
3. Normalize audition files to the same loudness for fair listening.
4. Review candidates without showing preset names when practical.
5. Freeze the chosen preset, language, speed, model revision, and runtime
     version in the voice definition.

### Blend Workflow

Use blending only when no single preset fits. Begin with two presets from a
compatible language family and a coarse grid such as 25/75, 50/50, and 75/25.
Advance only useful candidates to finer adjustments.

The canonical asset must be a JSON blend recipe, not a copied `.pt` tensor:

```json
{
    "kind": "blend",
    "components": [
        { "preset": "am_michael", "weight": 0.7 },
        { "preset": "bm_george", "weight": 0.3 }
    ]
}
```

Weights must be finite, non-negative, and normalized to sum to `1.0`. Component
order is canonicalized for fingerprinting. Loading arbitrary serialized tensor
files is out of scope because it weakens provenance, portability, validation,
and deserialization safety.

### Proposed Storyboard Registration

The following schema requires a new `kokoro` provider adapter and
provider-specific validation:

```json
{
    "project": {
        "voices": {
            "the_repairman": {
                "provider": "kokoro",
                "voice_id": "the-repairman-designed-v1",
                "language": "a",
                "source": {
                    "kind": "blend",
                    "components": [
                        { "preset": "am_michael", "weight": 0.7 },
                        { "preset": "bm_george", "weight": 0.3 }
                    ]
                },
                "model": {
                    "repository": "hexgrad/Kokoro-82M",
                    "revision": "f3ff3571791e39611d31c381e3a41a3af07b4987"
                },
                "consent": {
                    "basis": "licensed_preset",
                    "notes": "Designed from reviewed model presets; no personal reference recording used."
                },
                "settings": {
                    "speed": 1.0
                }
            }
        }
    }
}
```

For a single preset, use:

```json
"source": { "kind": "preset", "preset": "af_heart" }
```

The existing `consent` field is retained for schema compatibility, but its
`basis` describes provenance and usage rights for preset-derived voices. It
must never imply that a preset is a recording of a consenting individual.

## Fixed Audition Corpus

Every candidate must render the same lines. Keep the corpus short enough to
compare quickly but broad enough to expose common failures:

- a neutral sentence representative of the screenplay;
- a short reaction of three to six words;
- a longer line with commas and a natural pause;
- a question and an urgent statement;
- character names and story-specific vocabulary;
- a line rich in sibilants, plosives, and numbers.

Do not tune the voice against only one flattering sentence. Keep audition text
out of production dialogue fingerprints and store it in a versioned fixture.

## Human Approval Gate

Review candidates at matched loudness and without effects. Score each on a
simple five-point scale:

| Dimension | Question |
|---|---|
| Character fit | Does the voice support the brief without caricature? |
| Identity stability | Does it sound like the same speaker across all lines? |
| Intelligibility | Are names, numbers, and sentence boundaries clear? |
| Artifact control | Are there clicks, dropped words, repetitions, or unstable pitch? |
| Pace | Can typical lines fit their shots without extreme speed changes? |
| Emotional range | Can delivery vary without losing identity? |

Approval records the reviewer, timestamp, candidate configuration hash, model
revision, corpus revision, and notes. Rejected candidates remain temporary
audition artifacts and are not added to `project.voices`.

## Artifact Layout

```text
<Project>/
    voices/
        the-repairman-v1.wav          # Raven reference, when applicable
        approvals/
            the-repairman-v1.json       # approval and provenance record
    audio/
        voice-auditions/              # generated, ignored by default
        dialogue/                     # accepted per-line renders and sidecars
```

For Kokoro, the versioned blend recipe lives in `storyboard.json`; downloaded
weights and preset tensors remain in a verified local model cache. For Raven,
`.raven-cache`, embeddings, conditioned state, server logs, and temporary files
remain generated artifacts.

Do not commit personal voice recordings to a public repository. A private
project may version an approved reference only when access, consent, retention,
and deletion requirements permit it.

## Validation and Fingerprints

Generalize `storyboard_audio.py` to dispatch voice validation by `provider`.
Shared checks retain stable `voice_id`, non-empty provenance, and unique native
IDs. Provider-specific checks are:

**Raven**

- Existing WAV/MP3 reference inside the storyboard project.
- Non-empty consent basis.
- Known Raven settings and valid ranges.
- Reference hash, engine revision, model manifest, and settings in the
    synthesis fingerprint.

**Kokoro**

- Pinned repository and full revision hash.
- Known language code and preset names from the pinned installation manifest.
- Exactly one valid `preset` or `blend` source.
- Two or more unique blend components with normalized finite weights.
- Known settings such as bounded positive speed.
- Model revision, runtime version, language, canonical recipe, settings, and
    text policy in the synthesis fingerprint.

Validation and dry runs must not download models or start either runtime.
Normal synthesis must refuse an installation whose manifest does not match the
voice definition's pinned revision.

## Proposed Tooling

Add one audition tool rather than embedding voice design in normal storyboard
runs:

```bash
python3 tools/audition_voices.py \
    --provider kokoro \
    --presets am_michael,bm_george \
    --blend-grid 0.25 \
    --corpus tests/fixtures/voice-audition-corpus.json \
    --output-dir Project/audio/voice-auditions/the-repairman
```

The tool emits candidate WAVs and a report containing configuration, hashes,
timings, and local paths. It must not edit `storyboard.json` or approve a
candidate automatically. A separate explicit promotion command can write an
approval record and print the registry fragment for review.

`generate_voice.py` remains the direct Raven diagnostic command. Normal
production continues through:

```bash
python3 run_storyboard.py --validate-dialogue
python3 run_storyboard.py --voices-only
python3 run_storyboard.py --audio-only
```

## Implementation Phases

### Phase 1A: Add Speech Delivery Semantics - Implemented

1. [x] Normalize preferred `speaker` and legacy `character` through shared
    helpers.
2. [x] Accept exactly one of `speaker` or `character` and validate `delivery`.
3. [x] Require verbatim visual-prompt text only for `on_screen` segments.
4. [x] Append deterministic no-lip-sync instructions for `off_screen` and
    `voice_over` segments.
5. [x] Carry speaker and delivery through synthesis sidecars, synthesis and mix
    fingerprints, and review-deck labels.
6. [x] Preserve speaker and delivery as immutable fields during constrained
    review edits.
7. [x] Keep root and storyboard-film template implementations byte-identical.

Implemented exit criterion: one registered voice can serve both visible speech
and internal voice-over; only visible speech must appear in the authored visual
prompt; non-on-screen delivery adds no-lip-sync constraints; and all delivery
types use the existing generation, mix, and mux path.

### Phase 1B: Add Production Source Semantics - Pending

1. [ ] Add an explicit `production.mode` contract without coupling production
    to delivery.
2. [ ] Support approved supplied WAV files without invoking TTS.
3. [ ] Validate supplied-audio provenance, text, paths, format, and hashes.
4. [ ] Carry production mode through sidecars, dry runs, and review surfaces.

Exit criterion: managed local or remote synthesis and approved supplied audio
can all produce any delivery type without changing speaker identity.

### Phase 2: Formalize Voice Creation Records

1. Define a schema for audition reports and approval records.
2. Add the fixed audition corpus as a test fixture.
3. Document Raven recording and conditioning requirements in CLI help.
4. Add long-form narration cases to the corpus.
5. Add a report-only Raven audition mode using the existing provider.

Exit criterion: a Raven voice can be auditioned, approved, registered, and
validated without changing production synthesis behavior.

### Phase 3: Add the Kokoro Provider

1. Pin the reviewed Kokoro model, voice files, runtime dependencies, and
     licenses in an installation manifest.
2. Add explicit setup tooling that installs into a per-user cache.
3. Implement a `VoiceProvider` adapter that outputs canonical PCM16 WAV.
4. Extend provider-specific storyboard validation and fingerprints.
5. Add preset synthesis tests with network and model loading excluded from unit
     tests.

Exit criterion: one pinned preset generates and reuses dialogue through the
same storyboard pipeline as Raven.

### Phase 4: Add Reproducible Blends

1. Validate and canonicalize weighted blend recipes.
2. Load only allowlisted preset assets from the verified installation.
3. Add blend-grid audition generation and blinded review pages.
4. Include the canonical blend recipe in dialogue sidecars and cache keys.

Exit criterion: regenerating an approved recipe under the same pinned runtime
resolves the same voice definition and invalidates caches when any component,
weight, model revision, or setting changes.

### Phase 5: Storyboard Review Integration

1. Show provider, voice version, provenance basis, and approval status in the
     Studio voice inventory.
2. Group shot speech by on-screen, off-screen, and voice-over delivery.
3. Allow audition playback and explicit promotion on the loopback review
     server.
4. Prevent dialogue generation for unapproved voice definitions in production
     mode.
5. Keep experimentation available behind an explicit non-production flag.

## Test Strategy

Unit tests cover schema dispatch, preset allowlists, weight normalization,
canonical fingerprints, unsafe paths, unknown settings, missing approval, and
unchanged Raven behavior. Speech tests cover legacy normalization, all delivery
types, prompt requirements, no-lip-sync composition, mixed delivery within one
shot, overlap policy, continuity groups, review labels, and mix invalidation.
Production tests cover managed local and mocked remote adapters, supplied WAV
validation and provenance, replacement invalidation, and confirmation that
delivery never selects a provider. Adapter tests use fake runtimes and fixture
WAVs.

One opt-in integration test per provider verifies installation discovery,
synthesis, WAV normalization, sidecar metadata, cache reuse, and invalidation.
Listening acceptance remains manual because waveform checks cannot determine
character fit or speaker continuity.

## Acceptance Criteria

A voice-creation workflow is production-ready when:

- the voice has a stable versioned ID and approved provenance record;
- its source is a consented recording, a pinned preset or blend recipe, or
    another approved provider definition with equivalent provenance;
- the fixed corpus passes human review for fit, identity, intelligibility,
    artifacts, pace, and emotional range;
- narrators and off-screen speakers can use `project.voices` without a visual
    character entry;
- one character can use the same voice identity for on-screen dialogue and
    internal voice-over;
- voice-over may be produced by managed local or remote synthesis, or supplied
    as approved audio, without changing delivery semantics;
- voice-over text is not required in the visual prompt and produces an explicit
    no-lip-sync instruction;
- legacy character dialogue retains its existing on-screen behavior;
- storyboard validation succeeds without network access;
- repeated lines reuse matching sidecars and configuration changes invalidate
    them;
- dialogue renders mix and mux through the existing production path;
- no model weights, personal recordings, caches, or rejected auditions are
    committed unintentionally.

## Recommended Next Milestone

Implement Phase 1B with an approved supplied WAV and verify that it can replace
a managed voice-over render without changing speaker identity or delivery. This
will prove that production source is independent of delivery without adding
another runtime. Add Kokoro preset support next, then blending only after preset
synthesis is stable and its licensing and packaging review is complete.

## References

- [Kokoro-82M model repository](https://huggingface.co/hexgrad/Kokoro-82M)
- [Kokoro voice inventory](https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md)
- [Character voice consistency plan](character-voice-consistency-plan.md)
- [Pocket TTS Raven integration plan](pocket-tts-raven-storyboard-integration-plan.md)
- [Pocket TTS Raven distribution review](pocket-tts-raven-distribution-review.md)

