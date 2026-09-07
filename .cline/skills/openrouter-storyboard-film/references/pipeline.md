# Pipeline — 7 stages from source text to finished film

Worked example: `The-Repairman` project in the `generate-video` repo
(11 shots, 86 s, ≈ $7.27 base cost). Commands assume that repo layout; adapt
paths per project.

## Stage 0 — Gather requirements

Before storyboarding, pin down (ask if unclear):
- Source text (scene, story, script) and which part becomes the film.
- Target length, aspect ratio (16:9 default), audio on/off.
- Models: use the default workhorses unless told otherwise
  (see `cost-bom.md`); confirm constraints live in Stage 4.
- Whether the user wants the full run or only the package + BOM (dry-run).

## Stage 1 — Storyboard the source

Break the source into shots (5–15 s of screen time each). For dramaturgy
quality apply the sibling `video` skill's method (three-layer storyboard,
five anchors, three-detail check); minimum bar for every shot:

- One story beat quoted or paraphrased from the source.
- One story function (change emotion / advance action / increase pressure).
- One visual subject + one motivated camera move.
- A deliberate insert/scale shot every ~5 shots sells what dialogue cannot.

Number shots `shot-01`, `shot-02`, … — the zero-padded id is the join key for
all filenames, JSON ordering and the final concat.

## Stage 2 — Write prompt files (`prompts/`)

Per shot, two self-contained files following `prompt-standards.md`:
- `shot-NN-image.txt` — start-image generation prompt (still frame).
- `shot-NN-video.txt` — video generation prompt (motion/audio only).
Plus `style-guide.txt` — shared style + character bible (reference material;
individual prompts must still be self-contained).
Plus, when characters/sets recur, one **reference anchor prompt per anchor**
(`ref-<key>.txt`): a character sheet or set sheet whose prompt names the
identity source ("Reference 1 defines this character — keep … exactly
identical"). See `prompt-standards.md` § Reference-image identity locking.

## Stage 3 — Assemble `storyboard.json`

Single source of truth; schema in `storyboard-schema.md`. Start from
`templates/storyboard.json`. Paths inside the JSON are relative to the
repository root (the parent of the project directory) so that every `command`
string works when run from the repo root.

## Stage 4 — Verify capabilities and pricing LIVE

Before the BOM, query the live APIs (model discovery needs no API key):

```bash
curl -s https://openrouter.ai/api/v1/videos/models            # pricing_skus, supported_durations/resolutions/aspect_ratios
curl -s https://openrouter.ai/api/v1/images/models            # image models
curl -s https://openrouter.ai/api/v1/images/models/{model}/endpoints   # per-endpoint pricing
```

Adjust the storyboard to what the models actually support — e.g. Veo 3.1 Lite
only accepts 4/6/8 s clips, so 10 s shots were trimmed to 8 s in the worked
example. Record the checked date next to the prices you use.

## Stage 5 — BOM (`bom.md`)

Per-shot line items + totals with a retake allowance; template in
`cost-bom.md`. Also estimate wall-clock time (image seconds + clip minutes +
polling). If the user only asked for estimates, stop here.

## Stage 6 — Generate

**Review gate: never render clips before the stills are approved.** A wrong
face caught at the image stage costs a $0.035 re-roll; caught after clip
generation it costs $0.64 per clip (plus a re-render).

```bash
python3 <project>/run_storyboard.py --dry-run      # always first: zero cost
python3 <project>/run_storyboard.py --refs-only    # 1) reference anchors
python3 <project>/run_storyboard.py --images-only  # 2) all start images
# 3) HUMAN/VISION REVIEW of images/ against the anchors and each other;
#    re-roll offenders with --shots/--force-images before proceeding
python3 <project>/run_storyboard.py                # 4) clips
python3 <project>/run_storyboard.py --shots shot-04 --force-images  # re-roll one still
```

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
