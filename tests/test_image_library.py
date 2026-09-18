import unittest
from pathlib import Path

from image_library import (
    ImageLibraryError, add_entry, decode_image_data, delete_entry,
    generation_allowlist, get_entry, slugify, unique_id, used_by,
)


def storyboard_with(images):
    return {"project": {"images": images}, "shots": []}


class ImageLibraryTests(unittest.TestCase):
    def setUp(self):
        self.storyboard = storyboard_with({
            "suite": {"file": "Deathworld/images/ref-suite.png",
                      "aspect_ratio": "16:9"},
        })

    def test_add_entry_requires_unique_id(self):
        updated = add_entry(self.storyboard, image_id="couch",
                            file="Deathworld/images/couch.png",
                            aspect_ratio="16:9", caption="front")
        self.assertEqual(updated["project"]["images"]["couch"]["caption"], "front")
        with self.assertRaises(ImageLibraryError):
            add_entry(updated, image_id="couch", file="x.png",
                      aspect_ratio="16:9")

    def test_unique_id_appends_suffix(self):
        self.assertEqual(unique_id(self.storyboard, "suite-2"), "suite-2")
        self.assertEqual(unique_id(self.storyboard, "suite"), "suite-2")

    def test_invalid_id_rejected(self):
        with self.assertRaises(ImageLibraryError):
            add_entry(self.storyboard, image_id="Bad Id", file="x.png",
                      aspect_ratio="16:9")

    def test_delete_entry(self):
        updated = delete_entry(self.storyboard, "suite")
        self.assertNotIn("suite", updated["project"]["images"])
        with self.assertRaises(ImageLibraryError):
            delete_entry(updated, "suite")

    def test_used_by_scans_shots_and_assets(self):
        storyboard = {
            "project": {"assets": {"gun": {"images": ["images/gun.png"]}}},
            "shots": [
                {"id": "shot-01", "start_image": {"output_file": "images/a.png"},
                 "video": {}},
                {"id": "shot-02", "start_image": {},
                 "video": {"end_image": "images/b.png"}},
            ],
        }
        self.assertEqual(used_by(storyboard, "images/a.png"), ["shot-01"])
        self.assertEqual(used_by(storyboard, "images/b.png"), ["shot-02"])
        self.assertEqual(used_by(storyboard, "images/gun.png"), ["asset:gun"])
        self.assertEqual(used_by(storyboard, "images/other.png"), [])

    def test_slugify(self):
        self.assertEqual(slugify("The Couch, Front View!"), "the-couch-front-view")
        self.assertEqual(slugify("***"), "image")

    def test_decode_image_data(self):
        png = "data:image/png;base64," + __import__("base64").b64encode(
            b"\x89PNG\r\n\x1a\nrest").decode()
        image_bytes, suffix = decode_image_data(png)
        self.assertEqual(suffix, ".png")
        with self.assertRaises(ImageLibraryError):
            decode_image_data("data:image/png;base64,####")

    def test_generation_allowlist_includes_library_and_legacy(self):
        base = Path(".").resolve()
        storyboard = {
            "project": {
                "images": {"lib": {"file": "README.md"}},
                "reference_images": {"legacy": {"output_file": "README.md"}},
                "assets": {},
            },
        }
        allowed = generation_allowlist(storyboard, base, base)
        self.assertIn("README.md", allowed)


if __name__ == "__main__":
    unittest.main()
