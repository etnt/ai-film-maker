# Storyboard Visual Assets Implementation Plan

## Status

In progress. Phase 1 and the expanded Phase 3 Studio asset manager are
implemented. The Deathworld production proof in Phase 2 is configured, while
creative approval and further start-image work are deferred.

## Problem

The pipeline already supports named `project.reference_images` and per-shot
`start_image.references`. This can preserve broad character and set identity,
but it does not model the referenced subject as an asset with one canonical
description, fixed design constraints, ownership, or attachment rules.

For Kerk's gun, every applicable shot currently repeats prose describing a
"heavy pitted-muzzle handgun strapped inside his left forearm." The gun is also
part of Kerk's full-body character reference rather than a dedicated reference.
This leaves several continuity failures likely:

- the gun changes silhouette, scale, materials, or markings between shots;
- the model moves it to the right arm, duplicates it, or treats it as handheld;
- updates to the design require editing many prompts and reference roles;
- image generation and image-to-video receive different continuity language;
- there is no structured inventory showing which shots require the asset.

## End Goal

A storyboard author declares a visual asset once, binds it to relevant shots,
and lets the runner consistently:

1. Resolve the asset's canonical reference images.
2. Add its identity and continuity constraints to the start-image prompt.
3. Add its motion and persistence constraints to the video prompt.
4. Validate missing assets, references, paths, and contradictory bindings before
   any paid API call.
5. Show asset usage and reference readiness in dry runs and the review deck.

This is an asset-conditioning workflow, not a claim that a provider will
guarantee exact geometry. Human review remains the production gate.

## Design Principles

- **Provider-independent contract:** storyboard assets describe creative intent;
  provider adapters decide how to submit reference images and text constraints.
- **Reuse the existing primitive:** `reference_images` remains responsible for
  generating or locating canonical images. Assets group those references and
  attach semantic constraints to them.
- **One source of truth:** identity text and invariants live on the asset, not in
  every shot's role string or prompt file.
- **Explicit shot binding:** an asset is injected only where the shot declares
  it. Character ownership alone does not silently add it to all shots.
- **Backward compatibility:** existing `start_image.references` continue to work
  and may be used beside assets.
- **Fail before billing:** structural and local-file validation runs before image
  or video submission.

## Storyboard Contract

Add an optional `project.assets` map. Asset IDs are stable keys within the
project. The initial schema supports `character`, `character_prop`, `wardrobe`,
`location`, `vehicle`, and `object` types.

```json
{
  "project": {
    "reference_images": {
      "kerk_gun_sheet": {
        "prompt_file": "Deathworld/prompts/ref-kerk-gun.txt",
        "output_file": "Deathworld/images/ref-kerk-gun.png",
        "model": "openai/gpt-image-2",
        "aspect_ratio": "3:4",
        "input_images": [
          {
            "ref": "kerk",
            "role": "Preserve Kerk's anatomy, tunic, and left-arm proportions."
          }
        ]
      }
    },
    "assets": {
      "kerk_left_arm_gun": {
        "type": "character_prop",
        "name": "Kerk's left-forearm gun",
        "description": "A heavy, ugly compact handgun with a broad pitted muzzle and dark worn gunmetal finish.",
        "owner": "kerk_pyrrus",
        "attachment": {
          "body_part": "left_forearm",
          "placement": "inside",
          "persistent": true
        },
        "references": [
          {
            "ref": "kerk_gun_sheet",
            "role": "Canonical design, proportions, finish, wear, holster, straps, and left-forearm attachment."
          }
        ],
        "constraints": [
          "Keep the exact silhouette, proportions, pitted muzzle, dark worn gunmetal finish, holster, and strap layout.",
          "Keep it attached to the inside of Kerk's anatomical left forearm between wrist and elbow.",
          "Do not mirror, duplicate, simplify, remove, or redesign it."
        ],
        "motion_constraints": [
          "Keep the gun and holster rigidly attached to the left forearm unless the shot explicitly depicts drawing it.",
          "Do not morph its geometry, finish, attachment points, or handedness during motion."
        ]
      }
    }
  }
}
```

Bind assets under `start_image.assets`, next to the existing `references` list:

```json
{
  "id": "shot-03",
  "start_image": {
    "prompt_file": "Deathworld/prompts/shot-03-image.txt",
    "output_file": "Deathworld/images/shot-03.png",
    "references": [
      { "ref": "jason", "role": "Canonical Jason identity." },
      { "ref": "kerk", "role": "Canonical Kerk identity and wardrobe." },
      { "ref": "suite", "role": "Canonical suite geometry and materials." }
    ],
    "assets": [
      {
        "asset": "kerk_left_arm_gun",
        "visibility": "featured",
        "shot_notes": "Kerk looks down at the holstered gun; the muzzle and both straps must be readable."
      }
    ]
  }
}
```

