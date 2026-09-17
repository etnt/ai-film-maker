# Studio Redesign — Design Document

Status: draft v1, for review.
Scope: application-level redesign of the Studio UI and its supporting data
model, optimized for hobby filmmakers. This document replaces the
provenance-centric workflow with a simpler three-surface model:
**Shot pages**, an **Image Library**, and an **Assets** page.

---

## 1. Goals and non-goals

### Goals

1. **Storyboard from story text.** A skill (AI-assisted workflow) turns prose
   into a storyboard JSON document with the shots needed to form the final
   video. The storyboard JSON format stays; the authoring becomes assisted.
2. **The Studio UI is the single place** where a filmmaker interacts with the
   project: review, generate, iterate. The CLI remains for automation and
   batch runs, but nothing in the UI should require it.
3. **Front page overview** with a menu bar into all other parts (exists; kept).
4. **Shot pages** are the per-shot workspace: linked previous/next, start
   frame, optional end frame, involved assets, production mode (first frame,
   reverse frame-pair, references), video prompt editing with AI assistance,
   voices, and Foley.
5. **Image Library** replaces the Reference Library: one general page where
   any image is produced, browsed, and reused — with motion exploration and
   AI prompt re-wording built in.
6. **Assets page** for concise handling of characters (image references,
   voice) and items (image references), with the same motion and prompt
   tooling, referable from the Image Library and Shot pages.
7. **BOM page stays as is.**

### Non-goals

- No provenance tracking. We stop recording sha256 digests, sidecar JSON
  files, candidate/approval trails, and consent metadata. The app is for
  hobby filmmakers; the only "history" anyone needs is a caption and,
  optionally, the prompt that produced an image — written for humans.
- No web framework, no build step, no npm. The Studio stays a locally
  generated static deck plus a Python standard-library server.
- No multi-user, no auth beyond the existing local review token.

---

## 2. Guiding principles

1. **Five nouns, not fifteen.** A project has: a story, shots, assets
   (characters and items), images, and a bill of materials. Every screen
   maps to one of these.
2. **Generate where you use it.** Images are produced in the Image Library
   and on the Assets page; clips are produced on Shot pages. There is no
   third "workshop" area.
3. **The assistant is one keystroke away.** Any prompt field in the UI has a
   *Reword / Improve* action backed by a cheap LLM call. It suggests; the
   human applies.
4. **Destructive actions are confirm-guarded; nothing else is ceremonial.**
   No approval pipelines for first-party generations.
5. **Files stay boring.** Human-readable names (`suite-front.png`), one
   images directory, no hash soup, no sidecars.

---

## 3. Current state audit

### Kept as is

| Piece | Where | Notes |
|---|---|---|
| Storyboard JSON, shots, dialogue, audio modes | `storyboard.json` | Format unchanged in v2 (see §8 for additions) |
| Deck + local server model | `run_storyboard.py --create-deck / --review-deck`, `storyboard_review.py` | Static HTML render plus threaded local server; this split works |
| Front page (Production Path), Shot Floor, BOM | deck pages | Kept; menu bar gains two entries |
| Video generation | `generate_video.py` (frame images, reverse frame-pair, input references) | Kept |
| Image generation | `generate_image.py` (multi-reference `input_references`) | Kept |
| Managed voices (Raven), audio mixing, sound candidates | `voice_providers/`, `storyboard_audio.py`, `storyboard_sound.py`, `storyboard_media.py` | Kept |
| Motion exploration (camera moves) | `reference_motion.py` | Kept as a tool; loses its provenance plumbing |
| Review token, action job model (one job at a time, live progress) | `storyboard_review.py` | Kept |

### Deleted in v2

- Provenance sidecars (`*.png.json`, `*.mp4.json`) and sha-based filenames
  (`frame-20260916T172022Z-9803b55214da.png`).
- The versions/candidates directory split (`images/versions/…`,
  `images/candidates/…`). One `images/` tree.
- The visual-asset candidate report flow (`visual_asset_manager.py`,
  `--generate-asset-candidate`, the approval step). Generating an asset
  image writes it straight into the asset.
- `reference_usages()` hard blocks and the "9 dependencies" UI copy. In-use
  images show a non-blocking "used by shot-02, shot-05" hint instead.
- Consent metadata blocks on voices (hobby/personal use; a one-line note in
  the docs replaces the structured consent object).
