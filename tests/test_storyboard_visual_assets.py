import hashlib
import json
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

    def test_generates_only_the_selected_reference_anchor(self) -> None:
        prompts = self.base / "Project" / "prompts"
        prompts.mkdir()
        (prompts / "one.txt").write_text("Reference one.", encoding="utf-8")
        (prompts / "two.txt").write_text("Reference two.", encoding="utf-8")
        storyboard = {"project": {"reference_images": {
            "one": {
                "prompt_file": "Project/prompts/one.txt",
                "output_file": "Project/images/one.png",
            },
            "two": {
                "prompt_file": "Project/prompts/two.txt",
                "output_file": "Project/images/two.png",
            },
        }}}

        with mock.patch.object(run_storyboard, "post_image") as post_image:
            run_storyboard.generate_reference_anchors(
                storyboard, "key", self.base, False, reference_id="two"
            )

        post_image.assert_called_once()
        self.assertEqual(post_image.call_args.args[3], "ref:two")

    def test_video_command_contains_asset_motion_constraints(self) -> None:
        prompt = self.base / "Project" / "prompts" / "video.txt"
        prompt.parent.mkdir()
        prompt.write_text("Literal video prompt.", encoding="utf-8")
        self.shot["video"] = {
            "prompt_file": "Project/prompts/video.txt",
            "start_image": "Project/images/output.png",
            "input_mode": "references",
            "output_file": "Project/clips/output.mp4",
            "references": [{
                "ref": "character",
                "role": "Character entering after the first frame.",
            }],
        }

        with mock.patch.object(run_storyboard.subprocess, "run") as run:
            run_storyboard.render_clip(
                self.shot, self.base, [], False, assets=self.assets,
                reference_images=self.reference_images,
            )

        command = run.call_args.args[0]
        self.assertNotIn("--prompt", command)
        self.assertNotIn("-i", command)
        prompt_path = Path(command[command.index("--prompt-file") + 1])
        composed = prompt_path.read_text(encoding="utf-8")
        self.assertEqual(prompt_path.name, "output.prompt.txt")
        self.assertIn("Literal video prompt.", composed)
        self.assertIn("ASSET CONTINUITY (binding):", composed)
        self.assertIn("Do not morph or detach it during motion.", composed)
        reference_paths = [
            command[index + 1]
            for index, value in enumerate(command)
            if value == "--reference-image"
        ]
        self.assertEqual(
            reference_paths,
            [
                str(self.base / "Project" / "images" / "output.png"),
                str(self.character_image),
                str(self.asset_image),
            ],
        )

    def test_video_command_omits_asset_references_for_unsupported_model(self) -> None:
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
                self.shot, self.base, [], False,
                video_model="kwaivgi/kling-v3.0-std",
                assets=self.assets,
                reference_images=self.reference_images,
            )

        self.assertNotIn("--reference-image", run.call_args.args[0])

    def test_reverse_frame_pair_generates_backwards_then_reverses_atomically(self) -> None:
        prompt = self.base / "Project" / "prompts" / "reverse.txt"
        prompt.parent.mkdir()
        prompt.write_text("Character walks backward out of frame.", encoding="utf-8")
        output = self.base / "Project" / "clips" / "output.mp4"
        self.shot["video"] = {
            "prompt_file": "Project/prompts/reverse.txt",
            "start_image": "Project/images/empty.png",
            "end_image": "Project/images/character-present.png",
            "input_mode": "reverse_frame_pair",
            "output_file": "Project/clips/output.mp4",
            "audio": False,
        }

        def complete_command(command, check, stdin=None):
            if command[0].endswith("ffmpeg"):
                Path(command[-1]).parent.mkdir(parents=True, exist_ok=True)
                Path(command[-1]).write_bytes(b"reversed")

        with mock.patch.object(
            run_storyboard.subprocess, "run", side_effect=complete_command
        ) as run, mock.patch.object(
            run_storyboard.shutil, "which", return_value="/usr/bin/ffmpeg"
        ):
            rendered = run_storyboard.render_clip(
                self.shot, self.base, [], False
            )

        self.assertTrue(rendered)
        generate_command, reverse_command = [call.args[0] for call in run.call_args_list]
        self.assertEqual(
            generate_command[generate_command.index("-i") + 1],
            str(self.base / "Project" / "images" / "character-present.png"),
        )
        self.assertEqual(
            generate_command[generate_command.index("--last-image") + 1],
            str(self.base / "Project" / "images" / "empty.png"),
        )
        self.assertIn(
            str(self.base / "Project" / "clips" / "output.reverse-source.mp4"),
            generate_command,
        )
        self.assertIn("reverse", reverse_command)
        self.assertEqual(output.read_bytes(), b"reversed")

    def test_reverse_frame_pair_dry_run_prints_generation_and_reverse_commands(self) -> None:
        prompt = self.base / "Project" / "prompts" / "reverse.txt"
        prompt.parent.mkdir()
        prompt.write_text("Character walks backward out of frame.", encoding="utf-8")
        self.shot["video"] = {
            "prompt_file": "Project/prompts/reverse.txt",
            "start_image": "Project/images/empty.png",
            "end_image": "Project/images/character-present.png",
            "input_mode": "reverse_frame_pair",
            "output_file": "Project/clips/output.mp4",
        }

        with mock.patch("builtins.print") as print_output, \
                mock.patch.object(run_storyboard.subprocess, "run") as run:
            rendered = run_storyboard.render_clip(
                self.shot, self.base, ["--dry-run"], True
            )

        self.assertTrue(rendered)
        run.assert_not_called()
        output = "\n".join(call.args[0] for call in print_output.call_args_list)
        self.assertIn("--last-image", output)
        self.assertIn("reverse-source.mp4", output)
        self.assertIn("-vf reverse", output)

    def test_deck_renders_visual_asset_inventory_and_escaped_shot_details(self) -> None:
        prompt = self.base / "Project" / "prompts" / "video.txt"
        prompt.parent.mkdir()
        prompt.write_text("Video prompt.", encoding="utf-8")
        self.assets["left_arm_tool"]["name"] = "Tool <alpha>"
        self.assets["left_arm_tool"]["constraints"] = [
            "Keep straps <fixed> & readable.",
        ]
        self.shot.update({
            "title": "Asset shot",
            "synopsis": "The tool is visible.",
            "video": {
                "prompt_file": "Project/prompts/video.txt",
                "start_image": "Project/images/output.png",
                "input_mode": "references",
                "output_file": "Project/clips/shot-01.mp4",
                "references": [{
                    "ref": "character",
                    "role": "Character identity after the first frame.",
                }],
            },
        })
        self.shot["start_image"]["output_file"] = "Project/images/output.png"
        (self.base / "Project" / "images" / "output.png").write_bytes(b"output")
        storyboard = {
            "project": {
                "title": "Asset Studio",
                "reference_images": self.reference_images,
                "assets": self.assets,
            },
            "shots": [self.shot],
        }
        deck = self.base / "Project" / "deck"

        run_storyboard.create_deck(
            storyboard, self.base, deck, None, review_token="test-token"
        )

        studio = (deck / "index.html").read_text(encoding="utf-8")
        page = (deck / "shot-01.html").read_text(encoding="utf-8")
        self.assertIn("Visual asset coverage", studio)
        self.assertIn("1 asset bound across 1 shot", studio)
        self.assertIn("1 of 1 references ready", studio)
        self.assertIn("Tool &lt;alpha&gt;", studio)
        self.assertIn("Video references", page)
        self.assertIn("Input mode:</strong> References", page)
        self.assertIn("Storyboard start-image guidance.", page)
        self.assertIn('src="../images/output.png"', page)
        self.assertIn("Explicit video reference", page)
        self.assertIn("Character identity after the first frame.", page)
        self.assertIn('src="../images/character.png"', page)
        self.assertIn('data-action="dry-run-clips"', page)
        self.assertIn(">Dry run</button>", page)
        self.assertIn('class="video-input-mode-select"', page)
        self.assertIn('aria-label="About input modes"', page)
        self.assertIn("Uses the shot image as the exact opening frame", page)
        self.assertIn("Uses the shot image and bound assets as visual guidance", page)
        self.assertIn("Generates from the chosen end image back to the start image", page)
        self.assertIn('aria-label="About video models"', page)
        self.assertIn('aria-label="About start images"', page)
        self.assertIn('aria-label="About end images"', page)
        self.assertIn(".help-popover-panel { position: fixed", page)
        self.assertIn('value="reverse_frame_pair" disabled', page)
        self.assertIn('class="video-start-image-select"', page)
        self.assertIn('data-action="update-video-start-image"', page)
        self.assertIn("payload.start_image", page)
        self.assertIn('class="video-end-image-select"', page)
        self.assertIn('data-action="update-video-end-image"', page)
        self.assertIn("payload.end_image", page)
        self.assertIn("Visual assets", page)
        self.assertIn("character_prop", page)
        self.assertIn("Featured", page)
        self.assertIn("Show both attachment straps.", page)
        self.assertIn("Keep straps &lt;fixed&gt; &amp; readable.", page)
        self.assertNotIn("Keep straps <fixed>", page)
        self.assertIn('src="../images/asset.png"', page)
        self.assertIn("Ready", page)

    def test_deck_renders_selected_reverse_frame_pair_and_endpoints(self) -> None:
        prompt = self.base / "Project" / "prompts" / "reverse.txt"
        prompt.parent.mkdir()
        prompt.write_text("Character enters the room.", encoding="utf-8")
        images = self.base / "Project" / "images"
        (images / "empty.png").write_bytes(b"empty")
        (images / "character-present.png").write_bytes(b"present")
        self.shot.update({"title": "Reverse shot", "synopsis": "A character enters."})
        self.shot["start_image"]["output_file"] = "Project/images/empty.png"
        self.shot["video"] = {
            "prompt_file": "Project/prompts/reverse.txt",
            "start_image": "Project/images/empty.png",
            "end_image": "Project/images/character-present.png",
            "input_mode": "reverse_frame_pair",
            "output_file": "Project/clips/shot-01.mp4",
        }
        storyboard = {"project": {"title": "Reverse Studio"}, "shots": [self.shot]}
        deck = self.base / "Project" / "deck"

        run_storyboard.create_deck(
            storyboard, self.base, deck, None, review_token="test-token"
        )

        page = (deck / "shot-01.html").read_text(encoding="utf-8")
        self.assertIn('value="reverse_frame_pair" selected', page)
        self.assertIn(
            'value="Project/images/empty.png" selected', page
        )
        self.assertIn(
            'value="Project/images/character-present.png" selected', page
        )
        self.assertIn(">Save start image</button>", page)
        self.assertIn(">Save end image</button>", page)
        self.assertIn("Input mode:</strong> Reverse Frame Pair", page)
        self.assertIn("Forward start", page)
        self.assertIn("supplied as the generated last frame", page)
        self.assertIn("Forward end", page)
        self.assertIn("supplied as the generated first frame", page)
        self.assertIn(
            "Generation runs from the forward end to the forward start, then Studio reverses the downloaded video.",
            page,
        )

    def test_deck_shows_configured_end_image_before_reverse_mode_is_selected(self) -> None:
        prompt = self.base / "Project" / "prompts" / "video.txt"
        prompt.parent.mkdir()
        prompt.write_text("Character enters the room.", encoding="utf-8")
        images = self.base / "Project" / "images"
        (images / "empty.png").write_bytes(b"empty")
        (images / "end.png").write_bytes(b"end")
        self.shot.update({"title": "Endpoint shot", "synopsis": "An endpoint."})
        self.shot["start_image"]["output_file"] = "Project/images/empty.png"
        self.shot["video"] = {
            "prompt_file": "Project/prompts/video.txt",
            "start_image": "Project/images/empty.png",
            "end_image": "Project/images/end.png",
            "input_mode": "first_frame",
            "output_file": "Project/clips/shot-01.mp4",
        }
        deck = self.base / "Project" / "deck"

        run_storyboard.create_deck(
            {"project": {"title": "Endpoint Studio"}, "shots": [self.shot]},
            self.base, deck, None, review_token="test-token",
        )

        page = (deck / "shot-01.html").read_text(encoding="utf-8")
        self.assertIn("Forward end", page)
        self.assertIn(
            "Configured end image; select Reverse frame pair to use it.", page
        )
        self.assertIn('src="../images/end.png"', page)

    def test_deck_reports_asset_anchor_not_generated(self) -> None:
        self.asset_image.unlink()
        self.shot.update({
            "title": "Asset shot",
            "synopsis": "The tool is pending.",
            "video": {
                "prompt_file": "Project/prompts/shot.txt",
                "output_file": "Project/clips/shot-01.mp4",
            },
        })
        prompt = self.base / "Project" / "prompts" / "shot.txt"
        prompt.parent.mkdir()
        prompt.write_text("Video prompt.", encoding="utf-8")
        self.shot["start_image"]["output_file"] = "Project/images/output.png"
        storyboard = {
            "project": {
                "title": "Asset Studio",
                "reference_images": self.reference_images,
                "assets": self.assets,
            },
            "shots": [self.shot],
        }
        deck = self.base / "Project" / "deck"

        run_storyboard.create_deck(storyboard, self.base, deck, None)

        studio = (deck / "index.html").read_text(encoding="utf-8")
        page = (deck / "shot-01.html").read_text(encoding="utf-8")
        self.assertIn("0 of 1 references ready", studio)
        self.assertIn("Anchor not generated", page)
        self.assertNotIn('src="../images/asset.png"', page)

    def test_served_studio_renders_visual_candidate_generation_and_approval(self) -> None:
        prompt = self.base / "Project/prompts/video.txt"
        prompt.parent.mkdir()
        prompt.write_text("Video prompt.", encoding="utf-8")
        self.shot.update({
            "title": "Asset shot",
            "synopsis": "The tool is visible.",
            "video": {
                "prompt_file": "Project/prompts/video.txt",
                "output_file": "Project/clips/shot-01.mp4",
            },
        })
        self.shot["start_image"]["output_file"] = "Project/images/output.png"
        candidate_dir = (
            self.base / "Project/images/candidates/assets/left_arm_tool"
        )
        candidate_dir.mkdir(parents=True)
        candidate = candidate_dir / "candidate-20260911T130000Z.png"
        candidate.write_bytes(b"candidate image")
        candidate.with_suffix(".json").write_text(json.dumps({
            "schema_version": 1,
            "asset_id": "left_arm_tool",
            "reference_id": "asset_sheet",
            "created_at": "2026-09-11T13:00:00+00:00",
            "prompt_file": "Project/prompts/asset.txt",
            "model": "openai/gpt-image-2",
            "candidate": {
                "file": candidate.name,
                "sha256": hashlib.sha256(b"candidate image").hexdigest(),
                "size": len(b"candidate image"),
            },
        }), encoding="utf-8")
        storyboard = {
            "project": {
                "title": "Asset Studio",
                "reference_images": self.reference_images,
                "assets": self.assets,
            },
            "shots": [self.shot],
        }
        deck = self.base / "Project/deck"

        run_storyboard.create_deck(
            storyboard, self.base, deck, None, review_token="token"
        )

        studio = (deck / "index.html").read_text(encoding="utf-8")
        self.assertIn("Generate candidate", studio)
        self.assertIn("candidate-20260911T130000Z.png", studio)
        self.assertIn("Reviewer", studio)
        self.assertIn("Approve candidate", studio)
        self.assertIn("Edit asset and bindings", studio)
        self.assertIn("Save asset changes", studio)
        self.assertIn('data-shot-id="shot-01"', studio)
        self.assertIn('data-asset-id="left_arm_tool"', studio)
        self.assertIn('data-reference-id="asset_sheet"', studio)

    def test_static_studio_keeps_visual_asset_manager_read_only(self) -> None:
        prompt = self.base / "Project/prompts/video.txt"
        prompt.parent.mkdir()
        prompt.write_text("Video prompt.", encoding="utf-8")
        self.shot["start_image"]["output_file"] = "Project/images/output.png"
        self.shot["title"] = "Asset shot"
        self.shot["synopsis"] = "The tool is visible."
        self.shot["video"] = {
            "prompt_file": "Project/prompts/video.txt",
            "output_file": "Project/clips/shot-01.mp4",
        }
        storyboard = {
            "project": {
                "title": "Asset Studio",
                "reference_images": self.reference_images,
                "assets": self.assets,
            },
            "shots": [self.shot],
        }
        deck = self.base / "Project/deck"

        run_storyboard.create_deck(storyboard, self.base, deck, None)

        studio = (deck / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("Generate candidate", studio)
        self.assertNotIn("Approve candidate", studio)

    def test_deck_reports_unsafe_asset_reference_as_invalid(self) -> None:
        self.reference_images["asset_sheet"]["output_file"] = "../secret.png"
        self.shot.update({
            "title": "Asset shot",
            "synopsis": "The configured reference is invalid.",
            "video": {
                "prompt_file": "Project/prompts/shot.txt",
                "output_file": "Project/clips/shot-01.mp4",
            },
        })
        prompt = self.base / "Project" / "prompts" / "shot.txt"
        prompt.parent.mkdir()
        prompt.write_text("Video prompt.", encoding="utf-8")
        self.shot["start_image"]["output_file"] = "Project/images/output.png"
        storyboard = {
            "project": {
                "title": "Asset Studio",
                "reference_images": self.reference_images,
                "assets": self.assets,
            },
            "shots": [self.shot],
        }
        deck = self.base / "Project" / "deck"

        run_storyboard.create_deck(storyboard, self.base, deck, None)

        page = (deck / "shot-01.html").read_text(encoding="utf-8")
        self.assertIn("Invalid", page)
        self.assertNotIn("secret.png", page)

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