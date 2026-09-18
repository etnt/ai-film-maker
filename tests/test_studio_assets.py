"""Studio Assets page, asset actions, and asset-migration tests."""

from __future__ import annotations

import base64
import json
import struct
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from migrate_project import ensure_migrated
from studio.pages.assets import create_assets_page
from studio.pages.images import create_images_page
from storyboard_review import StoryboardReviewServer
from studio_actions.images import ImageLibraryError, validate_image_action


def _wav_bytes() -> bytes:
    data = b"\x00\x00" * 8
    header = (
        b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16)
        + b"data" + struct.pack("<I", len(data))
    )
    return header + data


def _wav_data_url() -> str:
    return ("data:audio/wav;base64,"
            + base64.b64encode(_wav_bytes()).decode("ascii"))


def _storyboard_with_assets() -> dict:
    return {
        "project": {
            "title": "Test Project",
            "assets": {
                "jason": {
                    "kind": "character",
                    "description": "A gambler.",
                    "images": ["Project/images/jason.png"],
                    "voice": {"provider": "pocket_tts_raven",
                              "reference_audio": "voices/jason.wav",
                              "settings": {}},
                },
                "gun": {"kind": "item", "description": "A pistol.",
                        "images": []},
            },
        },
        "shots": [],
    }


class AssetsPageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.deck = self.base / "Project" / "deck"
        self.deck.mkdir(parents=True)
        image = self.base / "Project" / "images" / "jason.png"
        image.parent.mkdir(parents=True)
        image.write_bytes(b"png")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_read_only_deck_renders_cards_without_details(self) -> None:
        output = create_assets_page(
            _storyboard_with_assets(), self.base, self.deck)
        html = output.read_text(encoding="utf-8")
        self.assertEqual(html.count('class="asset-card"'), 2)
        self.assertNotIn("data-detail-for", html)
        self.assertNotIn("create-form", html)

    def test_review_deck_renders_details_voices_and_controls(self) -> None:
        output = create_assets_page(
            _storyboard_with_assets(), self.base, self.deck, "token-1")
        html = output.read_text(encoding="utf-8")
        self.assertEqual(html.count("data-detail-for"), 2)
        self.assertEqual(html.count("voice-block"), 1)
        self.assertIn("generate-asset-image", html)
        self.assertIn("bind-voice", html)
        self.assertIn("test-voice", html)
        self.assertIn("create-form", html)
        # The page script must be wrapped in a <script> element, not left
        # as visible page text.
        self.assertEqual(html.count("<script>"), 1)
        self.assertEqual(html.count("</script>"), 1)
        self.assertIn("const studioToken", html)

    def test_images_page_lists_asset_identity_refs(self) -> None:
        storyboard = _storyboard_with_assets()
        storyboard["project"]["images"] = {
            "jason-key": {"file": "images/jason.png",
                          "caption": "Key art", "aspect_ratio": "16:9"},
        }
        output = create_images_page(storyboard, self.base, self.deck, "token-1")
        html = output.read_text(encoding="utf-8")
        self.assertIn('data-value="@jason"', html)
        self.assertIn("asset-ref", html)
        self.assertEqual(html.count("<script>"), 1)
        self.assertEqual(html.count("</script>"), 1)



class AssetActionServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.project = self.base / "Project"
        self.deck = self.project / "deck"
        self.deck.mkdir(parents=True)
        self.storyboard_path = self.project / "storyboard.json"
        self.storyboard_path.write_text(
            json.dumps(_storyboard_with_assets()), encoding="utf-8")
        self.server = StoryboardReviewServer(
            ("127.0.0.1", 0),
            storyboard_path=self.storyboard_path,
            base=self.base,
            deck_dir=self.deck,
            selected=None,
            render_deck=mock.Mock(),
            token="test-token",
        )
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def _url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.server.server_port}{path}"

    def _run_action(self, payload: dict) -> dict:
        request = urllib.request.Request(
            self._url("/api/actions"),
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Review-Token": "test-token",
            },
        )
        with urllib.request.urlopen(request) as response:
            self.assertEqual(response.status, 202)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            status_request = urllib.request.Request(
                self._url("/api/actions/current"),
                headers={"X-Review-Token": "test-token"},
            )
            with urllib.request.urlopen(status_request) as response:
                job = json.loads(response.read())
            if job.get("status") != "running":
                return job
            time.sleep(0.05)
        self.fail("action did not finish in time")

    def _run_action_expect_error(self, payload: dict) -> str:
        request = urllib.request.Request(
            self._url("/api/actions"),
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Review-Token": "test-token",
            },
        )
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request)
        self.assertEqual(raised.exception.code, 400)
        body = raised.exception.read().decode("utf-8")
        raised.exception.close()
        return json.loads(body).get("error", "")

    def test_create_asset_persists_asset(self) -> None:
        job = self._run_action({
            "action": "create-asset", "asset_id": "wallet",
            "kind": "item", "description": "A worn leather wallet.",
        })
        self.assertEqual(job["status"], "succeeded")
        persisted = json.loads(self.storyboard_path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["project"]["assets"]["wallet"]["kind"],
                         "item")

    def test_bind_voice_rejects_items(self) -> None:
        error = self._run_action_expect_error({
            "action": "bind-voice", "asset_id": "gun",
            "voice_audio_data": _wav_data_url(),
        })
        self.assertIn("only characters can carry a voice", error)

    def test_bind_voice_stores_reference_audio(self) -> None:
        job = self._run_action({
            "action": "bind-voice", "asset_id": "jason",
            "voice_audio_data": _wav_data_url(),
        })
        self.assertEqual(job["status"], "succeeded", job["output"])
        persisted = json.loads(self.storyboard_path.read_text(encoding="utf-8"))
        voice = persisted["project"]["assets"]["jason"]["voice"]
        self.assertTrue(voice["reference_audio"].startswith(
            "Project/voices/jason"))
        self.assertTrue((self.base / voice["reference_audio"]).is_file())

    def test_unknown_asset_fails_cleanly(self) -> None:
        error = self._run_action_expect_error({
            "action": "update-asset", "asset_id": "ghost",
            "description": "Nothing.",
        })
        self.assertIn("unknown asset", error)



