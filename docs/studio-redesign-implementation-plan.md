# Studio Redesign Implementation Plan

## Status

**Phase 0 implemented. Phase 1 implemented.** `images.html` and
`settings.html` are live; `project.images` and `project.models` are in the
schema; the v1 -> v2 migrator (`migrate_project.py`, automatic with backup)
has run on `Deathworld`; the Image Library page provides the thumbnail
gallery, create/upload/delete, motion exploration, frame extraction, and
use-as-start-frame, with all actions flowing through
`studio_actions/images.py` + `studio_actions/settings.py` behind the
registry. `Deathworld/storyboard.json` was migrated in place (with
`storyboard.v1.json` backup) during verification. Page builders live in `studio/pages/*`, shared
helpers in `studio/shared.py`, deck assembly in `studio/render.py`
(`render_deck`), and the action registry seam in
`studio_actions/registry.py`; `run_storyboard.py` re-exports everything
through import shims. Deck output verified byte-identical for the
`The-Repairman` project and the full test suite (186 tests) passes.
Deviations from the original Phase 0 scope: the shared client JavaScript
stays inline in the moved pages (externalizing it into `studio/client/…`
would change deck output; it is deferred to Phase 1 where the pages are
rewritten anyway), and the action registry currently carries the action
constants only — the per-family validate/execute handler split happens
incrementally in Phases 1-3 as each action family is rewritten.

This plan implements `docs/studio-redesign-design.md` and should
be read together with it. Phases 0-4 are sequenced so that every phase ends
with a fully working Studio; no phase requires another to be usable.

## Problem

The Studio UI has accumulated surfaces around a provenance-centric data
model: canonical references, versions, candidates, sidecars, and dependency
guards. Image production is spread across the Reference Library and an asset
candidate flow, shot controls are scattered, prompts have no assistance, and
voices live in a registry disconnected from the characters they belong to.
For hobby filmmakers this is ceremony without payoff: the concepts outnumber
the work.

## End Goal

The Studio described in the design document: a front page with a
story-to-storyboard skill, Shot pages with previous/next navigation and one
consolidated production panel, an Image Library built on a visual thumbnail
gallery, an Assets page for characters (images + voice) and items, a
Settings page with model defaults (`openai/gpt-image-2` images,
`minimax/hailuo-3` video, `z-ai/glm-5.3-flash` assistant), and the BOM page
unchanged. Provenance machinery is deleted; `storyboard.json` moves to the
v2 schema via an in-place migrator with a backup.

## Design Principles (from the design document, restated as rules)

1. Pages are pure render functions of `(storyboard, base, token)`; actions
   are validated mutations plus at most one subprocess.
2. All generation goes through `generate_image.py` / `generate_video.py`.
3. Every image picker in the UI is a thumbnail gallery, never a text
   dropdown.
4. Suggestions are never auto-applied; destructive actions are
   confirm-guarded.
5. Human-readable filenames; one `images/` tree; no sidecars.
6. Standard library only; no build step.

## Target Architecture

```
studio/
  __init__.py
  render.py            page assembly, menu bar, shared CSS
  pages/               front.py shots.py shot.py images.py assets.py
                       settings.py bom.py
  client/
    studio.js          action-job polling, confirm guards, apply widgets
    gallery.js         thumbnail gallery / multi-select components
studio_server.py       HTTP server, auth, job runner (from
                       storyboard_review.py; thin dispatch)
studio_actions/
  registry.py          ACTION_HANDLERS: name -> (validate, execute)
  images.py  assets.py  clips.py  sound.py  settings.py  assist.py  story.py
studio_assist.py       OpenRouter chat client for skills
image_library.py       project.images mutations + used-by scan
asset_library.py       project.assets mutations (kind/images/voice)
motion.py              camera-move presets + frame extraction
migrate_project.py     v1 -> v2 storyboard migrator (backup + idempotent)
run_storyboard.py      CLI pipeline (shrinks to CLI + pipeline calls)
generate_image.py / generate_video.py           unchanged
storyboard_audio.py / storyboard_sound.py /
storyboard_media.py / voice_providers/          unchanged
```

