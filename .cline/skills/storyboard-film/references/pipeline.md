# Pipeline — 7 stages from source text to finished film

Worked example: `The-Repairman` project in the `ai-film-maker` repo
(11 shots, 107 s, ≈ $20.72 base cost at 1080p). Commands assume that repo
layout; adapt paths per project.

## Stage 0 — Gather requirements

Before storyboarding, pin down (ask if unclear):
- Source text (scene, story, script) and which part becomes the film.
- Target length, aspect ratio (16:9 default), audio on/off.
- Models: use the default workhorses unless told otherwise
  (see `cost-bom.md`); confirm constraints live in Stage 4.
- Dialogue policy: whether the source's spoken lines must be carried verbatim
  into the clips (default: yes, audio on) or the film runs silent/VO.
- Voice policy: native model speech or consented managed voices. For managed
  voices, identify the local reference recording and record its consent basis.
- Whether the user wants the full run or only the package + BOM (dry-run).

## Stage 1 — Storyboard the source

Break the source into shots (5–15 s of screen time each). For dramaturgy
quality apply the sibling `video` skill's method (three-layer storyboard,
five anchors, three-detail check); minimum bar for every shot:

- One story beat quoted or paraphrased from the source.
- One story function (change emotion / advance action / increase pressure).
- One visual subject + one motivated camera move.
- A deliberate insert/scale shot every ~5 shots sells what dialogue cannot.

**Flag entrances and reveals during shot design.** When a recurring character
is absent from the opening frame but comes into view during the shot, mark the
shot as a **reverse frame-pair candidate**. A forward image-to-video run has no
character pixels in its first frame from which to preserve identity, so a
precisely blocked entrance may need to be generated backward from an approved
frame containing the character and then reversed. Prefer this method when the
arrival must land on an exact identity, pose, or composition. It is a candidate,
not a blanket rule: ordinary `first_frame` generation may be sufficient for a
distant, occluded, or identity-insensitive entrance, while a model-supported
`references` run may be preferable when visual guidance matters more than exact
opening composition. Record the decision in the shot notes before writing its
prompts and JSON.

**Dialogue inventory — do this before writing any prompts.** List every
spoken line in the source text and assign each line to exactly one shot,
verbatim. Size speech-bearing shots to the speech (roughly 2–3 spoken words
per second plus beats of silence between lines). Paraphrasing or trimming
lines to fit a pre-chosen duration is how dialogue gets silently lost: the
first production compressed its lines into fragments, then had to restore
them from the source and re-size seven shots (86 s → 107 s) afterwards.
Keep the inventory in the project notes and tick each line off against a
`Says:` line before Stage 6. For managed voices, also encode every item in the
shot's structured `dialogue` array; this is the machine-readable source while
the prompt remains the human/model-facing copy.

Number shots `shot-01`, `shot-02`, … — the zero-padded id is the join key for
all filenames, JSON ordering and the final concat.

## Stage 2 — Write prompt files (`prompts/`)

Per shot, two self-contained files following `prompt-standards.md`:
- `shot-NN-image.txt` — start-image generation prompt (still frame).
- `shot-NN-video.txt` — video generation prompt (motion/audio only).
  Carry source dialogue **verbatim** into the `Says:` line — never paraphrase
  or trim. If a line doesn't fit the shot, lengthen or split the shot
  (within Stage 4 model limits), not the words.