Each shot asset binding contains:

- `asset`: required key into `project.assets`.
- `visibility`: optional `featured`, `visible`, `partial`, or `occluded` value;
  default `visible`.
- `shot_notes`: optional shot-specific composition or action text. It may refine
  presentation but must not override canonical constraints.
- `state`: optional named state for assets that legitimately change, deferred
  until Phase 4.

Asset references accept the same `{"ref": ...}` and `{"image": ...}` forms as
existing shot references. The runner resolves direct images and generated
anchors through one shared path.

## Prompt Composition

Start-image generation should build the final prompt in this stable order:

1. Literal shot prompt file content.
2. Existing per-shot reference-role block.
3. `ASSET CONTINUITY (binding)` block, in shot binding order.

For each asset, the block includes its ID, name, description, ownership and
attachment sentence, canonical constraints, visibility, and shot notes. Asset
reference roles are included beside the corresponding input image. Duplicate
resolved image paths are submitted once while retaining all applicable roles.

Video generation receives the same asset identity block plus
`motion_constraints`. The video provider still receives the approved start
image as its primary visual source; the text block prevents the current still
and motion prompts from drifting apart. The first implementation does not add
extra reference images to video APIs because current model support is uneven.

Anatomical language must be explicit: "Kerk's anatomical left" is independent
of which side of the frame the arm occupies.

## Validation Contract

Add visual storyboard validation that runs before reference generation and shot
rendering. It must reject:

- a non-object `project.assets` value or invalid asset ID;
- unknown asset fields or unsupported `type` values;
- empty `name`, `description`, constraint, or motion-constraint strings;
- a non-array `references`, `constraints`, or `motion_constraints` value;
- unknown `ref` keys and reference entries lacking both `ref` and `image`;
- unsafe direct-image paths outside the storyboard base;
- bindings to unknown assets or duplicate bindings within one shot;
- unsupported `visibility` values;
- attachment objects without a non-empty `body_part`;
- contradictory shot notes only when represented structurally, such as a future
  state that changes a persistent attachment without an allowed transition.

Missing generated anchor files are not a schema error when the run will generate
references. They are an actionable error for `--images-only` reuse paths that
require existing references. `--dry-run` reports readiness without making paid
calls.

## Runtime Architecture

```mermaid
flowchart LR
    A[project.reference_images] --> B[Reference anchor generation]
    C[project.assets] --> D[Asset validator and resolver]
    E[shot.start_image.assets] --> D
    B --> D
    D --> F[Deduplicated image references]
    D --> G[Still continuity block]
    D --> H[Motion continuity block]
    I[Shot image prompt] --> J[Image request]
    F --> J
    G --> J
    J --> K[Approved start image]
    K --> L[Video request]
    M[Shot video prompt] --> L
    H --> L
```

Introduce small pure helpers in `run_storyboard.py`:

- `validate_visual_assets(storyboard, base)` returns structured issues or raises
  before generation.
- `resolve_asset_bindings(shot, assets, reference_images, base)` returns
  deduplicated API references plus still and motion prompt blocks.
- `merge_input_references(...)` preserves first-use order and combines roles for
  the same resolved image.
- `compose_video_prompt(...)` appends asset constraints before invoking
  `generate_video.py`.

Keep the root runner and `.cline/skills/storyboard-film/templates` runner
byte-identical after each implementation phase, matching the repository's
existing template policy.

## Review Deck

The shot page should show a compact **Visual assets** section containing:

- asset name and type;
- required visibility and shot notes;
- thumbnails for resolved references;
- readiness states: ready, anchor not generated, or invalid;
- the canonical constraints used for that render.

Phase 1 is read-only. Later, a dedicated action may regenerate a reference
anchor, but normal shot rendering must never silently replace an approved asset
reference. Asset approval and versioning should be added before allowing that
workflow from the deck.

## Deathworld Proof

Create a dedicated gun sheet that prioritizes inspectability over cinematic
composition:

- isolated left-forearm close-up;
- side and three-quarter views;
- one readable silhouette and fixed scale relative to Kerk's wrist and elbow;
- clear pitted muzzle, finish, holster geometry, and strap attachment points;
- no alternate designs on the same sheet that could be interpreted as choices.