`storyboard_review.py` remains as an import shim during Phase 0 and is
deleted in Phase 4.

## Sequencing

```
Phase 0 (extract) ──► Phase 1 (images + settings) ──► Phase 3 (shot page)
        │                                                    ▲
        └──────────────► Phase 2 (assets) ───────────────────┘
                                     └──► Phase 4 (story + cutover)
```

Phase 1 and Phase 2 can proceed in either order after Phase 0; Phase 3
depends on the thumbnail-gallery component from Phase 1; Phase 4 last.

---

## Phase 0 — Extract pages and actions (mechanical, no behavior change)

Goal: make the redesign possible without a 200 KB monolith. No UI changes,
no schema changes, all existing tests pass unchanged.

Work items:

1. `studio/render.py` — move `deck_asset_url`, `_studio_navigation`,
   shared CSS blocks, and the page-assembly wrapper. Expose
   `render_deck(storyboard, base, deck_dir, selected, review_token)` with
   the same signature `create_deck` has today.
2. `studio/pages/` — move each page builder verbatim:
   `front.py` (`create_studio_index`), `shots.py` (Shot Floor variant),
   `shot.py` (`create_deck` shot pages + `deck_review_script`),
   `references.py` (`create_reference_library_page` +
   `_studio_reference_gallery`), `bom.py`. No edits beyond imports and the
   `{{`/`}}` f-string conventions they already use.
3. `studio/client/` — extract the duplicated inline JavaScript (action-job
   polling, confirm guards) into `studio.js`, served from the deck dir by
   the renderer as a static asset; pages reference it with `<script src>`.
4. `studio_actions/registry.py` — extract the validation + execution pairs
   from `storyboard_review.py`'s `start_action`/`_run_action` into handler
   modules with a uniform interface:
   `validate(ctx, payload) -> plan` and `execute(ctx, job, plan) -> (status,
   output)`, where `ctx` carries `base`, `storyboard_path`, `deck_dir`,
   `api_key`, `render_deck`, and the locks. `start_action` becomes dispatch.
5. Import shims: `run_storyboard.py` re-exports the moved names so existing
   tests (`tests.test_run_storyboard_dialogue`,
   `tests.test_storyboard_visual_assets`) keep importing from it.
   `storyboard_review.py` keeps its public `serve_review_deck`.

Tests: run the full existing suite unmodified; add
`tests/test_studio_render.py` — renders every deck page for a fixture
storyboard and asserts the structural markers each page must contain
(navigation links, page titles, action buttons).

Exit criteria: `python3 -m unittest discover tests` green; deck output for
`Deathworld` byte-equivalent modulo whitespace; no page logic left in
`run_storyboard.py`.

---

## Phase 1 — Image Library + Settings

Goal: ship `images.html` and `settings.html`; introduce `project.images` and
`project.models`; make the thumbnail gallery the Studio's picker primitive.

Work items:

1. **Migrator** (`migrate_project.py`): v1 → v2, in place, with
   `storyboard.v1.json` backup; idempotent (a `project.schema_version: 2`
   marker short-circuits it). Maps `project.reference_images` →
   `project.images` entries (id = reference id, file, aspect, caption from
   prompt-file first line), keeps `project.reference_images` until Phase 4
   for CLI compatibility. Invoked explicitly (`python3 migrate_project.py
   --storyboard …`) and automatically (with backup) at deck render/server
   start when v1 is detected.
