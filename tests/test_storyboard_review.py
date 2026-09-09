import json
import tempfile
import threading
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


if __name__ == "__main__":
    unittest.main()