For a reverse frame-pair candidate, also create or select an approved end image
showing the character in the intended final composition. Write the video prompt
in **generation direction**: begin from that character-present image and
describe the character moving backward out of frame until the empty opening
image is reached. The runner reverses the generated clip for editorial playback.
Do not include native generated audio; reversed shots use postproduction audio.
Plus `style-guide.txt` — shared style + character bible (reference material;
individual prompts must still be self-contained).
Plus, when characters/sets recur, create one **reference anchor prompt per
anchor** (`ref-<key>.txt`): a character sheet or set sheet whose prompt names
the identity source ("Reference 1 defines this character — keep … exactly
identical"). Every `project.reference_images.<key>.prompt_file` added in Stage
3 must point to one of these files; do not leave reference prompts as unwritten
JSON paths. `run_storyboard.py --refs-only` reads each prompt file before it can
generate the corresponding anchor. See `prompt-standards.md` § Reference-image
identity locking.

For every recurring identity-sensitive prop, wearable, vehicle, or set
fixture, create a canonical reference prompt as well. Keep its invariant design
and attachment rules out of per-shot prose; those belong to the asset declared
in Stage 3. Per-shot prompts state only framing, visibility, occlusion, and
action.

## Stage 3 — Assemble `storyboard.json`

Single source of truth; schema in `storyboard-schema.md`. Start from
`templates/storyboard.json`. Paths inside the JSON are relative to the
repository root (the parent of the project directory) so that every `command`
string works when run from the repo root.

Declare recurring visual objects in `project.assets` and bind each one only to
relevant shots through `start_image.assets`. Use explicit visibility and
shot-specific notes. Do not infer bindings from character ownership.

For each selected reverse frame-pair shot, set
`video.input_mode: "reverse_frame_pair"`, keep `video.start_image` as the
forward opening frame, and set `video.end_image` to the character-present
forward final frame. Set `video.audio: false`; dialogue, ambience, and effects
must be mixed after reversal. Verify both endpoint images before rendering.

## Stage 4 — Verify capabilities and pricing LIVE

Before the BOM, query the live APIs (model discovery needs no API key):

```bash
curl -s https://openrouter.ai/api/v1/videos/models            # pricing_skus, supported_durations/resolutions/aspect_ratios
curl -s https://openrouter.ai/api/v1/images/models            # image models
curl -s https://openrouter.ai/api/v1/images/models/{model}/endpoints   # per-endpoint pricing
```

Adjust the storyboard to what the models actually support — e.g. Veo 3.1 Lite
only accepts 4/6/8 s clips, which cannot hold the worked example's restored
dialogue; the production therefore uses seedance-2.0 (4–15 s) with durations
sized to the speech. Record the checked date next to the prices you use.

**When a duration changes, dialogue changes with it.** Re-check every
`Says:` line in the affected shot still fits its clip, and keep the three
copies of the value in sync: the prompt's `Duration:` line, `video.duration`
in `storyboard.json`, and the `command` field. Then re-cost the BOM.

## Stage 5 — BOM (`bom.json` + `bom.md`)

Write the typed, machine-readable values to canonical `bom.json`, then render
the same per-shot line items, totals, retake allowance, and wall-clock estimate
as `bom.md`; schema and template are in `cost-bom.md`. Consumers must read the
JSON and must not scrape Markdown. If the user only asked for estimates, stop
here.

## Stage 6 — Generate

**Read-through gate: never render clips before the dialogue audit passes.**
A dropped or truncated line is invisible in the stills and only surfaces
after you have paid for clips.

Before running `--refs-only`, verify that every
`project.reference_images.<key>.prompt_file` exists and contains the complete
standalone character/set-sheet prompt created in Stage 2. The switch generates
images from those prompt files; it does not synthesize missing prompts.

```bash
python3 <project>/run_storyboard.py --play         # 0) table read-through (zero cost, no API key)
python3 <project>/run_storyboard.py --validate-dialogue # 1) managed-voice schema gate (zero cost)
python3 tools/setup_raven.py --accept-model-terms       # 2) one-time local Raven install
python3 <project>/run_storyboard.py --voices-only       # 3) synthesize/reuse dialogue WAVs
python3 <project>/run_storyboard.py --dry-run      # 2) preview, zero cost
python3 <project>/run_storyboard.py --refs-only    # 3) reference anchors
#    HUMAN/VISION REVIEW: approve canonical asset anchors before shot frames
python3 <project>/run_storyboard.py --images-only  # 4) all start images
python3 <project>/run_storyboard.py --create-deck  # 5) HTML review deck (zero cost, no API key)
# 6) HUMAN/VISION REVIEW of images/ against the anchors and each other;
#    re-roll offenders with --shots/--force-images before proceeding
python3 <project>/run_storyboard.py                # 7) clips
python3 <project>/run_storyboard.py --shots shot-04 --force-images  # re-roll one still
```

`--play` prints a shot-by-shot read-through (synopsis, the `Says:` dialogue
pulled from each video prompt, audio/SFX cues, end frames) and honors
`--shots` for partial playbacks — read the film aloud against the durations
and tick off the Stage 1 dialogue inventory before spending anything.

**Still-review gate: never render clips before the stills are approved.** A
wrong face caught at the image stage costs a $0.035 re-roll; caught after
clip generation it costs $0.64 per clip (plus a re-render).

`--create-deck` writes one dark blue HTML page per shot to the project's
`deck/` directory. Each page combines the existing start image, synopsis and
full video prompt, with previous/next links for sequential review. The Studio
summarizes visual-asset binding coverage and missing anchors; shot pages show
bound asset visibility, notes, constraints, and safe canonical thumbnails.
This view is read-only: authoring and candidate approval remain deliberate
filesystem/storyboard changes. It honors `--shots` and needs no API key.

The runner generates reference anchors first, then each missing start image
with its `input_references` identity locks, then invokes `generate_video.py`
per shot. Poll until done; each clip lands with a `.json` sidecar (job id,
cost, usage).

## Stage 7 — Assemble and reconcile

```bash
ffmpeg -f concat -safe 0 -i <(for n in 01 02 03; do
  echo "file 'project/clips/shot-$n.mp4'"; done) -c copy final.mp4
```

Reconcile: sum `usage.cost` from the sidecars and compare against the BOM;
write the delta into the project notes. Failed/absent shots: re-roll
individually (`--shots`) rather than re-running everything.