Then migrate all shots where Kerk or the gun is visible to
`kerk_left_arm_gun`. Keep `kerk` as the character identity reference, but remove
gun design details from repeated per-shot Kerk role strings after the asset is
bound. Shot prompts may retain action-specific facts such as drawing, aiming,
or reholstering; canonical appearance text moves to the asset.

The first evaluation set should include:

- shot 03: holstered gun featured and explicitly discussed;
- shot 05: gun drawn and aimed, testing allowed articulation;
- shot 06: reholstering, testing attachment recovery;
- one medium or wide dialogue shot where the gun is merely visible;
- one shot where the left forearm is naturally occluded, ensuring the prompt
  does not force anatomically impossible visibility.

## Implementation Phases

### Phase 1: Contract, Resolver, and Tests

1. Add pure validation and resolution helpers to `run_storyboard.py`.
2. Merge asset references with existing shot references and deduplicate by
   canonical resolved path.
3. Append deterministic still and motion continuity blocks.
4. Add asset counts and validation results to `--dry-run`.
5. Mirror the runner into the storyboard-film template.

Tests cover valid resolution, unknown assets and references, unsafe paths,
duplicate bindings, stable prompt order, direct-image references, path
deduplication, and coexistence with legacy `start_image.references`.

### Phase 2: Deathworld Gun Asset

1. Author `ref-kerk-gun.txt` and register `kerk_gun_sheet`.
2. Generate and human-approve the canonical reference sheet.
3. Register `kerk_left_arm_gun` under `project.assets`.
4. Bind the asset to the evaluation shots and remove duplicated role prose.
5. Regenerate only the selected start images, then inspect before video spend.

The approved image is a creative artifact and should not be automatically
accepted merely because generation succeeded.

### Phase 3: Review Deck and Documentation

1. Render asset bindings, thumbnails, constraints, and readiness on shot pages.
2. Summarize asset coverage and missing anchors on the Studio page.
3. In served Studio mode, generate isolated reference candidates with immutable
  checksum reports; never write generation output directly to a canonical anchor.
4. Require reviewer-attributed approval to promote a candidate, preserve the
  previous canonical image, and write provenance metadata.
5. Allow constrained edits to existing asset metadata, constraints, and shot
  bindings, validating a deep copy before atomically updating the storyboard.
6. Keep static decks read-only and keep filesystem targets server-owned.
7. Document the contract and authoring workflow in `README.md`.
8. Update the storyboard-film skill/template guidance so new storyboards declare
   recurring, identity-sensitive props as assets.

### Phase 4: States, Versions, and Provider Capabilities

Add only after the fixed-asset workflow is proven:

- named states such as `holstered`, `drawn`, and `damaged` with allowed
  transitions and state-specific references;
- named, author-controlled asset versions beyond the automatic previous-anchor
  backup and approval provenance introduced in Phase 3;
- provider capability mapping for APIs that support native asset IDs, multiple
  image roles, masks, or reference weights;
- optional masked correction/inpainting for failed continuity checks;
- automated visual similarity signals as review aids, never silent approval.

## Test Strategy

Unit tests should avoid network calls and assert exact composed payloads and
prompt blocks. Integration-style runner tests should use temporary storyboards
and patched image/video submission functions.

Required regression coverage:

- storyboards without `assets` produce unchanged payloads;
- legacy references and asset references preserve declared order;
- one image shared by character and prop is transmitted once;
- a selected-shot run validates only the relevant bindings while still
  validating the project asset definitions they reference;
- video dry-run output shows that motion constraints were included;
- root and template runner copies remain identical;
- deck rendering escapes asset-authored text and never exposes arbitrary paths
  as executable input.

## Acceptance Criteria

Phase 1 is complete when:

- an asset can be declared once and bound to multiple shots;
- each bound still request receives canonical reference images and constraints;
- each bound video request receives canonical motion constraints;
- invalid bindings fail locally before an API request;
- existing storyboards and reference behavior remain unchanged;
- focused runner tests pass for both root and template copies.

The Deathworld proof is complete when the approved gun retains the same
recognizable silhouette, muzzle, finish, strap layout, scale, and anatomical
left-arm placement across the evaluation set. Any mirroring, duplication,
redesign, unexplained detachment, or frame-to-frame morphing is a failed shot
that must be regenerated or corrected before approval.

## Non-goals

- Guaranteeing pixel-identical rendering from generative providers.
- Building a general digital asset manager in the first release.
- Automatically approving generated references or shots.
- Replacing start-image conditioning with text-only continuity.
- Encoding every incidental object in a scene as an asset.
- Solving changing or destructible props before fixed persistent assets work.