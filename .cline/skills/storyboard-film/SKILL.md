---
name: storyboard-film
description: "Turn source text (a scene, short story, or script) into a fully automated AI-video production package: shot-by-shot storyboard, per-shot start-image and video prompt files, a machine-readable storyboard.json that drives a batch runner (start images via the OpenRouter Image API, clips via generate_video.py image-to-video), a cost/time BOM verified against the live Models API, and final clip concatenation. TRIGGER when the user wants to storyboard a scene or story for AI video generation, batch-generate video clips from prompts, estimate AI video generation cost and time, structure a multi-shot film as JSON for automation, use the repo's generate_video.py at scale, verify model pricing/duration constraints before committing, or make sure a story's spoken dialogue survives verbatim into the generated clips (dialogue inventory + zero-cost read-through audit). Use the sibling `video` and `image` skills for prompt craft depth; this skill owns the production pipeline. SKIP for one-off single prompts with no batch pipeline, for Kling-specific multi-shot scripting (use kling.ai-custom-multi-shots-scriptwriting), or for fictional adaptation with publishing copy (use ai-fictive-story-films)."
---

# Storyboard-to-film pipeline

Turn a piece of source text into a finished short film assembled from
AI-generated clips, with every artifact machine-readable so the whole
production can be regenerated or re-rolled with one command.

Unless the user specifies otherwise, use `openai/gpt-image-2` for images,
`minimax/hailuo-3` for video, and `openai/gpt-audio-mini` for general audio.
For recurring character voices that require reference conditioning, use the
storyboard's configured managed voice provider; the bundled implementation is
Pocket TTS Raven because GPT Audio Mini does not support voice cloning.

The reference implementation is the `The-Repairman` project in the
`ai-film-maker` repository: source scene → 11-shot storyboard → per-shot
and reference-anchor prompt files → `storyboard.json` → automated start-image
+ clip generation → BOM.

## The seven iron rules (learned in production)

1. **`storyboard.json` is the single source of truth.** Every shot groups its
   prompt files, start image, output clip, model and parameters. Human docs
   (storyboard.md) reference it; never fork the information.
2. **Prompt files are self-contained and complete.** Each file works standalone
   when passed to a generator: style + identity + action in one file, no
   assembly needed. Create every prompt file referenced by `storyboard.json`,
   including one `ref-<key>.txt` for every `project.reference_images` entry;
   `run_storyboard.py --refs-only` reads those files to generate the anchors.
3. **Source dialogue is carried, never compressed.** Every spoken line in the
   source text appears verbatim in exactly one shot's video prompt (`Says:`
   line); clip durations are sized to the speech — never paraphrase or trim
   lines to fit a pre-chosen duration. Audit coverage with the zero-cost
   read-through (`run_storyboard.py --play`) before rendering anything. The
   first production silently paraphrased dialogue into fragments and had to
   restore it after the fact, re-sizing seven shots and re-costing the BOM
   (see `references/lessons.md`).
   When managed voices are configured, mirror each line in structured
   `dialogue` data and run `run_storyboard.py --validate-dialogue` before any
   paid generation.
   Install the pinned local provider once with
   `python3 tools/setup_raven.py --accept-model-terms`, then generate managed
   dialogue with `run_storyboard.py --voices-only` (optionally `--shots` and
   `--force-audio`). Normal storyboard runs never build or download models.
4. **Verify model constraints and pricing LIVE before committing.** Capabilities
   change (e.g. supported durations 4/6/8 s only); query the Models APIs and
   adjust the storyboard (trim durations, swap resolutions) — then write the BOM.
5. **Prompts follow the prompt standards** (see `references/prompt-standards.md`):
   Veo image-to-video skeleton for clips, golden rules for stills. Banned filler
   words never render; concrete physical details do.
6. **Budget with a BOM that includes a retake allowance.** Write canonical,
   typed values to `bom.json`, render the same information for people in
   `bom.md`, and reconcile actual spend afterwards via the `usage.cost`
   recorded in each clip's `.json` sidecar. Never make consumers parse Markdown.
7. **Recurring identity-sensitive objects are assets.** Declare props,
   wearables, vehicles, and set fixtures in `project.assets`, attach approved
   canonical references, and bind them explicitly through
   `shot.start_image.assets`. Keep canonical appearance and attachment rules on
   the asset; shot prompts contain only composition, visibility, and action.
   Generation never implies approval.

## Mandatory reading order — DO NOT PRODUCE ARTIFACTS WITHOUT THIS

1. Always → [references/pipeline.md](references/pipeline.md) — the 7-stage
   workflow with commands and the worked example.
2. Always → [references/prompt-standards.md](references/prompt-standards.md) —
   distilled prompt rules for image + video files.
3. Always → [references/storyboard-schema.md](references/storyboard-schema.md) —
   the JSON schema, path conventions and runner contract.
4. When estimating cost/time or choosing models →
   [references/cost-bom.md](references/cost-bom.md) — workhorse defaults,
   live-verification commands, BOM template.

For prompt-craft depth (dramaturgy, camera vocabulary, model-specific syntax),
read the sibling skills `video` and `image` (vendored in this repo at
`vendor/visual-skills/` and exposed to Cline via the symlinks in
`.cline/skills/`) — this
skill's standards are a distilled subset; defer to theirs when they conflict
and record the delta in this skill (see "Improving this skill" below).

## Output

A project directory (one per film) containing `storyboard.md`,
`storyboard.json`, `prompts/` (all per-shot prompts plus every reference-anchor
prompt named by `project.reference_images`), optional consented `voices/`,
`run_storyboard.py`, its `storyboard_audio.py`, `storyboard_sound.py`,
`storyboard_review.py`, `foley_approval.py`, `storyboard_media.py`, and
`stable_audio_3_mlx.py` companions, then generated
`images/`, optional HTML review `deck/`, `audio/`, and `clips/` plus canonical
`bom.json` and human-readable `bom.md`. Default output is the full package; if
the user only wants estimates, produce stages 1–5 and stop before generation.

## Improving this skill

This skill is meant to grow. After each production, append lessons to
`references/lessons.md` (create it if missing): new model constraints found via
the live APIs, failure modes, price changes, runner fixes. If the sibling
`video`/`image` skills change their rules, update
`references/prompt-standards.md` to match.
