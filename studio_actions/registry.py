"""Registry of Studio actions.

Every Studio action has an entry here. In Phase 0 the registry carries the
action metadata (CLI flag mapping, reference-only action set) that the
server needs for dispatch; subsequent phases move each action family's
validate/execute logic into its own module in this package behind the same
registry, so ``storyboard_review.py`` shrinks to pure HTTP/job plumbing.

Handler protocol (target state, per docs/studio-redesign-implementation-plan.md):

    def validate(ctx, payload) -> plan: ...
    def execute(ctx, job_id, plan) -> tuple[str, str]: ...

``ctx`` carries base, storyboard_path, deck_dir, api_key, render_deck and
the shared locks. ``plan`` is the pre-validated mutation/submission the
executor runs on the action thread.
"""

STUDIO_ACTION_FLAGS = {
    "validate-audio": "--validate-audio",
    "generate-images": "--images-only",
    "generate-dialogue": "--voices-only",
    "render-clips": "--clips-only",
    "dry-run-clips": "--clips-only",
    "build-mixes": "--audio-only",
    "build-finals": "--mix-audio",
    "generate-sound-candidates": "--generate-sound-candidates",
    "generate-visual-asset-candidate": "--generate-asset-candidate",
}

# Actions that operate on references/assets only (no shot_id context).
KNOWN_REFERENCE_ONLY_ACTIONS = frozenset({
    "create-reference-image", "add-reference-image",
    "remove-reference-image",
})

# v2 Image Library actions (Phase 1); handled by studio_actions/images.py.
IMAGE_ACTIONS = frozenset({
    "create-image", "upload-image", "delete-image", "generate-motion",
    "extract-motion-frame", "clear-motion-scratch",
})

# Settings actions (Phase 1); handled by studio_actions/settings.py.
SETTINGS_ACTIONS = frozenset({"update-settings"})

# Asset actions (Phase 2); handled by studio_actions/assets.py.
ASSET_ACTIONS = frozenset({
    "create-asset", "update-asset", "delete-asset", "attach-image",
    "detach-image", "generate-asset-image", "upload-asset-image",
    "bind-voice", "unbind-voice", "test-voice",
})
