# Lessons learned

Production notes discovered while using this skill. Append after each run.

## 2026-09-15 — Character entrances and reverse frame pairs

- **An empty opening frame cannot preserve an entering character's identity.**
  When a recurring character comes into view during a shot, flag the shot as a
  reverse frame-pair candidate. If identity and final blocking matter, compose
  and approve the character-present final frame, generate backward from it to
  the empty opening frame, then reverse the result.
- **Prompt in generation direction.** Describe the character moving backward
  out of frame toward the supplied empty endpoint. The reversed output then
  plays as the intended entrance. Favor ordinary motion and occlusion; forbid
  morphing, dissolving, shrinking, duplication, and erasure.
- **Reverse video, not audio.** Set `video.audio: false` and use the managed
  postproduction mix. Reversed model-native dialogue and sound are unusable.
- This is a review flag rather than a universal rule. Forward generation can
  remain appropriate for distant or identity-insensitive entrances, and
  reference-image mode can provide looser identity guidance on supported
  models.

## 2026-09-07 — The-Repairman (first production)

- **Create output directories before downloading.** `generate_video.py`
  opened the output `.mp4` without creating its parent directory, so a
  finished (and already-billed) job crashed during download. Fixes: the
  runner pre-creates the clip's parent directory before invoking
  `generate_video.py`, and `generate_video.py`'s `download_video` creates
  the output parent itself.
- **A failed download does not lose the job.** If generation completed but
  the download failed, poll `GET /api/v1/videos/{job_id}` (the job id is in
  the console output / the runner log) and re-download from
  `unsigned_urls[0]` — no re-generation cost.
- The cost of a clip appears in the poll response (`usage.cost`) and in the
  sidecar `.json` next to the downloaded clip.

## 2026-09-07 — Identity drift and reference anchors

- **Text descriptions do not lock identity.** Identical character blocks in
  every image prompt still produce different faces per generation. The fix
  is pixel-level: `project.reference_images` anchors (character sheets /
  set sheets) generated once — best derived image-to-image from an approved
  still — then passed to every shot image via `input_references` with
  binding role sentences ("Reference N defines <SUBJECT>: keep … exactly
  identical"). Input references are free on seedream-class models.
- **Review stills before rendering clips.** Re-roll economics: a wrong face
  at the image stage costs $0.035; the same mistake after clip generation
  costs $0.64 per clip plus a re-render. The runner therefore supports
  `--refs-only` / `--images-only` gates, and Stage 6 makes the still review
  an explicit gate before clips.
- Practical: background long runs from an agent shell need a double-fork
  (`os.fork` + `os.setsid` + dup2 devnull) — plain `nohup … &` is killed
  with the tool's process group on timeout.
- **Never trust image filename extensions.** seedream returns JPEG bytes even
  when the output file is named `.png` (and generation succeeded anyway
  because providers tolerate a mislabeled data-URL MIME — but it is a latent
  failure). Both `run_storyboard.py` and `generate_video.py` therefore sniff
  the MIME from magic bytes (`sniff_image_mime`) before building data URLs.


## 2026-09-07 — Transient 502s during image generation

- The Image API intermittently returns HTTP 502 (provider hiccup). Per
  OpenRouter's docs, failed generations are **not billed**, so retries never
  double-charge. `post_image` therefore retries HTTP 5xx / 429 / network
  errors with exponential backoff (10 s → 20 s → 40 s, capped at 60 s, 3
  attempts) and only fails hard on other 4xx errors.
- The runner is resumable by design: finished artifacts are skipped, so
  after any crash simply re-run the same command — only missing shots are
  generated. (A run killed mid-request may still be billed server-side once
  without producing a file; re-running regenerates that one image.)

## 2026-09-07 — Dialogue silently compressed out of the video prompts

- **Prompt compression ate the film's dialogue.** The first storyboard pass
  paraphrased the source's spoken lines down to fragments in the video
  prompts; the film would have played as mime. Restoration (nearly verbatim
  from `the-repairman.txt`) forced re-sizing seven shots and re-costing the
  whole BOM (86 s → 107 s). Root cause: clip durations were chosen before
  the dialogue was, and compression felt like a harmless word-saving step.
- **Durations must follow speech, not the other way round.** Size
  speech-bearing shots to the words (≈2–3 spoken words/second plus pauses),
  then check the model supports those durations. Veo 3.1 Lite's 4/6/8 s
  clips cannot hold the restored lines, which is why the production runs
  seedance-2.0 (4–15 s).
- **Duration changes touch three places.** Prompt `Duration:` line,
  `video.duration` in `storyboard.json`, and the `command` field must stay
  in sync, and the BOM must be re-costed whenever they move.
- **Fix is procedural and tooling-backed, now baked into the skill:**
  a Stage 1 dialogue inventory (every source line assigned to exactly one
  shot, verbatim), verbatim `Says:` rules in `prompt-standards.md`, and a
  zero-cost read-through gate before any spend (`run_storyboard.py --play`,
  which also surfaced the need for the storyboard-discovery path fallback
  and the `--video-*` override flags in the runner).


