import base64
import json
import hashlib
import io
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from storyboard_review import (
    ReviewRequestError,
    StoryboardReviewServer,
    apply_review_patch,
    apply_visual_asset_patch,
    extract_previous_final_frame,
    serve_review_deck,
)


class StoryboardReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary_directory.name)
        self.project = self.base / "Project"
        self.deck = self.project / "deck"
        self.deck.mkdir(parents=True)
        self.storyboard_path = self.project / "storyboard.json"
        self.storyboard = {
            "project": {},
            "shots": [{
                "id": "shot-01",
                "dialogue": [{
                    "id": "line-01",
                    "speaker": "narrator",
                    "delivery": "voice_over",
                    "start_seconds": 0.25,
                    "output_file": "Project/audio/dialogue/line.wav",
                }],
                "audio": {
                    "mode": "postproduction",
                    "ambience_file": "Project/audio/ambience/room.wav",
                    "sfx": [{
                        "id": "movement",
                        "file": "Project/audio/sfx/movement.wav",
                        "start_seconds": 0.0,
                    }],
                    "mix_file": "Project/audio/mixes/shot-01.wav",
                    "output_file": "Project/clips/final/shot-01.mp4",
                },
                "video": {
                    "duration": 3,
                    "output_file": "Project/clips/raw/shot-01.mp4",
                },
                "sound_requests": [{
                    "id": "service-chime",
                    "kind": "foley",
                    "provider": "stable_audio_3_mlx",
                    "prompt": "a single soft brass service chime",
                    "target_file": "Project/audio/sfx/shot-01-service-chime.wav",
                    "output_dir": "Project/audio/candidates/shot-01-service-chime",
                    "duration_seconds": 2,
                    "seed": 4102,
                    "candidate_count": 3,
                }, {
                    "id": "city-hum",
                    "kind": "ambience",
                    "provider": "external",
                    "prompt": "a continuous muffled casino city hum",
                    "target_file": "Project/audio/ambience/shot-01-city-hum.wav",
                }],
            }],
        }
        self.storyboard_path.write_text(
            json.dumps(self.storyboard), encoding="utf-8"
        )

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_applies_only_known_mix_fields_and_layer_ids(self) -> None:
        updated = apply_review_patch(self.storyboard, "shot-01", {
            "dialogue": [{
                "id": "line-01",
                "start_seconds": 0.5,
                "end_seconds": 1.4,
                "gain_db": -3.0,
                "room_size": 40.0,
                "reverb_amount": 35.0,
                "distance": 60.0,
                "position": 50.0,
                "wall_material": 75.0,
            }],
            "ambience": {
                "start_seconds": 0.1,
                "end_seconds": 2.8,
                "gain_db": -20.0,
                "room_size": 80.0,
            },
            "sfx": [{
                "id": "movement",
                "start_seconds": 1.0,
                "end_seconds": 2.0,
                "gain_db": -8.0,
            }],
        })

        shot = updated["shots"][0]
        self.assertEqual(shot["dialogue"][0]["end_seconds"], 1.4)
        self.assertEqual(shot["dialogue"][0]["speaker"], "narrator")
        self.assertEqual(shot["dialogue"][0]["delivery"], "voice_over")
        self.assertEqual(shot["dialogue"][0]["position"], 50.0)
        self.assertEqual(shot["dialogue"][0]["reverb_amount"], 35.0)
        self.assertEqual(shot["audio"]["ambience_gain_db"], -20.0)
        self.assertEqual(shot["audio"]["ambience_room_size"], 80.0)
        self.assertEqual(shot["audio"]["sfx"][0]["start_seconds"], 1.0)
        self.assertNotIn("gain_db", self.storyboard["shots"][0]["dialogue"][0])

        defaults = apply_review_patch(self.storyboard, "shot-01", {
            "dialogue": [{"id": "line-01", "gain_db": 0.0}],
        })
        self.assertNotIn("gain_db", defaults["shots"][0]["dialogue"][0])

        with self.assertRaises(ReviewRequestError):
            apply_review_patch(self.storyboard, "shot-01", {
                "sfx": [{"id": "movement", "file": "/tmp/other.wav"}]
            })
        with self.assertRaises(ReviewRequestError):
            apply_review_patch(self.storyboard, "shot-01", {
                "sfx": [{"id": "unknown", "gain_db": -4.0}]
            })

    def test_visual_asset_patch_updates_metadata_and_existing_binding(self) -> None:
        self.storyboard["project"] = {
            "reference_images": {"tool": {"output_file": "Project/images/tool.png"}},
            "assets": {"arm_tool": {
                "type": "character_prop", "name": "Tool",
                "description": "Old", "references": [{"ref": "tool"}],
                "constraints": [], "motion_constraints": [],
            }},
        }
        self.storyboard["shots"][0]["start_image"] = {"assets": [{
            "asset": "arm_tool", "visibility": "visible",
        }]}

        updated = apply_visual_asset_patch(
            self.storyboard, "arm_tool", {
                "name": "Forearm tool", "description": "Revised",
                "type": "character_prop", "constraints": ["Keep attached."],
                "motion_constraints": ["Do not detach."],
                "bindings": [{
                    "shot_id": "shot-01", "visibility": "featured",
                    "shot_notes": "Show both straps.",
                }],
            }, self.base,
        )

        self.assertEqual(updated["project"]["assets"]["arm_tool"]["name"], "Forearm tool")
        binding = updated["shots"][0]["start_image"]["assets"][0]
        self.assertEqual(binding["visibility"], "featured")
        self.assertEqual(binding["shot_notes"], "Show both straps.")
        self.assertEqual(self.storyboard["project"]["assets"]["arm_tool"]["name"], "Tool")

    def test_visual_asset_patch_rejects_unknown_fields_and_bindings(self) -> None:
        self.storyboard["project"] = {"assets": {"arm_tool": {
            "type": "character_prop", "name": "Tool", "description": "Old",
            "references": [],
        }}}
        with self.assertRaisesRegex(ReviewRequestError, "fields"):
            apply_visual_asset_patch(
                self.storyboard, "arm_tool", {"output_file": "outside.png"}, self.base
            )
        with self.assertRaisesRegex(ReviewRequestError, "existing binding"):
            apply_visual_asset_patch(
                self.storyboard, "arm_tool", {
                    "name": "Tool", "description": "Old",
                    "type": "character_prop", "constraints": [],
                    "motion_constraints": [],
                    "bindings": [{"shot_id": "shot-01", "visibility": "visible"}],
                }, self.base,
            )

        with self.assertRaises(ReviewRequestError):
            apply_review_patch(self.storyboard, "shot-01", {
                "dialogue": [{"id": "line-01", "delivery": "on_screen"}]
            })

    def test_preserves_blank_end_when_moving_sfx(self) -> None:
        updated = apply_review_patch(self.storyboard, "shot-01", {
            "sfx": [{
                "id": "movement",
                "start_seconds": 0.5,
                "end_seconds": None,
                "gain_db": 0.0,
            }],
        })

        movement = updated["shots"][0]["audio"]["sfx"][0]
        self.assertEqual(movement["start_seconds"], 0.5)
        self.assertNotIn("end_seconds", movement)

    def test_post_renders_persists_and_regenerates_deck(self) -> None:
        final = self.project / "clips" / "final" / "shot-01.mp4"
        mix = self.project / "audio" / "mixes" / "shot-01.wav"
        final.parent.mkdir(parents=True)
        mix.parent.mkdir(parents=True)
        final.write_bytes(b"video")
        mix.write_bytes(b"audio")
        render_deck = mock.Mock()

        with mock.patch("storyboard_review.validate_storyboard_audio"), \
                mock.patch(
                    "storyboard_review.build_shot_mix",
                    return_value=SimpleNamespace(output_path=mix),
                ) as build_mix, \
                mock.patch(
                    "storyboard_review.mux_shot_video",
                    return_value=SimpleNamespace(output_path=final),
                ) as mux_video:
            server = StoryboardReviewServer(
                ("127.0.0.1", 0),
                storyboard_path=self.storyboard_path,
                base=self.base,
                deck_dir=self.deck,
                selected=None,
                render_deck=render_deck,
                token="test-token",
            )
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                body = json.dumps({
                    "dialogue": [{"id": "line-01", "gain_db": -5.0}],
                    "sfx": [],
                }).encode("utf-8")
                request = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/api/shots/shot-01/remix",
                    data=body,
                    method="POST",
                    headers={
                        "Content-Type": "application/json",
                        "X-Review-Token": "test-token",
                    },
                )
                with urllib.request.urlopen(request) as response:
                    result = json.loads(response.read())
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

        persisted = json.loads(self.storyboard_path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["shots"][0]["dialogue"][0]["gain_db"], -5.0)
        self.assertEqual(result["status"], "rendered")
        self.assertEqual(result["final_url"], "/Project/clips/final/shot-01.mp4")
        build_mix.assert_called_once()
        mux_video.assert_called_once()
        render_deck.assert_called_once()
        records = [
            json.loads(line) for line in
            (self.project / "studio-operations.jsonl").read_text(
                encoding="utf-8"
            ).splitlines()
        ]
        self.assertEqual([record["event"] for record in records], ["started", "finished"])
        self.assertEqual(records[0]["operation"], "remix-shot")
        self.assertEqual(records[0]["parameters"]["shot_id"], "shot-01")
        self.assertEqual(records[1]["result"]["final"], "Project/clips/final/shot-01.mp4")

    def test_post_rejects_invalid_token(self) -> None:
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=mock.Mock(),
            token="expected-token",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/api/shots/shot-01/remix",
                data=b"{}",
                method="POST",
                headers={"X-Review-Token": "wrong-token"},
            )
            with self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(request)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(raised.exception.code, 403)
        raised.exception.close()

    def test_review_html_is_not_cached_across_server_restarts(self) -> None:
        page = self.deck / "index.html"
        page.write_text("review", encoding="utf-8")
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=mock.Mock(),
            token="test-token",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{server.server_port}/Project/deck/index.html"
            ) as response:
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(response.read(), b"review")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_studio_action_uses_allowlisted_cli_and_refreshes_deck(self) -> None:
        completed = threading.Event()
        render_deck = mock.Mock(side_effect=lambda *args, **kwargs: completed.set())
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected={"shot-01"},
            render_deck=render_deck,
            token="test-token",
        )

        with mock.patch(
            "storyboard_review.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout="Audio validation passed"),
        ) as run:
            job = server.start_action("validate-audio")
            self.assertTrue(completed.wait(1))
            for _ in range(100):
                if server.action_status()["status"] != "running":
                    break
                time.sleep(0.01)

        status = server.action_status()
        self.assertEqual(job["status"], "running")
        self.assertEqual(status["status"], "succeeded")
        self.assertIn("Audio validation passed", status["output"])
        command = run.call_args.args[0]
        self.assertIn("--validate-audio", command)
        self.assertEqual(command[-2:], ["--shots", "shot-01"])
        render_deck.assert_called_once()
        records = [
            json.loads(line) for line in
            (self.project / "studio-operations.jsonl").read_text(
                encoding="utf-8"
            ).splitlines()
        ]
        self.assertEqual([record["event"] for record in records], ["started", "finished"])
        self.assertEqual(records[0]["operation_id"], records[1]["operation_id"])
        self.assertEqual(records[0]["operation"], "validate-audio")
        self.assertEqual(records[0]["parameters"]["shot_id"], None)
        self.assertEqual(records[1]["status"], "succeeded")
        self.assertIn("duration_seconds", records[1])
        self.assertNotIn("test-token", json.dumps(records))
        server.server_close()

    def test_running_action_status_includes_elapsed_seconds(self) -> None:
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(), token="test-token",
        )
        server.action_job = {
            "id": "job-01", "action": "generate-reference-motion",
            "status": "running", "output": "",
        }
        server.action_started_at = time.monotonic() - 125

        status = server.action_status()

        self.assertEqual(status["elapsed_seconds"], 125)
        server.server_close()

    def test_studio_action_scopes_allowlisted_cli_to_valid_shot(self) -> None:
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token",
        )

        with mock.patch(
            "storyboard_review.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout="clip rendered"),
        ) as run:
            job = server.start_action("render-clips", shot_id="shot-01")
            self.assertTrue(completed.wait(1))

        self.assertEqual(job["shot_id"], "shot-01")
        self.assertEqual(run.call_args.args[0][-2:], ["--shots", "shot-01"])
        with self.assertRaises(ReviewRequestError):
            server.start_action("render-clips", shot_id="missing-shot")
        server.server_close()

    def test_update_video_prompt_saves_configured_file_and_refreshes_deck(self) -> None:
        prompt = self.project / "prompts" / "shot-01.txt"
        prompt.parent.mkdir(parents=True)
        prompt.write_text("Original description.\n", encoding="utf-8")
        self.storyboard["shots"][0]["video"]["prompt_file"] = \
            "Project/prompts/shot-01.txt"
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        completed = threading.Event()
        render_deck = mock.Mock(side_effect=lambda *args, **kwargs: completed.set())
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=render_deck, token="test-token",
        )

        server.start_action(
            "update-video-prompt", shot_id="shot-01",
            video_prompt="Revised camera move and performance.",
        )
        self.assertTrue(completed.wait(1))

        self.assertEqual(
            prompt.read_text(encoding="utf-8"),
            "Revised camera move and performance.\n",
        )
        self.assertEqual(server.action_status()["status"], "succeeded")
        render_deck.assert_called_once()
        server.server_close()

    def test_update_video_prompt_rejects_empty_and_unsafe_paths(self) -> None:
        self.storyboard["shots"][0]["video"]["prompt_file"] = "../outside.txt"
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(), token="test-token",
        )

        with self.assertRaisesRegex(ReviewRequestError, "non-empty"):
            server.start_action(
                "update-video-prompt", shot_id="shot-01", video_prompt="  "
            )
        with self.assertRaisesRegex(ReviewRequestError, "unsafe"):
            server.start_action(
                "update-video-prompt", shot_id="shot-01", video_prompt="Revised"
            )
        server.server_close()

    def test_update_video_end_image_saves_endpoint_and_enables_reverse_mode(self) -> None:
        end_image = self.project / "images" / "shot-01-end.png"
        end_image.parent.mkdir(parents=True)
        end_image.write_bytes(b"image")
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        completed = threading.Event()
        render_deck = mock.Mock(side_effect=lambda *args, **kwargs: completed.set())
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=render_deck, token="test-token",
        )

        server.start_action(
            "update-video-end-image", shot_id="shot-01",
            end_image="Project/images/shot-01-end.png",
        )
        self.assertTrue(completed.wait(1))

        saved = json.loads(self.storyboard_path.read_text(encoding="utf-8"))
        self.assertEqual(
            saved["shots"][0]["video"]["end_image"],
            "Project/images/shot-01-end.png",
        )
        self.assertEqual(
            saved["shots"][0]["video"]["input_mode"], "reverse_frame_pair"
        )
        render_deck.assert_called_once()
        server.server_close()

    def test_update_video_start_image_saves_selected_image(self) -> None:
        start_image = self.project / "images" / "shot-01-start.png"
        start_image.parent.mkdir(parents=True)
        start_image.write_bytes(b"image")
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        completed = threading.Event()
        render_deck = mock.Mock(side_effect=lambda *args, **kwargs: completed.set())
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=render_deck, token="test-token",
        )

        server.start_action(
            "update-video-start-image", shot_id="shot-01",
            start_image="Project/images/shot-01-start.png",
        )
        self.assertTrue(completed.wait(1))

        saved = json.loads(self.storyboard_path.read_text(encoding="utf-8"))
        self.assertEqual(
            saved["shots"][0]["video"]["start_image"],
            "Project/images/shot-01-start.png",
        )
        render_deck.assert_called_once()
        server.server_close()

    def test_update_video_start_image_rejects_unsafe_or_missing_files(self) -> None:
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(), token="test-token",
        )

        with self.assertRaisesRegex(ReviewRequestError, "unsafe"):
            server.start_action(
                "update-video-start-image", shot_id="shot-01",
                start_image="../outside.png",
            )
        with self.assertRaisesRegex(ReviewRequestError, "existing image"):
            server.start_action(
                "update-video-start-image", shot_id="shot-01",
                start_image="Project/images/missing.png",
            )
        server.server_close()

    def test_update_video_end_image_rejects_unsafe_or_missing_files(self) -> None:
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(), token="test-token",
        )

        with self.assertRaisesRegex(ReviewRequestError, "unsafe"):
            server.start_action(
                "update-video-end-image", shot_id="shot-01",
                end_image="../outside.png",
            )
        with self.assertRaisesRegex(ReviewRequestError, "existing image"):
            server.start_action(
                "update-video-end-image", shot_id="shot-01",
                end_image="Project/images/missing.png",
            )
        server.server_close()

    def test_visual_asset_candidate_action_uses_isolated_runner_command(self) -> None:
        self.storyboard["project"] = {
            "reference_images": {
                "tool_sheet": {
                    "prompt_file": "Project/prompts/ref-tool.txt",
                    "output_file": "Project/images/ref-tool.png",
                },
            },
            "assets": {
                "left_arm_tool": {
                    "references": [{"ref": "tool_sheet"}],
                },
            },
        }
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token", api_key="key",
        )

        with mock.patch(
            "storyboard_review.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout="candidate ready"),
        ) as run:
            server.start_action(
                "generate-visual-asset-candidate",
                asset_id="left_arm_tool",
                reference_id="tool_sheet",
            )
            self.assertTrue(completed.wait(1))

        command = run.call_args.args[0]
        self.assertIn("--generate-asset-candidate", command)
        self.assertIn("left_arm_tool", command)
        self.assertIn("--asset-reference", command)
        self.assertNotIn("--force-images", command)
        self.assertEqual(server.action_status()["status"], "succeeded")
        server.server_close()

    def test_create_reference_image_persists_prompt_and_runs_only_new_reference(self) -> None:
        self.storyboard["project"] = {"reference_images": {}}
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token", api_key="key",
        )

        with mock.patch(
            "storyboard_review.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout="reference ready"),
        ) as run:
            server.start_action(
                "create-reference-image", reference_id="new_room",
                reference_prompt="A clear room reference.", aspect_ratio="16:9",
            )
            self.assertTrue(completed.wait(1))

        persisted = json.loads(self.storyboard_path.read_text(encoding="utf-8"))
        reference = persisted["project"]["reference_images"]["new_room"]
        self.assertEqual(reference["model"], "openai/gpt-image-2")
        prompt = self.project / "prompts" / "ref-new_room.txt"
        self.assertEqual(prompt.read_text(encoding="utf-8"), "A clear room reference.\n")
        command = run.call_args.args[0]
        self.assertEqual(command[-3:], ["--refs-only", "--reference-id", "new_room"])
        self.assertIn("--reference-id", command)
        self.assertEqual(server.action_status()["status"], "succeeded")
        server.server_close()

    def test_remove_reference_image_unregisters_unused_reference(self) -> None:
        self.storyboard["project"] = {"reference_images": {
            "unused": {"output_file": "Project/images/ref-unused.png"},
        }}
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token",
        )

        server.start_action("remove-reference-image", reference_id="unused")
        self.assertTrue(completed.wait(1))

        persisted = json.loads(self.storyboard_path.read_text(encoding="utf-8"))
        self.assertNotIn("unused", persisted["project"]["reference_images"])
        self.assertIn("retained", server.action_status()["output"])
        server.server_close()

    def test_add_reference_image_persists_uploaded_canonical(self) -> None:
        self.storyboard["project"] = {"reference_images": {}}
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token",
        )
        image_bytes = b"\x89PNG\r\n\x1a\nreference"
        image_data = "data:image/png;base64," + base64.b64encode(image_bytes).decode()

        server.start_action(
            "add-reference-image", reference_id="new_room",
            reference_image_data=image_data, aspect_ratio="16:9",
        )
        self.assertTrue(completed.wait(1))

        persisted = json.loads(self.storyboard_path.read_text(encoding="utf-8"))
        reference = persisted["project"]["reference_images"]["new_room"]
        self.assertEqual(reference["output_file"], "Project/images/ref-new_room.png")
        self.assertEqual(reference["source"], "uploaded")
        self.assertEqual(
            (self.project / "images" / "ref-new_room.png").read_bytes(), image_bytes
        )
        self.assertEqual(server.action_status()["status"], "succeeded")
        server.server_close()

    def test_visual_asset_approval_targets_configured_canonical(self) -> None:
        self.storyboard["project"] = {
            "reference_images": {
                "tool_sheet": {
                    "prompt_file": "Project/prompts/ref-tool.txt",
                    "output_file": "Project/images/ref-tool.png",
                },
            },
            "assets": {
                "left_arm_tool": {
                    "references": [{"ref": "tool_sheet"}],
                },
            },
        }
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token",
        )

        with mock.patch(
            "storyboard_review.approve_visual_asset_candidate",
            return_value=self.project / "images" / "ref-tool.asset.json",
        ) as approve:
            server.start_action(
                "approve-visual-asset-candidate",
                asset_id="left_arm_tool",
                reference_id="tool_sheet",
                candidate_file="candidate-20260911T130000Z.png",
                reviewer="Test Reviewer",
            )
            self.assertTrue(completed.wait(1))

        self.assertEqual(
            approve.call_args.kwargs["canonical"],
            (self.base / "Project/images/ref-tool.png").resolve(),
        )
        self.assertEqual(approve.call_args.kwargs["reference_id"], "tool_sheet")
        self.assertEqual(server.action_status()["status"], "succeeded")
        server.server_close()

    def test_visual_asset_actions_reject_unbound_reference(self) -> None:
        self.storyboard["project"] = {
            "reference_images": {"tool_sheet": {"output_file": "Project/images/ref.png"}},
            "assets": {"left_arm_tool": {"references": []}},
        }
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(), token="test-token", api_key="key",
        )

        with self.assertRaisesRegex(ReviewRequestError, "not bound"):
            server.start_action(
                "generate-visual-asset-candidate",
                asset_id="left_arm_tool",
                reference_id="tool_sheet",
            )
        server.server_close()

    def test_generate_voice_action_runs_selected_shot_only(self) -> None:
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token",
        )

        with mock.patch(
            "storyboard_review.subprocess.run",
            return_value=SimpleNamespace(
                returncode=0,
                stdout="Dialogue generation complete: 1 generated, 0 reused.",
            ),
        ) as run:
            server.start_action("generate-dialogue", shot_id="shot-01")
            self.assertTrue(completed.wait(1))

        command = run.call_args.args[0]
        self.assertIn("--voices-only", command)
        self.assertEqual(command[-2:], ["--shots", "shot-01"])
        self.assertEqual(server.action_status()["status"], "succeeded")
        server.server_close()

    def test_extracts_previous_shot_final_frame_to_declared_start_image(self) -> None:
        previous_clip = self.project / "clips" / "raw" / "shot-00.mp4"
        previous_clip.parent.mkdir(parents=True)
        previous_clip.write_bytes(b"video")
        target = self.project / "images" / "shot-01.png"
        self.storyboard["shots"][0]["start_image"] = {
            "output_file": "Project/images/shot-01.png",
        }
        self.storyboard["shots"].insert(0, {
            "id": "shot-00",
            "video": {"output_file": "Project/clips/raw/shot-00.mp4"},
        })

        def write_frame(command, **kwargs):
            Path(command[-1]).write_bytes(b"png frame")
            return SimpleNamespace(returncode=0, stdout="")

        with mock.patch("storyboard_review.shutil.which", return_value="/usr/bin/ffmpeg"), \
                mock.patch("storyboard_review.subprocess.run", side_effect=write_frame) as run:
            source, output = extract_previous_final_frame(
                self.storyboard, "shot-01", self.base
            )

        self.assertEqual(source, previous_clip.resolve())
        self.assertEqual(output, target.resolve())
        self.assertEqual(target.read_bytes(), b"png frame")
        command = run.call_args.args[0]
        self.assertIn("-sseof", command)
        self.assertIn("reverse", command)
        self.assertEqual(command[command.index("-frames:v") + 1], "1")
        sidecar = json.loads(
            target.with_suffix(".png.json").read_text(encoding="utf-8")
        )
        self.assertEqual(sidecar["selection"], "final_frame")
        self.assertIsNone(sidecar["source_frame_timestamp_seconds"])
        self.assertEqual(
            sidecar["asset_sha256"], hashlib.sha256(b"png frame").hexdigest()
        )
        self.assertEqual(
            sidecar["source_video_sha256"], hashlib.sha256(b"video").hexdigest()
        )

    def test_extracts_selected_previous_frame_timestamp(self) -> None:
        previous_clip = self.project / "clips" / "raw" / "shot-00.mp4"
        previous_clip.parent.mkdir(parents=True)
        previous_clip.write_bytes(b"video")
        target = self.project / "images" / "shot-01.png"
        self.storyboard["shots"][0]["start_image"] = {
            "output_file": "Project/images/shot-01.png",
        }
        self.storyboard["shots"].insert(0, {
            "id": "shot-00",
            "video": {"output_file": "Project/clips/raw/shot-00.mp4"},
        })

        def write_frame(command, **kwargs):
            Path(command[-1]).write_bytes(b"selected frame")
            return SimpleNamespace(returncode=0, stdout="")

        with mock.patch("storyboard_review.shutil.which", return_value="/usr/bin/ffmpeg"), \
                mock.patch("storyboard_review.subprocess.run", side_effect=write_frame) as run:
            extract_previous_final_frame(
                self.storyboard, "shot-01", self.base, frame_timestamp=2.375
            )

        command = run.call_args.args[0]
        self.assertEqual(command[command.index("-ss") + 1], "2.375000")
        self.assertNotIn("-sseof", command)
        self.assertNotIn("reverse", command)
        sidecar = json.loads(
            target.with_suffix(".png.json").read_text(encoding="utf-8")
        )
        self.assertEqual(sidecar["selection"], "selected_timestamp")
        self.assertEqual(sidecar["source_frame_timestamp_seconds"], 2.375)

    def test_studio_action_extracts_previous_frame_and_refreshes_deck(self) -> None:
        completed = threading.Event()
        render_deck = mock.Mock(side_effect=lambda *args, **kwargs: completed.set())
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=render_deck,
            token="test-token",
        )
        source = self.project / "clips" / "raw" / "shot-00.mp4"
        target = self.project / "images" / "shot-01.png"

        with mock.patch(
            "storyboard_review.extract_previous_final_frame",
            return_value=(source, target),
        ) as extract:
            job = server.start_action(
                "use-previous-final-frame", shot_id="shot-01",
                frame_timestamp=2.375,
            )
            self.assertTrue(completed.wait(1))

        self.assertEqual(job["action"], "use-previous-final-frame")
        self.assertEqual(server.action_status()["status"], "succeeded")
        extract.assert_called_once_with(
            self.storyboard, "shot-01", self.base, 2.375
        )
        render_deck.assert_called_once()
        server.server_close()

    def test_reference_motion_action_uses_fixed_profile_and_refreshes(self) -> None:
        canonical = self.project / "images" / "ref-suite.png"
        canonical.parent.mkdir(parents=True)
        canonical.write_bytes(b"reference")
        self.storyboard["project"]["reference_images"] = {
            "suite": {"output_file": "Project/images/ref-suite.png"}
        }
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token", api_key="secret-key",
        )
        process = mock.Mock()
        process.stdout = io.StringIO(
            "Job submitted: generation-01 (status: queued)\n"
            "[  15s] status: processing\n"
        )
        process.wait.return_value = 0

        with mock.patch(
            "storyboard_review.subprocess.Popen", return_value=process,
        ) as popen:
            server.start_action(
                "generate-reference-motion", reference_id="suite",
                source_image="Project/images/ref-suite.png",
                motion_prompt="Slow lateral dolly right.",
            )
            self.assertTrue(completed.wait(1))

        command = popen.call_args.args[0]
        self.assertEqual(command[command.index("--model") + 1], "minimax/hailuo-3")
        self.assertEqual(command[command.index("--duration") + 1], "5")
        self.assertEqual(command[command.index("--resolution") + 1], "2K")
        self.assertEqual(command[command.index("--aspect-ratio") + 1], "16:9")
        self.assertIn("--no-audio", command)
        self.assertNotIn("secret-key", command)
        self.assertEqual(
            popen.call_args.kwargs["env"]["OPENROUTER_API_KEY"], "secret-key"
        )
        status = server.action_status()
        self.assertEqual(status["status"], "succeeded")
        self.assertIn("status: processing", status["output"])
        records = [
            json.loads(line) for line in
            (self.project / "studio-operations.jsonl").read_text(
                encoding="utf-8"
            ).splitlines()
        ]
        self.assertEqual(
            [record["event"] for record in records],
            ["started", "progress", "progress", "finished"],
        )
        server.server_close()

    def test_reference_version_action_generates_saves_and_refreshes(self) -> None:
        canonical = self.project / "images" / "ref-suite.png"
        canonical.parent.mkdir(parents=True)
        canonical.write_bytes(b"reference")
        identity = self.project / "images" / "ref-cast.png"
        identity.write_bytes(b"identity")
        self.storyboard["project"]["reference_images"] = {
            "suite": {
                "output_file": "Project/images/ref-suite.png",
                "model": "bytedance-seed/seedream-5-0-lite",
                "aspect_ratio": "3:4",
            },
            "cast": {"output_file": "Project/images/ref-cast.png"},
        }
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token", api_key="secret-key",
        )
        process = mock.Mock()
        process.stdout = io.StringIO("Generating image with OpenRouter ...\n")
        process.wait.return_value = 0
        frame = self.project / "images" / "versions" / "references" / \
            "suite" / "frame-20260916T120000Z-123456789abc.png"
        sidecar = frame.with_suffix(".png.json")

        with mock.patch(
            "storyboard_review.subprocess.Popen", return_value=process,
        ) as popen, mock.patch(
            "storyboard_review.save_generated_reference_version",
            return_value=(frame, sidecar),
        ) as save:
            server.start_action(
                "generate-reference-version", reference_id="suite",
                source_image="Project/images/ref-suite.png",
                image_prompt="The same room seen from the doorway.",
                reference_images=["Project/images/ref-cast.png"],
            )
            self.assertTrue(completed.wait(1))

        command = popen.call_args.args[0]
        self.assertEqual(command.count("-i"), 2)
        self.assertEqual(
            command[command.index("-i") + 1], str(canonical.resolve())
        )
        self.assertIn(str(identity.resolve()), command)
        self.assertEqual(
            command[command.index("-m") + 1], "bytedance-seed/seedream-5-0-lite"
        )
        self.assertEqual(command[command.index("--aspect-ratio") + 1], "3:4")
        self.assertEqual(command[command.index("-p") + 1],
                         "The same room seen from the doorway.")
        self.assertNotIn("secret-key", command)
        self.assertEqual(
            popen.call_args.kwargs["env"]["OPENROUTER_API_KEY"], "secret-key"
        )
        save.assert_called_once()
        status = server.action_status()
        self.assertEqual(status["status"], "succeeded")
        self.assertIn("Reference image version saved", status["output"])
        server.server_close()

    def test_reference_version_action_rejects_unregistered_reference(self) -> None:
        canonical = self.project / "images" / "ref-suite.png"
        canonical.parent.mkdir(parents=True)
        canonical.write_bytes(b"reference")
        self.storyboard["project"]["reference_images"] = {
            "suite": {"output_file": "Project/images/ref-suite.png"}
        }
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token", api_key="secret-key",
        )
        outside = self.base / "outside.png"
        outside.write_bytes(b"outside")
        with self.assertRaises(ReviewRequestError) as raised:
            server.start_action(
                "generate-reference-version", reference_id="suite",
                source_image="Project/images/ref-suite.png",
                image_prompt="The same room seen from the doorway.",
                reference_images=["outside.png"],
            )
        self.assertIn("not registered", str(raised.exception))
        server.server_close()

    def test_reference_frame_action_saves_version_and_refreshes(self) -> None:
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token",
        )
        frame = self.project / "images" / "versions" / "references" / \
            "suite" / "frame-20260914T120000Z-123456789abc.png"
        sidecar = frame.with_suffix(".png.json")

        with mock.patch(
            "storyboard_review.extract_reference_frame",
            return_value=(frame, sidecar),
        ) as extract:
            server.start_action(
                "save-reference-frame", reference_id="suite",
                motion_file="motion-20260914T120000Z.mp4",
                frame_timestamp=4.625,
            )
            self.assertTrue(completed.wait(1))

        extract.assert_called_once_with(
            project_dir=self.project,
            reference_id="suite",
            motion_file="motion-20260914T120000Z.mp4",
            timestamp=4.625,
        )
        self.assertEqual(server.action_status()["status"], "succeeded")
        server.server_close()

    def test_studio_action_uses_trusted_video_model_profile(self) -> None:
        self.storyboard["shots"][0]["video"]["duration"] = 8
        self.storyboard_path.write_text(
            json.dumps(self.storyboard), encoding="utf-8"
        )
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token",
        )

        with mock.patch(
            "storyboard_review.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout="clip rendered"),
        ) as run:
            job = server.start_action(
                "render-clips",
                shot_id="shot-01",
                video_model="kwaivgi/kling-v3.0-std",
            )
            self.assertTrue(completed.wait(1))

        command = run.call_args.args[0]
        self.assertEqual(job["video_model"], "kwaivgi/kling-v3.0-std")
        self.assertIn("--video-model", command)
        self.assertIn("kwaivgi/kling-v3.0-std", command)
        self.assertIn("--video-resolution", command)
        self.assertIn("720p", command)
        with self.assertRaisesRegex(ReviewRequestError, "unsupported video model"):
            server.start_action(
                "render-clips", shot_id="shot-01", video_model="untrusted/model"
            )
        with self.assertRaisesRegex(ReviewRequestError, "only valid for render-clips"):
            server.start_action(
                "validate-audio", video_model="kwaivgi/kling-v3.0-std"
            )
        server.server_close()

    def test_studio_clip_dry_run_displays_command_without_refresh(self) -> None:
        self.storyboard["shots"][0]["video"]["duration"] = 8
        self.storyboard["shots"][0]["video"]["end_image"] = (
            "Project/images/shot-01-end.png"
        )
        self.storyboard_path.write_text(
            json.dumps(self.storyboard), encoding="utf-8"
        )
        completed = threading.Event()
        render_deck = mock.Mock()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=render_deck,
            token="test-token",
        )

        def complete_dry_run(*args, **kwargs):
            completed.set()
            return SimpleNamespace(returncode=0, stdout="generate_video.py --dry-run")

        with mock.patch(
            "storyboard_review.subprocess.run", side_effect=complete_dry_run
        ) as run:
            job = server.start_action(
                "dry-run-clips",
                shot_id="shot-01",
                video_model="minimax/hailuo-3",
                video_input_mode="reverse_frame_pair",
            )
            self.assertTrue(completed.wait(1))

        command = run.call_args.args[0]
        self.assertEqual(job["action"], "dry-run-clips")
        self.assertIn("--clips-only", command)
        self.assertIn("--dry-run", command)
        self.assertIn("--video-input-mode", command)
        self.assertIn("reverse_frame_pair", command)
        self.assertEqual(command[-2:], ["--shots", "shot-01"])
        render_deck.assert_not_called()
        server.server_close()

    def test_studio_action_uses_720p_for_veo_fast(self) -> None:
        self.storyboard["shots"][0]["video"]["duration"] = 8
        self.storyboard_path.write_text(
            json.dumps(self.storyboard), encoding="utf-8"
        )
        for model in ("google/veo-3.1-fast",):
            with self.subTest(model=model):
                completed = threading.Event()
                server = StoryboardReviewServer(
                    ("127.0.0.1", 0),
                    storyboard_path=self.storyboard_path,
                    base=self.base,
                    deck_dir=self.deck,
                    selected=None,
                    render_deck=mock.Mock(
                        side_effect=lambda *args, **kwargs: completed.set()
                    ),
                    token="test-token",
                )
                with mock.patch(
                    "storyboard_review.subprocess.run",
                    return_value=SimpleNamespace(
                        returncode=0, stdout="clip rendered"
                    ),
                ) as run:
                    server.start_action(
                        "render-clips", shot_id="shot-01", video_model=model
                    )
                    self.assertTrue(completed.wait(1))

                command = run.call_args.args[0]
                self.assertEqual(
                    command[command.index("--video-model") + 1], model
                )
                self.assertEqual(
                    command[command.index("--video-resolution") + 1], "720p"
                )
                server.server_close()

    def test_studio_action_rejects_incompatible_video_duration(self) -> None:
        self.storyboard["shots"][0]["video"]["duration"] = 10
        self.storyboard_path.write_text(
            json.dumps(self.storyboard), encoding="utf-8"
        )
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=mock.Mock(),
            token="test-token",
        )

        with self.assertRaisesRegex(
            ReviewRequestError,
            r"google/veo-3\.1-fast does not support 10s",
        ):
            server.start_action(
                "render-clips",
                shot_id="shot-01",
                video_model="google/veo-3.1-fast",
            )
        server.server_close()

    def test_studio_action_passes_explicit_api_key_only_in_environment(self) -> None:
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token",
            api_key="test-api-key",
        )

        with mock.patch(
            "storyboard_review.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout="clip rendered"),
        ) as run:
            server.start_action("render-clips", shot_id="shot-01")
            self.assertTrue(completed.wait(1))

        command = run.call_args.args[0]
        self.assertNotIn("test-api-key", command)
        self.assertEqual(
            run.call_args.kwargs["env"]["OPENROUTER_API_KEY"],
            "test-api-key",
        )
        server.server_close()

    def test_studio_action_uses_only_declared_sound_request(self) -> None:
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token",
        )

        with mock.patch(
            "storyboard_review.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout="candidates ready"),
        ) as run:
            job = server.start_action(
                "generate-sound-candidates",
                shot_id="shot-01",
                sound_id="service-chime",
            )
            self.assertTrue(completed.wait(1))

        self.assertEqual(job["sound_id"], "service-chime")
        command = run.call_args.args[0]
        self.assertIn("--generate-sound-candidates", command)
        self.assertEqual(command[-3:], ["service-chime", "--shots", "shot-01"])
        with self.assertRaisesRegex(ReviewRequestError, "unknown sound request"):
            server.start_action(
                "generate-sound-candidates",
                shot_id="shot-01",
                sound_id="not-declared",
            )
        with self.assertRaisesRegex(ReviewRequestError, "no automatic candidate generator"):
            server.start_action(
                "generate-sound-candidates",
                shot_id="shot-01",
                sound_id="city-hum",
            )
        server.server_close()

    def test_studio_approves_only_declared_candidate_to_trusted_target(self) -> None:
        completed = threading.Event()
        candidate = self.project / "audio" / "candidates" / "shot-01-service-chime" / "candidate-01.wav"
        candidate.parent.mkdir(parents=True)
        candidate.write_bytes(b"candidate")
        target = self.project / "audio" / "sfx" / "shot-01-service-chime.wav"
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token",
        )

        with mock.patch("storyboard_review.candidate_duration", return_value=2.0), \
                mock.patch("storyboard_review.approve_candidate", return_value=target.with_suffix(".json")) as approve:
            job = server.start_action(
                "approve-sound-candidate",
                shot_id="shot-01",
                sound_id="service-chime",
                candidate_file="candidate-01.wav",
                trim_start=0.25,
                trim_end=1.75,
                reviewer="Test Reviewer",
            )
            self.assertTrue(completed.wait(1))

        self.assertEqual(job["candidate_file"], "candidate-01.wav")
        self.assertEqual(approve.call_args.kwargs["candidate"], candidate.resolve())
        self.assertEqual(approve.call_args.kwargs["output"], target.resolve())
        self.assertEqual(approve.call_args.kwargs["reviewer"], "Test Reviewer")
        updated = json.loads(self.storyboard_path.read_text(encoding="utf-8"))
        promoted = updated["shots"][0]["audio"]["sfx"][-1]
        self.assertEqual(promoted, {
            "id": "service-chime",
            "file": "Project/audio/sfx/shot-01-service-chime.wav",
            "start_seconds": 0.0,
        })
        with self.assertRaisesRegex(ReviewRequestError, "candidate filename"):
            server.start_action(
                "approve-sound-candidate", shot_id="shot-01",
                sound_id="service-chime", candidate_file="../candidate-01.wav",
                trim_start=0.0, trim_end=2.0, reviewer="Test Reviewer",
            )
        server.server_close()

    def test_studio_action_rejects_unknown_and_concurrent_jobs(self) -> None:
        release = threading.Event()
        started = threading.Event()

        def wait_for_release(*args, **kwargs):
            started.set()
            release.wait(1)
            return SimpleNamespace(returncode=0, stdout="done")

        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=mock.Mock(),
            token="test-token",
        )
        with self.assertRaises(ReviewRequestError):
            server.start_action("run-anything")
        with mock.patch("storyboard_review.subprocess.run", side_effect=wait_for_release):
            server.start_action("generate-images")
            self.assertTrue(started.wait(1))
            with self.assertRaises(ReviewRequestError):
                server.start_action("render-clips")
            release.set()
        server.server_close()

    def test_studio_action_endpoint_rejects_arbitrary_command(self) -> None:
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=mock.Mock(),
            token="test-token",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/api/actions",
                data=json.dumps({"action": "run-anything"}).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "X-Review-Token": "test-token",
                },
            )
            with mock.patch("storyboard_review.subprocess.run") as run, \
                    self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(request)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(raised.exception.code, 400)
        raised.exception.close()
        run.assert_not_called()
        records = [
            json.loads(line) for line in
            (self.project / "studio-operations.jsonl").read_text(
                encoding="utf-8"
            ).splitlines()
        ]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["event"], "rejected")
        self.assertEqual(records[0]["operation"], "run-anything")
        self.assertEqual(records[0]["status"], "failed")
        self.assertIn("unknown studio action", records[0]["output"])

    def test_studio_action_endpoint_rejects_unknown_shot(self) -> None:
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=mock.Mock(),
            token="test-token",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/api/actions",
                data=json.dumps({
                    "action": "render-clips",
                    "shot_id": "missing-shot",
                }).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "X-Review-Token": "test-token",
                },
            )
            with mock.patch("storyboard_review.subprocess.run") as run, \
                    self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(request)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(raised.exception.code, 400)
        raised.exception.close()
        run.assert_not_called()

    def test_studio_action_endpoint_accepts_video_prompt_update(self) -> None:
        prompt = self.project / "prompts" / "shot-01.txt"
        prompt.parent.mkdir(parents=True)
        prompt.write_text("Original description.\n", encoding="utf-8")
        self.storyboard["shots"][0]["video"]["prompt_file"] = \
            "Project/prompts/shot-01.txt"
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        completed = threading.Event()
        server = StoryboardReviewServer(
            ("127.0.0.1", 0), storyboard_path=self.storyboard_path,
            base=self.base, deck_dir=self.deck, selected=None,
            render_deck=mock.Mock(side_effect=lambda *args, **kwargs: completed.set()),
            token="test-token",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/api/actions",
                data=json.dumps({
                    "action": "update-video-prompt",
                    "shot_id": "shot-01",
                    "video_prompt": "Saved through the review API.",
                }).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "X-Review-Token": "test-token",
                },
            )
            with urllib.request.urlopen(request) as response:
                self.assertEqual(response.status, 202)
            self.assertTrue(completed.wait(1))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(
            prompt.read_text(encoding="utf-8"),
            "Saved through the review API.\n",
        )

    def test_studio_action_endpoint_rejects_browser_supplied_sound_prompt(self) -> None:
        server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=mock.Mock(),
            token="test-token",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/api/actions",
                data=json.dumps({
                    "action": "generate-sound-candidates",
                    "shot_id": "shot-01",
                    "sound_id": "service-chime",
                    "prompt": "untrusted browser prompt",
                }).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "X-Review-Token": "test-token",
                },
            )
            with mock.patch("storyboard_review.subprocess.run") as run, \
                    self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(request)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(raised.exception.code, 400)
        raised.exception.close()
        run.assert_not_called()

    def test_review_deck_opens_studio_index(self) -> None:
        fake_server = mock.Mock()
        fake_server.server_port = 8765
        render_deck = mock.Mock()

        with mock.patch("storyboard_review.StoryboardReviewServer", return_value=fake_server), \
                mock.patch("storyboard_review.webbrowser.open") as open_browser:
            serve_review_deck(
                storyboard_path=self.storyboard_path,
                base=self.base,
                deck_dir=self.deck,
                selected=None,
                render_deck=render_deck,
                port=8765,
            )

        render_deck.assert_called_once()
        open_browser.assert_called_once_with(
            "http://127.0.0.1:8765/Project/deck/index.html"
        )


if __name__ == "__main__":
    unittest.main()