2. **`image_library.py`** — validated mutations: `add_entry` (unique
   human-readable id; collision → `-2`, `-3`), `register_upload` (existing
   16 MB / signature checks), `record_generation`, `delete_entry` (with
   `used_by` scan over shots' start/end images and asset image lists),
   `used_by(storyboard, file)`.
3. **Settings** — `studio/pages/settings.py` renders `settings.html` from
   `project.models` (defaults: image `openai/gpt-image-2`, video
   `minimax/hailuo-3`, assist `z-ai/glm-5.3-flash`);
   `studio_actions/settings.py` implements `update-settings` (slug
   validation, atomic write, deck re-render). Model selectors on all pages
   default from `project.models`.
4. **`images.html`** (`studio/pages/images.py`) — thumbnail gallery
   (`gallery.js`: click-to-select working image, multi-select strip for
   identity references, caption filter), Create-image panel (mode radio,
   prompt + reword slot, model/aspect defaults), large working-image
   preview, per-image actions. Working image is a URL parameter
   (`images.html?image=<id>`) so it survives reloads.
5. **Actions** (`studio_actions/images.py`): `create-image` (text-to-image
   or edit; source + identity refs resolved to files; runs
   `generate_image.py`; records the entry with caption), `upload-image`,
   `delete-image`, `generate-motion` (port of `generate-reference-motion`;
   scratch clips under `images/motion/<id>/`), `extract-motion-frame`
   (saves into the library as a new entry), `clear-motion-scratch`.
   `motion.py` holds the preset prompts and command builders, ported from
   `reference_motion.py` with provenance removed.
6. **Menu bar** switches `Reference Library` → `Images` + `Settings`; the
   old `references.html` stays reachable read-only until Phase 4.

Tests: `tests/test_image_library.py` (naming collisions, used-by scan,
upload validation, delete warnings), `tests/test_migrate_project.py`
(Deathworld fixture golden test, idempotency, backup creation),
`tests/test_studio_images_actions.py` (endpoint tests through the server
harness: create/upload/delete/motion/extract, auth, payload validation),
page render tests.

Exit criteria: a filmmaker can produce, browse, edit, motion-explore, and
extract images entirely from `images.html`; Settings page persists model
defaults that pre-fill every generation form; migrator round-trips
`Deathworld` losslessly.

---

## Phase 2 — Assets

Goal: ship `assets.html`; merge voices into characters; make assets the
referable identity primitive (`@id`) across the Studio.

Work items:

1. **Asset contract v2** — `project.assets.<id>`: `{kind: "character"|"item",
   description, images: [<library file paths>], voice?}`. `asset_library.py`
   mutations: `create_asset` (id validation, kind), `update_asset`
   (description reword-safe), `attach_image` / `detach_image`,
   `bind_voice` / `unbind_voice`, `delete_asset` (warns when bound by
   shots; never blocks).
2. **Migrator extension** — `project.voices` → matching character's `voice`
   (provider + reference audio + settings; the consent object is dropped);
   visual-asset definitions (`storyboard-visual-assets` style) → items with
   their reference images attached; old canonical references that an asset
   referenced (e.g. `kerk_gun_sheet`) become asset images. Shots'
   `start_image.assets` bindings keep their `asset` ids (unchanged format).
3. **`assets.html`** (`studio/pages/assets.py`) — Characters / Items
   sections with thumbnail rows, asset detail panel (description +
   Reword slot, image grid, voice binding), and the shared Create-image
   panel pre-scoped to the asset (its own images pre-selected as identity
   references).
4. **Voice handling** (`studio_actions/assets.py`) — `bind-voice` (upload
   reference audio with existing size/signature validation),
   `test-voice` (one Raven synthesis through `voice_providers`, result
   playable inline), `generate-asset-image` (delegates to the same code
   path as `create-image`, records into `project.images` and the asset's
   image list).
5. **`@id` referencing** — `gallery.js` pickers list assets (thumbnail =
   first image) alongside library images; resolution to concrete file
   paths happens at generation time via `asset_library.resolve_refs`
   (first image of the asset, or an explicitly chosen one).
6. Shot-page asset **bindings editing** stays as is in this phase; the
   bindings UI itself moves to the Shot Floor in Phase 3.
7. **Status (implemented):** `asset_library.py` mutations, the migrator
   extension (voices → characters, legacy assets → v2 items/characters,
   idempotent self-heal for stale v2 projects), `studio_actions/assets.py`
   (all 10 actions through the payload gate), `assets.html`
   (`studio/pages/assets.py`, nav link added), and `@id` refs in the Image
   Library identity strip + `create-image` resolution. Legacy
   `project.characters` / `project.voices` / per-asset legacy fields are
   retained for the read-only legacy panels until the Phase 4 cutover.
   Tests: `tests/test_asset_library.py`, `tests/test_studio_assets.py`.
   Remaining: live review-server smoke pass on a real project.
   picker upgrade lands in Phase 3.

Tests: `tests/test_asset_library.py` (mutations, resolve_refs, delete
warnings), migrator extension tests (voices merge, consent dropped, visual
assets → items), `tests/test_studio_assets_actions.py` (create/bind/test/
generate endpoints), render tests for `assets.html`.

Exit criteria: characters and items are manageable end-to-end from
`assets.html`; a character's voice can be bound and auditioned; asset
images generated on the page appear in the Image Library and are usable as
identity references everywhere.

---

## Phase 3 — Shot page upgrade

Goal: turn `shot-NN.html` into the consolidated per-shot workspace.

Work items:

1. **Previous/next navigation** — `studio/pages/shot.py` renders prev/next
   links from shot order (plus `ArrowLeft`/`ArrowRight` handlers in
   `studio.js`); the Shot Floor grid links unchanged.
2. **Production panel** — consolidated section: start-frame thumbnail
   picker (Image Library), optional end-frame picker (enables
   `reverse_frame_pair`; inline hint when missing), input-mode radio
   (first frame / reverse frame-pair), model/duration/resolution selects
   defaulted from `project.models` and validated against
   `VIDEO_RENDER_PROFILES`, involved-assets picker (thumbnail per asset
   with per-shot notes), and the existing Dry run / Render clip actions.
3. **Prompt assistant** — `studio_assist.py`: OpenRouter chat client
   (model from `project.models.assist`, timeouts, structured error
   surfacing into the action panel) and `studio_actions/assist.py` with
   `suggest-prompt` (host: `video`|`image`|`asset-description`; menu:
   improve / reword tighter / continue from previous shot / expand
   details). Context: title, logline, involved asset descriptions,
   neighboring shot prompts. The suggestion returns to a preview panel;
   Apply fills the textarea; saving goes through the existing
   `update-video-prompt` action. Assistant calls are cheap and synchronous
   (no job machinery needed); a 30 s timeout with retry.
4. **Panel consolidation** — Voices / Foley / Mix sections restyled into
   the three-panel layout; no behavior changes.

Tests: render tests (prev/next links, production panel markers),
`tests/test_studio_assist.py` (client against a mocked OpenRouter, prompt
context assembly, timeout handling), action endpoint tests for
`suggest-prompt`, existing shot-page action tests keep passing.

Exit criteria: a shot can be produced start-to-finish from its page without
touching another page; prompt suggestions apply only on explicit Apply.

---

## Phase 4 — Story skill + cutover

Goal: ship the story-to-storyboard skill on the front page and delete every
provenance-era leftover.

Work items:

1. **Story card** (`studio/pages/front.py`) — paste prose into
   `project.story`; `studio_actions/story.py` implements `draft-storyboard`
   (assist model drafts a shot list as JSON: id, title, synopsis, dialogue
   with speaker, camera intent, duration) and `apply-storyboard-shots`
   (append-only: validates ids do not collide, writes new shots, re-renders
   the deck). The draft renders as an editable review list with per-shot
   include/exclude checkboxes.
2. **Deletions** —
   - `references.html` page, `studio/pages/references.py`, and the menu
     entry;
   - legacy actions: `create-reference-image`, `add-reference-image`,
     `remove-reference-image`, `generate-reference-motion`,
     `save-reference-frame` (replaced by the Phase 1 image/motion actions);
   - `reference_library.py`, `reference_motion.py` (superseded by
     `motion.py`), `visual_asset_manager.py`, the candidate-approval
     actions, and `CANDIDATE_REPORT_SCHEMA_VERSION`;
   - `project.reference_images` from migrated projects (final migrator
     step) and the v1 read-compatibility shims;
   - `storyboard_review.py` (folded into `studio_server.py`).
3. **Cleanup sweeps** — remove sidecar-writing code paths, sha-based
   filename generation, `reference_usages()` blockers, and the consent
   schema; move the "personal-use voices" note into the README.
4. **Docs** — README section for the v2 Studio; deprecation notes for the
   removed CLI flags (`--generate-asset-candidate`, `--asset-reference`,
   `--reference-id`); this plan marked implemented.

Tests: story skill tests (draft context, apply append-only validation,
collision rejection), deletions verified by import tests (removed modules
no longer importable), full-suite green, migrator final-form tests.

Exit criteria: the deck contains exactly the six v2 pages; no module
deleted in this phase is referenced anywhere; `Deathworld` and
`The-Repairman` run migrated end-to-end (render → images → assets → shots →
BOM) without the legacy code present.

---

## Test Strategy

- **Unit**: every mutation module (`image_library`, `asset_library`,
  `motion`, `migrate_project`, `studio_assist`) gets table-driven unit tests
  including invalid-input rejection, following
  `tests/test_reference_motion.py` patterns.
- **Render**: `tests/test_studio_render.py` renders all pages for a fixture
  storyboard and asserts structural markers; updated per phase.
- **HTTP actions**: reuse the `StoryboardReviewServer` harness style from
  `tests/test_storyboard_review.py` (server on port 0, mocked subprocess
  `Popen`, `completed` event) for every new action: auth, payload schema,
  validation errors, success path, deck re-render.
- **Migrator**: golden test on a copy of `Deathworld/storyboard.json`;
  idempotency (run twice, second is a no-op); backup file created; v1 CLI
  compatibility window verified.
- **Manual smoke checklist per phase** (documented in the phase PR):
  restart server, walk the changed pages, one real generation of each kind
  (paid) before merge.

## Acceptance Criteria

- [x] Phase 0: full suite green with page/action code moved; no behavior
      change; deck output equivalent.
- [x] Phase 1: `images.html` + `settings.html` shipped; thumbnail gallery
      is the only image picker; `project.images`/`project.models` live;
      migrator round-trips Deathworld (The-Repairman migrates on next deck
      render).
- [x] Phase 2: `assets.html` shipped; voices merged into characters;
      `@id` references resolvable in image generation.
- [ ] Phase 3: shot page has prev/next, one Production panel, and working
      prompt assistant (Apply-only).
- [ ] Phase 4: story skill ships; all listed legacy modules/actions/pages
      deleted; migrator removes `reference_images`; docs updated.
- [ ] Every phase: `python3 -m unittest discover tests` green; both example
      projects smoke-tested through the review server.

## Risks and Mitigations

| Risk | Mitigation |
|---|---|
| Phase 0 refactor regressions in a 200 KB file | Pure move, no edits; existing suite must pass unmodified before any v2 work |
| Migrator data loss | Automatic `storyboard.v1.json` backup; idempotency marker; golden tests on real projects |
| Thumbnail gallery JS complexity | Single shared `gallery.js` component with unit-tested render helpers; no framework, no build step |
| Assistant cost/quality | Fixed short prompts, cheap default model, 30 s timeout; suggestions Apply-only so bad output costs seconds |
| Long compatibility window (v1 + v2 pages) | Explicit: legacy pages read-only from Phase 1, deleted in Phase 4; migrator keeps both worlds coherent |
| ffmpeg/process environment regressions | Keep the `-nostdin` / `stdin=DEVNULL` hardening in every ported command; process-state test added in Phase 1 |

## Non-goals

Unchanged from the design document: no provenance tracking, no web
framework or build step, no multi-user/auth beyond the local review token,
no CLI removal (the pipeline remains fully scriptable).



