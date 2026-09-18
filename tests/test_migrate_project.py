import json
import tempfile
import unittest
from pathlib import Path

from migrate_project import DEFAULT_MODELS, ensure_migrated, migrate_data


class MigrateProjectTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.project_dir = Path(self.temporary.name)
        self.storyboard_path = self.project_dir / "storyboard.json"
        self.storyboard = {"project": {
            "reference_images": {
                "suite": {
                    "output_file": "Deathworld/images/ref-suite.png",
                    "aspect_ratio": "16:9",
                },
            },
        }, "shots": []}
        self.storyboard_path.write_text(json.dumps(self.storyboard))

    def tearDown(self):
        self.temporary.cleanup()

    def test_migrates_references_to_image_library(self):
        migrated = ensure_migrated(json.loads(self.storyboard_path.read_text()),
                                   self.project_dir)
        images = migrated["project"]["images"]
        self.assertEqual(images["suite"]["file"],
                         "Deathworld/images/ref-suite.png")
        self.assertEqual(migrated["project"]["models"], DEFAULT_MODELS)
        self.assertEqual(migrated["project"]["schema_version"], 2)
        # legacy keys retained until Phase 4
        self.assertIn("reference_images", migrated["project"])
        self.assertTrue((self.project_dir / "storyboard.v1.json").exists())

    def test_is_idempotent_and_preserves_backup(self):
        ensure_migrated(json.loads(self.storyboard_path.read_text()),
                        self.project_dir)
        first = self.storyboard_path.read_text()
        ensure_migrated(json.loads(first), self.project_dir)
        self.assertEqual(first, self.storyboard_path.read_text())

    def test_migrate_data_copies_prompt_caption(self):
        prompt = self.project_dir / "prompt.txt"
        prompt.write_text("A luxury suite.\nSecond line\n")
        storyboard = {"project": {"reference_images": {
            "suite": {"output_file": "images/suite.png",
                      "prompt_file": "prompt.txt"}}}}
        migrated = migrate_data(storyboard, self.project_dir)
        self.assertEqual(migrated["project"]["images"]["suite"]["caption"],
                         "A luxury suite.")


if __name__ == "__main__":
    unittest.main()