- The Reference Library page itself (create/upload/remove canonical
  references, dependency lists).

---

## 4. Information model

```
Story (prose)
   |  skill: storyboard-from-text
   v
storyboard.json ------------------> final video
   |                                  ^
   | shots[]                          | mux
   |   |- start frame --------.       |
   |   |- end frame (opt.)    |       |
   |   |- video prompt <------|       |
   |   |- assets[] ---.       |       |
   |   '- dialogue    |       |       |
   v                  v       v       |
Assets page       Image Library -----'
 (characters,
  items, voices)
```

Three stores, one file:

1. **`storyboard.json`** — the whole project: `project` (title, logline,
   model defaults, assets, voices), `shots[]`. Unchanged format, extended
   (§8).
2. **`images/`** — the Image Library on disk. Every still the project owns:
   canonical looks, generated scenes, start-frame candidates, extracted
   motion frames. One flat tree, human names, optional per-image caption
   stored in the JSON.
3. **`voices/`** — voice reference audio (unchanged).

An **asset** is a named entry in `project.assets`:

- `kind: "character"` — description, one or more image references, and (for
  speaking characters) a voice configuration.
- `kind: "item"` — description and one or more image references.

Asset images *are* Image Library images, referenced by path; the Assets page
is a curated view over the library, not a second store. Any consumer (image
generation, shot bindings) refers to assets by id: `@jason`, `@kerk_gun`.

---

## 5. Application architecture

Same two-part shape as today — a **deck renderer** (static HTML) and a
**local server** (actions) — but with the page-building code extracted out of
the 200 KB `run_storyboard.py` into a `studio/` package so pages can evolve
independently of the CLI pipeline.

```
studio/
  pages/            one module per deck page (pure functions -> HTML)
    front.py  shots.py  shot.py  images.py  assets.py  settings.py  bom.py
  client.js         shared vanilla-JS helpers (action jobs, prompt widgets)
  render.py         page assembly, navigation, shared CSS
studio_server.py    HTTP server + action dispatch (thin; from
                    storyboard_review.py, minus legacy actions)
studio_actions/     one module per action family
  images.py  assets.py  clips.py  sound.py  settings.py  assist.py
studio_assist.py    LLM prompt-assistant (OpenRouter chat, cheap model)
image_library.py    validated mutations on library entries
asset_library.py    validated mutations on assets
motion.py           camera-move exploration + frame extraction
                    (trimmed from reference_motion.py; no provenance)
run_storyboard.py   CLI pipeline entry (renders, mixes, muxes; unchanged)
generate_image.py / generate_video.py        unchanged
storyboard_audio.py / storyboard_sound.py /
storyboard_media.py / voice_providers/       unchanged
```

Rules:

- Pages are pure render functions of `(storyboard, base, token)`; actions are
  validated mutations plus at most one subprocess. This already describes the
  current code — v2 just enforces it by layout.
- The server never edits HTML; it mutates JSON/media and re-renders the
  affected pages through `studio.render`.
- All generation still goes through `generate_image.py` /
  `generate_video.py` so the CLI and the UI share one code path.

### Menu bar (v2)

```
Studio | Production | Shots | Images | Assets | BOM | Settings
```

`Production` is today's front page. `Shots` is the Shot Floor grid;
individual shot pages hang off it with previous/next links. `Settings`
holds the model defaults (§6.6).

---

## 6. Page specifications

### 6.1 Front page — `index.html` (kept, small changes)

Overview: project title/logline, completion stats per stage, the production
path list with next-action buttons, and the new **Story** card: a "Storyboard
from text" action (§7.1). Menu bar per §5.

### 6.2 Shot page — `shot-NN.html` (reworked)

```
+--------------------------------------------------------------+
| <- prev shot-02   SHOT 03 - "Kerk enters"   next shot-04 ->  |
+------------------+-------------------------------------------+
| PRODUCTION       |  [start frame]  [end frame (opt)]         |
| start frame  [v] |  input mode: (o) first frame              |
| end frame    [v] |              ( ) reverse frame-pair       |
| assets   [@][@]  |  model [v] duration [v] resolution [v]    |
|                  |  [Dry run]  [Render clip]                 |
+------------------+-------------------------------------------+
| VIDEO PROMPT                                    [Improve v]  |
|  <textarea>                                                  |
+--------------------------------------------------------------+
| VOICES  line-01 Jason "..." [Generate] [Play]                |
| FOLEY  candidates [>play] [Approve]   ambience [.] gain [.]  |
| MIX     [Build mix + final]   [final video player]           |
+--------------------------------------------------------------+
```