class AssetMigrationTests(unittest.TestCase):
    def test_stale_v2_project_self_heals_assets_and_voices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            storyboard = {
                "project": {
                    "schema_version": 2,
                    "characters": {"jason_dinalt": "A gambler."},
                    "voices": {
                        "jason": {
                            "provider": "pocket_tts_raven",
                            "reference_audio": "voices/jason.wav",
                            "consent": {"basis": "owner"},
                            "settings": {"temperature": 0.2},
                        },
                    },
                    "assets": {
                        "kerk_left_arm_gun": {
                            "type": "character_prop",
                            "description": "A gun.",
                            "references": [],
                        },
                    },
                    "images": {},
                },
                "shots": [],
            }
            storyboard_path = project / "storyboard.json"
            storyboard_path.write_text(
                json.dumps(storyboard), encoding="utf-8")

            migrated = ensure_migrated(storyboard, project)
            assets = migrated["project"]["assets"]
            self.assertEqual(assets["jason_dinalt"]["kind"], "character")
            self.assertEqual(assets["jason_dinalt"]["description"],
                             "A gambler.")
            self.assertEqual(
                assets["jason_dinalt"]["voice"]["reference_audio"],
                "voices/jason.wav")
            self.assertNotIn("consent", assets["jason_dinalt"]["voice"])
            self.assertEqual(assets["kerk_left_arm_gun"]["kind"], "item")

            persisted = json.loads(
                storyboard_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted["project"]["assets"], assets)

            # Idempotent: re-running does not duplicate or change assets.
            again = ensure_migrated(
                json.loads(storyboard_path.read_text(encoding="utf-8")),
                project)
            self.assertEqual(again["project"]["assets"], assets)


class MotionValidationTests(unittest.TestCase):
    """Regression: generate-motion must receive the client's motion_prompt."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.project = self.base / "Project"
        self.project.mkdir()
        image = self.base / "Project" / "images" / "jason.png"
        image.parent.mkdir(parents=True)
        image.write_bytes(b"png")
        self.server = SimpleNamespace(
            api_key="key", base=self.base,
            storyboard_path=self.project / "storyboard.json")
        self.storyboard = {
            "project": {"images": {"jason": {
                "file": "Project/images/jason.png",
                "caption": "Key art", "aspect_ratio": "16:9"}}},
            "shots": [],
        }
        self.server.storyboard_path.write_text(
            json.dumps(self.storyboard), encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_generate_motion_uses_motion_prompt(self) -> None:
        plan = validate_image_action(
            self.server, "generate-motion", image_id="jason",
            motion_prompt="Orbit left around the subject.")
        self.assertEqual(plan["kind"], "subprocess")
        command = plan["command"]
        prompt = command[command.index("--prompt") + 1]
        self.assertEqual(prompt, "Orbit left around the subject.")

    def test_generate_motion_rejects_blank_prompt(self) -> None:
        with self.assertRaises(ImageLibraryError) as raised:
            validate_image_action(
                self.server, "generate-motion", image_id="jason",
                motion_prompt="   ")
        self.assertIn("motion prompt must contain", str(raised.exception))

    def test_generate_motion_requires_prompt_when_missing(self) -> None:
        # Regression: the dispatcher used to pass the create-image
        # image_prompt field (None) instead of motion_prompt, so every
        # generate-motion action failed regardless of the typed prompt.
        with self.assertRaises(ImageLibraryError) as raised:
            validate_image_action(
                self.server, "generate-motion", image_id="jason",
                motion_prompt=None)
        self.assertIn("motion prompt must contain", str(raised.exception))


if __name__ == "__main__":
    unittest.main()


