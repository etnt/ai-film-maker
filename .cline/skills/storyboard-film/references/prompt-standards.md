# Prompt standards — distilled rules for prompt files

Distilled from the sibling `video` and `image` skills (`~/git/visual-skills/`,
CC BY 4.0 — Serge Shima). Read those for depth; these rules are the hard floor.
A production-time audit script checked all of these — keep them true.

## Image prompts (`shot-NN-image.txt`, still start frames)

1. **Start with a verb**: "Create a wide establishing shot set in …"
2. **Positive framing only.** Describe what the frame contains. Banned:
   "no text", "avoid …", "without people". Invert: what you want instead.
3. **Era/genre anchor up front** ("1950s atomic-age pulp") — models fill in
   authentic details from world knowledge; one anchor only.
4. **Character identity block, word-for-word identical in every prompt.**
   Physical descriptors only (age, build, face, clothing, props) — no names of
   feelings. Copy the block from `prompts/style-guide.txt` unchanged.
5. **Be specific**: materials ("brushed chrome"), colors, positions, lens
   (framing words, not f-stops).
6. Text-to-be-rendered goes in exact quotes; lettering that must stay
   illegible is described as "abstract stencil-shaped stamp marks".

## Video prompts (`shot-NN-video.txt`, image-to-video clips)

Veo image-to-video skeleton — the start image carries statics; the prompt
carries change:

```
Maintain the subject from the first frame. [Primary motion].
[One camera move]. [Light change / atmosphere]. [Style tail].

Audio: [ambience]
Says: <Character> says: "…"
SFX: (one punctual event)

Ends on [explicit final frame].
Duration: [4 / 6 / 8] seconds.
```

1. **Open with "Maintain the subject from the first frame."** Never re-describe
   the set, characters or style beyond a short style tail — the start image
   already holds them. Re-description fights the reference.
2. **Lead with subject/action, then camera.** One primary camera move per shot.
3. **Explicit audio labels**: `Audio:` (ambience), `Says:` (dialogue,
   lead-in verb + colon form), `SFX:` (punctual events in parentheses).
   `Says:` lines are **verbatim from the source text** — never paraphrase,
   abbreviate or "trim to fit" a pre-chosen duration; that is how the first
   production lost its dialogue. If a line runs longer than the clip,
   lengthen the shot (within model-supported durations) or split the line
   across shots — cut shots, not sentences.
4. **Final image rule**: every prompt ends with "Ends on …" — the model uses
   the ending as its emotional destination.
5. **Duration line must match** the shot's `duration` in `storyboard.json`.
6. **50–200 words** total. Longer = contradiction risk; shorter = mush.
7. **Banned filler words** (they do not render; they mark laziness):
   cinematic, dynamic camera, stunning, epic, masterpiece, high quality,
   beautiful lighting, "he is sad" (name feelings only through the body).
8. **Three-detail check per shot**: one environmental pressure (light, weather,
   surface), one physical micro-action (jaw locks, shoulders drop), one sound
   anchor or visual motif. A shot with zero is filler — rewrite it.
9. **Duration discipline**: model-native clip lengths only (verify live, Stage 4
   of the pipeline). Long stories live in multiple clips, not one bloated prompt.
10. **Dialogue coverage audit**: before rendering, tick every spoken line of
   the source text against the `Says:` lines of the shot prompts — each line
   exactly once, nothing dropped, nothing paraphrased. The runner's
   read-through (`run_storyboard.py --play`) prints each shot's dialogue and
   duration for exactly this check. A line that won't fit its clip means the
   duration is wrong, not the words.

### Reverse frame-pair prompts for entrances and reveals

Flag a shot for review when a recurring character is absent in the opening
frame and enters or is revealed during the shot. If exact identity and final
blocking are important, use `video.input_mode: "reverse_frame_pair"` with an
approved character-present `video.end_image`.

The prompt describes the **backward generation**, not the final playback:

- Begin from the supplied character-present frame.
- Describe the character moving backward out of view through ordinary motion
   and occlusion until the supplied empty frame is reached.
- Preserve stationary subjects, set geometry, lighting, and camera position.
- End on the exact supplied last frame; prohibit dissolving, morphing,
   shrinking, duplication, or erasure when those shortcuts are plausible.
- Set `video.audio: false`. Reversing model-native audio is not production
   usable; add dialogue, ambience, and effects in postproduction.

After generation, the runner reverses the downloaded video, producing the
intended forward entrance or reveal. This is a targeted continuity technique,
not a default for every entrance; use normal forward generation when exact
identity and endpoint composition are not at risk.

## Reference-image identity locking (default for character/set continuity)

Text descriptions alone do not lock a face — two independent generations of
the same description produce different people. Lock identity with pixels:

1. **Reference anchors** (`project.reference_images` in the storyboard):
   one canonical image per recurring character plus one per recurring set.
   Generate them FIRST — ideally derived by image-to-image from an already
   approved still (e.g. the film's establishing shot), so everything
   lineages back to a frame you have actually seen. Anchor prompts are
   character/set sheets that name the identity source: "Reference 1 defines
   this character — keep facial features, wardrobe and props exactly
   identical to the person shown in the reference."
2. **Per-shot references** (`shot.start_image.references`): each entry is
   `{"ref": "<anchor key>", "role": "Reference N defines <SUBJECT>: keep
   <face/wardrobe/geometry> exactly identical."}` The runner attaches the
   anchor images as `input_references` (free on seedream-class models) and
   appends the role sentences as a binding block to the prompt.
3. **Role discipline (U13)**: every reference gets an explicit role stating
   what it defines and that identity must be kept; numbering in the role
   text must match the payload order.
4. Shots without recurring characters/sets (e.g. pure landscape inserts)
   simply omit `references`.

## Cross-image prompt consistency

- Same character identity block everywhere (image prompts).
- Put recurring prop, wearable, vehicle, or set-fixture identity in a declared
   visual asset with canonical references and constraints. Bind that asset to
   each relevant shot; do not duplicate its design prose in every prompt.
- Shot image prompts describe composition, visibility, and current action. The
   runner appends reference roles and asset continuity constraints in a stable
   order, so authored prompts must not contradict those bindings.
- Same era anchor and style tail everywhere.
- Recurring visual motif + sound anchor across shots make the edit feel authored.