- **Previous/next links** at the top (and `prev`/`next` keyboard arrows) —
  the shot list is linear, so navigation should be too.
- **Production panel** consolidates what is scattered today: start-frame
  picker over the Image Library, optional end frame (enables reverse
  frame-pair), involved assets with per-shot notes, input mode, and render
  controls. Choosing "reverse frame-pair" surfaces the end-frame requirement
  inline.
- **Video prompt panel** with the assistant menu (§7.2): *Improve*, *Reword
  tighter*, *Continue from previous shot*. Suggestions open in a diff-style
  preview; nothing is overwritten without an explicit Apply.
- **Voices / Foley / Mix** — carried over from today's shot page, unchanged
  in behavior, restyled into the three-panel layout.

### 6.3 Image Library — `images.html` (new; replaces Reference Library)

```
+--------------------------------------------------------------+
| IMAGES                                            [Add image] |
+--------------------------------------------------------------+
| THUMBNAIL GALLERY (click to select = the working image)       |
| [thumb] [thumb] [thumb*] [thumb] [thumb] [thumb] [thumb]      |
|  caption   caption   SELECTED    caption  caption ...         |
| working: suite-couch-front.png (16:9, used by shot-02)        |
+--------------------------------------------------------------+
| CREATE IMAGE (works on the selected image)                    |
|  mode: (o) new from text   ( ) edit selected as source        |
|  identity refs: [thumb][thumb][thumb]  (multi-select, +add)   |
|  prompt .......................................... [Reword]  |
|  model [v]  aspect [v]                  [Generate image]      |
+--------------------------------------------------------------+
| WORKING IMAGE: large preview                                  |
|  [Motion] [Extract frame] [Use as start frame] [Delete]       |
+--------------------------------------------------------------+
```

- **Thumbnail gallery first.** Every image in `images/` is a clickable
  thumbnail with its caption; clicking selects it as the *working image*
  (highlighted), shown in a large preview below. All pickers in the Studio
  — source selection, identity references, start-frame assignment — are this
  same visual thumbnail gallery, never a text dropdown, because finding an
  image is a visual task. A caption search/filter field sits above the
  gallery for larger libraries.
- **Create image panel** — operates on the working image:
  - *Mode* — "new from text" (pure text-to-image) or "edit selected" (the
    working image becomes the source/first input; edit-style request).
  - *Identity references* — a multi-select thumbnail strip over assets
    (`@jason`, `@kerk_gun`) and/or library images; click thumbnails to
    include/exclude.
  - *Prompt* with the assistant menu (§7.2), model and aspect selectors
    (defaults from Settings, §6.6).
  - Result lands in the gallery immediately (unique human-readable filename,
    e.g. `suite-couch-front.png`; collisions get `-2`, `-3`) and becomes the
    working image.
- **Motion tool** (per working image) — the camera-move presets (dolly,
  orbit, zoom) produce scratch video clips under `images/motion/<image>/…`;
  a scrubber extracts any frame back into the gallery as a new image. This
  replaces the versions/candidates machinery with a single, obvious loop:
  *image → motion → frame → image*.
- **Use as start frame / Delete** — assign the working image to a shot's
  start frame (thumbnail picker over shots), or delete it after a
  non-blocking "used by shot-02, shot-05" warning.
- **Add image** — upload existing artwork into the gallery.

### 6.4 Assets — `assets.html` (new)

```
+--------------------------------------------------------------+
| ASSETS                                          [+ Add asset] |
+--------------------------------------------------------------+
| CHARACTERS                                                   |
|  [jason]  gambler, ivory dinner jacket      voice: jason [v] |
|    images: [sheet] [turnaround]   [+generate] [+upload]      |
|  [kerk]   enforcer, gray flat-top           voice: kerk [v]  |
+--------------------------------------------------------------+
| ITEMS                                                        |
|  [kerk_gun]  forearm gun cradle    images: [design]          |
+--------------------------------------------------------------+
| ASSET DETAIL (jason)                                         |
|  description <textarea>                          [Reword]    |
|  images grid  [generate turnaround] [generate expression]    |
|  motion exploration [v]  voice: reference audio, test line   |
+--------------------------------------------------------------+
```

