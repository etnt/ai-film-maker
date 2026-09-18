import unittest

from asset_library import (
    AssetLibraryError, attach_image, bind_voice, bound_shots, create_asset,
    delete_asset, detach_image, resolve_refs, unbind_voice, update_asset,
)


def storyboard_with_assets():
    return {"project": {"assets": {
        "jason": {"kind": "character", "description": "Gambler",
                  "images": ["images/jason.png"]},
        "kerk": {"kind": "character", "description": "Enforcer",
                 "images": ["images/kerk.png"]},
    }}, "shots": [
        {"id": "shot-01", "start_image": {"assets": [
            {"asset": "kerk", "visibility": "featured", "shot_notes": "x"}]}},
    ]}


class AssetLibraryTests(unittest.TestCase):
    def test_create_and_delete_asset(self):
        storyboard = storyboard_with_assets()
        updated = create_asset(storyboard, asset_id="gun", kind="item",
                               description="A pistol")
        self.assertEqual(updated["project"]["assets"]["gun"]["kind"], "item")
        with self.assertRaises(AssetLibraryError):
            create_asset(updated, asset_id="gun", kind="item")
        with self.assertRaises(AssetLibraryError):
            create_asset(storyboard, asset_id="bad kind", kind="item")
        removed = delete_asset(updated, "gun")
        self.assertNotIn("gun", removed["project"]["assets"])

    def test_attach_detach_image(self):
        storyboard = storyboard_with_assets()
        updated = attach_image(storyboard, "jason", "images/jason-b.png")
        self.assertIn("images/jason-b.png",
                      updated["project"]["assets"]["jason"]["images"])
        updated = detach_image(updated, "jason", "images/jason-b.png")
        self.assertNotIn("images/jason-b.png",
                         updated["project"]["assets"]["jason"]["images"])
        with self.assertRaises(AssetLibraryError):
            detach_image(updated, "jason", "images/jason-b.png")

    def test_voice_binding_characters_only(self):
        storyboard = storyboard_with_assets()
        updated = bind_voice(storyboard, "jason", provider="pocket_tts_raven",
                             reference_audio="voices/jason.wav")
        voice = updated["project"]["assets"]["jason"]["voice"]
        self.assertEqual(voice["reference_audio"], "voices/jason.wav")
        item_storyboard = create_asset(storyboard, asset_id="gun",
                                       kind="item", description="A pistol")
        with self.assertRaises(AssetLibraryError):
            bind_voice(item_storyboard, "gun", provider="pocket_tts_raven",
                       reference_audio="voices/gun.wav")
        # unbind
        unbound = unbind_voice(updated, "jason")
        self.assertNotIn("voice", unbound["project"]["assets"]["jason"])

    def test_update_description_validation(self):
        storyboard = storyboard_with_assets()
        updated = update_asset(storyboard, "jason", description="New text")
        self.assertEqual(updated["project"]["assets"]["jason"]["description"],
                         "New text")
        with self.assertRaises(AssetLibraryError):
            update_asset(storyboard, "jason", description=" " * 20001)

    def test_resolve_refs_and_bound_shots(self):
        storyboard = storyboard_with_assets()
        resolved, missing = resolve_refs(storyboard, ["@jason", "images/x.png"])
        self.assertEqual(resolved, ["images/jason.png", "images/x.png"])
        resolved, missing = resolve_refs(storyboard, ["@gun"])
        self.assertEqual(missing, ["@gun"])
        self.assertEqual(bound_shots(storyboard, "kerk"), ["shot-01"])
        self.assertEqual(bound_shots(storyboard, "jason"), [])


if __name__ == "__main__":
    unittest.main()
