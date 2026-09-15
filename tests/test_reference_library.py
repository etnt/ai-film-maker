import tempfile
import unittest
from pathlib import Path

from reference_library import (
    ReferenceLibraryError,
    add_reference,
    add_reference_image,
    reference_usages,
    remove_reference,
)


class ReferenceLibraryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary_directory.name).resolve()
        self.project = self.base / "Project"
        self.project.mkdir()
        self.storyboard = {
            "project": {
                "reference_images": {
                    "room": {"output_file": "Project/images/ref-room.png"},
                    "room_angle": {
                        "input_images": [{"ref": "room"}],
                        "output_file": "Project/images/ref-room-angle.png",
                    },
                    "unused": {"output_file": "Project/images/ref-unused.png"},
                },
                "assets": {"hero": {"references": [{"ref": "room"}]}},
            },
            "shots": [{"id": "shot-01", "start_image": {
                "references": [{"ref": "room"}],
            }}],
        }

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_adds_reference_with_project_local_paths(self) -> None:
        updated, prompt_path = add_reference(
            self.storyboard, reference_id="new_room",
            prompt="A precise room reference.", aspect_ratio="16:9",
            base=self.base, project_dir=self.project,
        )

        reference = updated["project"]["reference_images"]["new_room"]
        self.assertEqual(reference["prompt_file"], "Project/prompts/ref-new_room.txt")
        self.assertEqual(reference["output_file"], "Project/images/ref-new_room.png")
        self.assertEqual(prompt_path, self.project / "prompts" / "ref-new_room.txt")
        self.assertNotIn("new_room", self.storyboard["project"]["reference_images"])

    def test_blocks_removal_while_reference_is_used(self) -> None:
        usages = reference_usages(self.storyboard, "room")
        self.assertTrue(any("room_angle" in usage for usage in usages))
        self.assertTrue(any("assets" in usage for usage in usages))
        self.assertTrue(any("shots" in usage for usage in usages))
        with self.assertRaisesRegex(ReferenceLibraryError, "still used"):
            remove_reference(self.storyboard, "room")

    def test_adds_uploaded_reference_with_project_local_path(self) -> None:
        updated, output_path = add_reference_image(
            self.storyboard, reference_id="new_room",
            aspect_ratio="4:3", image_suffix=".WEBP",
            base=self.base, project_dir=self.project,
        )

        reference = updated["project"]["reference_images"]["new_room"]
        self.assertEqual(reference, {
            "output_file": "Project/images/ref-new_room.webp",
            "aspect_ratio": "4:3",
            "source": "uploaded",
        })
        self.assertEqual(output_path, self.project / "images" / "ref-new_room.webp")
        self.assertNotIn("new_room", self.storyboard["project"]["reference_images"])

    def test_uploaded_reference_rejects_unsupported_image_type(self) -> None:
        with self.assertRaisesRegex(ReferenceLibraryError, "type is unsupported"):
            add_reference_image(
                self.storyboard, reference_id="new_room",
                aspect_ratio="16:9", image_suffix=".svg",
                base=self.base, project_dir=self.project,
            )

    def test_removes_unused_definition_without_deleting_files(self) -> None:
        updated = remove_reference(self.storyboard, "unused")

        self.assertNotIn("unused", updated["project"]["reference_images"])
        self.assertIn("unused", self.storyboard["project"]["reference_images"])


if __name__ == "__main__":
    unittest.main()