- **Two sections, two kinds.** Characters get a voice binding (provider +
  reference audio + settings, carried over from today's `project.voices`);
  items do not.
- **Asset image production** reuses the exact Create-image machinery with the
  asset's own images pre-selected as identity references — turnarounds,
  expressions, poses, prop details. Results are added to the asset's image
  list and the library.
- **Motion and rewording** work here exactly as in the Image Library (same
  components).
- **Referencing** — assets are referenced by `@id` from the Image Library's
  identity-reference selector and from Shot pages' asset bindings. The
  picker shows the asset's first image as a thumbnail.
- **Voice handling** — for characters: bind an existing voice, upload
  reference audio (existing 16 MB / signature validation), and fire a test
  line through the current Raven provider. The structured consent object is
  dropped (§3).

### 6.5 BOM — `bom.html` (unchanged)

### 6.6 Settings — `settings.html` (new)

```
+--------------------------------------------------------------+
| SETTINGS                                                      |
+--------------------------------------------------------------+
| MODEL DEFAULTS                                                |
|  images     [openai/gpt-image-2        ] (text or preset [v]) |
|  video      [minimax/hailuo-3          ]                      |
|  assistant  [z-ai/glm-5.3-flash        ]                      |
+--------------------------------------------------------------+
| These defaults pre-fill the model selectors on the Image      |
| Library, Assets, and Shot pages, and are used by the CLI when |
| the project does not override them. Per-call overrides remain |
| available everywhere; nothing here can change past renders.   |
+--------------------------------------------------------------+
```

- **Model defaults** for image generation, video generation, and the
  assistant, stored in `project.models` (§8) so they live with the project.
  Free-text slugs with a preset dropdown of known-good OpenRouter models.
- The OpenRouter API key stays in the environment (`OPENROUTER_API_KEY`) —
  never stored in the storyboard or shown in the UI.
- Later additions (voice provider defaults, style card, scratch-clip
  retention) have a home here.

---

## 7. Skills

A *skill* is an AI-assisted workflow exposed in the UI (and, where useful, as
a CLI flag). All skills run through one helper, `studio_assist.py`, which
calls an OpenRouter chat model — default `z-ai/glm-5.3-flash`, configurable
on the Settings page and per project via `project.models.assist` — and
returns plain-text suggestions.

### 7.1 Storyboard from text

Input: pasted prose (a scene, a chapter, a beat sheet). The assistant drafts
a shot list — id, title, synopsis, dialogue lines with speaker, camera
intent, and suggested duration — rendered as an editable review list. The
filmmaker edits inline and applies; applying writes `shots[]` into
`storyboard.json` (new shots only; existing shots are never silently
rewritten).

The prose is stored as `project.story` so the draft can be regenerated. The
existing `.cline/storyboard-film` skill remains the power-user path for
full-project scaffolding; the in-app skill covers incremental "add scenes
from text".

### 7.2 Prompt re-wording (cross-cutting)

One component, three hosts: the Shot page's video prompt, the Image
Library's image prompt, and asset descriptions. Fixed menu:

| Action | Behavior |
|---|---|
| Improve | Tighten and strengthen for the target model; keep intent |
| Reword tighter | Cut ~30% while keeping all concrete details |
| Continue from previous shot | (Shot page) adjust continuity of position, lighting, wardrobe from the previous shot's prompt |
| Expand details | (Images) add texture/lighting/lens detail in the project's style |

Context given to the model: project title/logline, the involved asset
descriptions, and (for shots) the neighboring shots' prompts. Suggestions are
shown in a preview panel with Apply/Discard; the original textarea is never
mutated automatically. Cost note: these are short chat calls on a cheap
model — fractions of a cent.

---

## 8. Storyboard JSON v2 changes

Additive; a migrator converts v1 projects in place (with a backup copy).

```jsonc
"project": {
  "title": "...", "logline": "...",
  "story": "optional prose the storyboard was drafted from",
  "models": { "image": "openai/gpt-image-2",
               "video": "minimax/hailuo-3",
               "assist": "z-ai/glm-5.3-flash" },
  "assets": {
    "jason": {
      "kind": "character",
      "description": "Lean athletic man in his early 30s…",
      "images": ["images/jason-sheet.png", "images/jason-turnaround.png"],
      "voice": { "provider": "pocket_tts_raven",
                  "reference_audio": "voices/jason.wav",
                  "settings": { } }
    },
    "kerk_gun": {
      "kind": "item",
      "description": "Long cylindrical forearm handgun…",
      "images": ["images/kerk-gun-design.png"]
    }
  },
  "images": {
    "suite-couch-front": {
      "file": "images/suite-couch-front.png",
      "aspect_ratio": "16:9",
      "caption": "Suite from the front, couch facing camera"
    }
  }
}
```

- **`project.images`** replaces `project.reference_images`. A library entry
  is a file path plus caption — no model/consent/role bookkeeping. The
  prompt that produced an image may be kept as a caption note; nothing
  enforces it.
- **`project.voices` merges into `project.assets.<id>.voice`** — a voice is
  a property of a character, not a parallel registry.
- **Asset bindings on shots stay**: `start_image.assets: [{asset,
  visibility, shot_notes}]` — this is the mechanism that worked well for the
  gun-on-forearm continuity, and it is how "involved assets" are declared on
  the Shot page.
- **`project.reference_images` is removed** after migration; the migrator
  maps each old reference to either a library entry or an asset image.

---

## 9. Implementation phases

Each phase ships a usable studio; no big-bang cutover.

1. **Phase 0 — Extract pages (no behavior change).** Move deck page builders
   out of `run_storyboard.py` into `studio/pages/`, and server actions into
   `studio_actions/`. Existing tests keep passing; this only enables the
   rest.
2. **Phase 1 — Image Library + Settings.** New `images.html` built around
   the visual thumbnail gallery (working-image selection, thumbnail-based
   identity-reference picking), the Create-image panel (prompt + reword),
   motion tool, frame extraction, uploads, and human-readable filenames.
   New `settings.html` with the model defaults (`project.models`). The old
   Reference Library page stays read-only behind the menu until Phase 4.
3. **Phase 2 — Assets.** Asset model v2 (`kind`, `images`, `voice`),
   `assets.html` with asset detail, voice binding/test, asset image
   production, `@id` referencing in the image and shot pickers. Migrator:
   `project.voices` → character voices; visual-asset definitions → assets.
4. **Phase 3 — Shot page upgrade.** Previous/next navigation, consolidated
   Production panel (start/end frame, input mode, model controls), prompt
   assistant on the video prompt.
5. **Phase 4 — Story skill + cutover.** Storyboard-from-text on the front
   page; remove the Reference Library page, provenance sidecars,
   versions/candidates directories, the candidate-approval flow, and
   `visual_asset_manager.py`; finalize the migrator and delete legacy
   actions.

---

## 10. Open questions

1. **Image library layout** — flat `images/` vs `images/<asset>/` subtrees
   for asset images. Flat with captions is simpler; subfolders scale better
   for long-running projects. Default proposal: flat, with asset membership
   tracked in `project.assets[].images`.
2. **Motion clip retention** — camera-move clips are scratch. Keep the last
   N per image, or all, with a per-image "clear scratch" button?
3. ~~**Assist model default**~~ — **Resolved:** `z-ai/glm-5.3-flash`,
   settable on the Settings page (§6.6).
4. **Reverse frame-pair ergonomics** — should the end frame be pickable from
   the *next* shot's start frame in one click (continuation pairs)? Likely
   yes; small addition to the Production panel.
5. **Project-level style card** — a short global style paragraph (film
   stock, palette, lens) prepended to every image/video prompt by the
   assistant. Cheap and high-leverage; needs a home on the front page.

---

## 11. Summary of what changes for the user

| Today | v2 |
|---|---|
| Reference Library + canonical refs + versions + candidates | One Image Library: visual thumbnail gallery, generate, edit, motion, extract, upload |
| Reference dependencies and provenance everywhere | Captions and "used by" hints; no sidecars, no hash names |
| Voices in a separate registry; asset candidates + approval | Characters own their voice; asset images save directly |
| Shot page with scattered controls | Prev/next navigation, one Production panel, prompt assistant |
| CLI-only storyboard authoring | Story-to-storyboard skill on the front page |
| Models hard-coded per feature | Settings page with project-level model defaults |





