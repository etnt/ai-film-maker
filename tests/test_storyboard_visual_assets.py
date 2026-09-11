import tempfile
import unittest
from pathlib import Path
from unittest import mock

import run_storyboard


class StoryboardVisualAssetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary_directory.name).resolve()
        images = self.base / "Project" / "images"
        images.mkdir(parents=True)
        self.character_image = images / "character.png"
        self.asset_image = images / "asset.png"
        self.character_image.write_bytes(b"character")
        self.asset_image.write_bytes(b"asset")
        self.reference_images = {
            "character": {"output_file": "Project/images/character.png"},
            "asset_sheet": {"output_file": "Project/images/asset.png"},
        }
        self.assets = {
            "left_arm_tool": {
                "type": "character_prop",
                "name": "Left-arm tool",
                "description": "A compact worn metal tool.",
                "owner": "mechanic",
                "attachment": {
                    "body_part": "left_forearm",
                    "placement": "inside",
                    "persistent": True,
                },
                "references": [{
                    "ref": "asset_sheet",
                    "role": "Canonical tool design.",
                }],
                "constraints": [
                    "Keep it attached to the anatomical left forearm.",
                ],
                "motion_constraints": [
                    "Do not morph or detach it during motion.",
                ],
            }
        }
        self.shot = {
            "id": "shot-01",
            "start_image": {
                "references": [{
                    "ref": "character",
                    "role": "Canonical character identity.",
                }],
                "assets": [{
                    "asset": "left_arm_tool",
                    "visibility": "featured",
                    "shot_notes": "Show both attachment straps.",
                }],
            },
        }

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_resolves_references_and_deterministic_prompt_blocks(self) -> None:
        resolved = run_storyboard.resolve_asset_bindings(
            self.shot, self.assets, self.reference_images, self.base
        )

        self.assertEqual(
            [item["path"] for item in resolved.references],
            [self.character_image, self.asset_image],
        )
        self.assertIn("REFERENCE IMAGE ROLES (binding):", resolved.still_block)
        self.assertIn("Canonical character identity.", resolved.still_block)
        self.assertIn("ASSET CONTINUITY (binding):", resolved.still_block)
        self.assertIn("left_arm_tool: Left-arm tool", resolved.still_block)
        self.assertIn("owner: mechanic", resolved.still_block)
        self.assertIn("anatomical left_forearm", resolved.still_block)
        self.assertIn("visibility: featured", resolved.still_block)
        self.assertIn("Show both attachment straps.", resolved.still_block)
        self.assertIn(
            "Do not morph or detach it during motion.", resolved.motion_block
        )
        self.assertNotIn(
            "Do not morph or detach it during motion.", resolved.still_block
        )

    def test_deduplicates_shared_paths_and_combines_roles(self) -> None:
        self.assets["left_arm_tool"]["references"] = [{
            "ref": "character",
            "role": "Tool proportions relative to the arm.",
        }]

        resolved = run_storyboard.resolve_asset_bindings(
            self.shot, self.assets, self.reference_images, self.base
        )

        self.assertEqual(len(resolved.references), 1)
        self.assertEqual(
            resolved.references[0]["roles"],
            [
                "Canonical character identity.",
                "Tool proportions relative to the arm.",
            ],
        )

    def test_start_image_payload_contains_asset_reference_and_still_block(self) -> None:
        prompt = self.base / "Project" / "prompts" / "shot.txt"
        prompt.parent.mkdir()
        prompt.write_text("Literal shot prompt.", encoding="utf-8")
        self.shot["start_image"].update({
            "prompt_file": "Project/prompts/shot.txt",
            "output_file": "Project/images/output.png",
        })

        with mock.patch.object(run_storyboard, "post_image") as post_image:
            run_storyboard.generate_start_image(
                self.shot,
                "key",
                self.base,
                self.reference_images,
                False,
                assets=self.assets,
            )

        payload = post_image.call_args.args[0]
        self.assertEqual(len(payload["input_references"]), 2)
        self.assertLess(
            payload["prompt"].index("Literal shot prompt."),
            payload["prompt"].index("REFERENCE IMAGE ROLES (binding):"),
        )
        self.assertLess(
            payload["prompt"].index("REFERENCE IMAGE ROLES (binding):"),
            payload["prompt"].index("ASSET CONTINUITY (binding):"),
        )
        self.assertNotIn("Do not morph or detach", payload["prompt"])

    def test_video_command_contains_asset_motion_constraints(self) -> None:
        prompt = self.base / "Project" / "prompts" / "video.txt"
        prompt.parent.mkdir()
        prompt.write_text("Literal video prompt.", encoding="utf-8")
        self.shot["video"] = {
            "prompt_file": "Project/prompts/video.txt",
            "start_image": "Project/images/output.png",
            "output_file": "Project/clips/output.mp4",
        }

        with mock.patch.object(run_storyboard.subprocess, "run") as run:
            run_storyboard.render_clip(
                self.shot, self.base, [], False, assets=self.assets
            )

        command = run.call_args.args[0]
        composed = command[command.index("--prompt") + 1]
        self.assertIn("Literal video prompt.", composed)
        self.assertIn("ASSET CONTINUITY (binding):", composed)
        self.assertIn("Do not morph or detach it during motion.", composed)

    def test_validation_rejects_unknown_and_duplicate_bindings(self) -> None:
        storyboard = {
            "project": {
                "reference_images": self.reference_images,
                "assets": self.assets,
            },
            "shots": [{
                "id": "shot-01",
                "start_image": {
                    "assets": [
                        {"asset": "missing"},
                        {"asset": "missing"},
                    ]
                },
            }],
        }

        with self.assertRaises(run_storyboard.VisualAssetError) as raised:
            run_storyboard.validate_visual_assets(storyboard, self.base)

        message = str(raised.exception)
        self.assertEqual(message.count("unknown asset 'missing'"), 1)
        self.assertIn("duplicate asset binding 'missing'", message)

    def test_validation_rejects_direct_reference_outside_base(self) -> None:
        self.assets["left_arm_tool"]["references"] = [{
            "image": "../outside.png",
        }]
        storyboard = {
            "project": {
                "reference_images": self.reference_images,
                "assets": self.assets,
            },
            "shots": [self.shot],
        }

        with self.assertRaisesRegex(
            run_storyboard.VisualAssetError, "outside storyboard base"
        ):
            run_storyboard.validate_visual_assets(storyboard, self.base)


if __name__ == "__main__":
    unittest.main()