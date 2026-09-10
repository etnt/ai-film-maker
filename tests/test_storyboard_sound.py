import tempfile
import unittest
import json
from pathlib import Path
from unittest import mock

from storyboard_sound import (
    SoundRequestError,
    generate_sound_request,
    sound_requests_for_shot,
)
from stable_audio_3_mlx import StableAudio3Error


class StoryboardSoundTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary_directory.name)
        self.project = self.base / "Project"
        self.project.mkdir()
        self.storyboard = {
            "shots": [{
                "id": "shot-01",
                "sound_requests": [
                    {
                        "id": "glass-chime",
                        "kind": "foley",
                        "provider": "stable_audio_3_mlx",
                        "prompt": "a single soft brass service chime",
                        "target_file": "Project/audio/sfx/shot-01-glass-chime.wav",
                        "output_dir": "Project/audio/candidates/shot-01-glass-chime",
                        "duration_seconds": 2,
                        "seed": 4101,
                        "candidate_count": 3,
                    },
                    {
                        "id": "city-hum",
                        "kind": "ambience",
                        "provider": "stable_audio_3_mlx",
                        "prompt": "a continuous muffled casino city hum",
                        "target_file": "Project/audio/ambience/shot-01-city-hum.wav",
                        "output_dir": "Project/audio/candidates/shot-01-city-hum",
                        "duration_seconds": 8,
                        "seed": 4103,
                        "candidate_count": 3,
                    },
                ],
            }]
        }

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_parses_review_only_foley_and_ambience_candidates(self) -> None:
        requests = sound_requests_for_shot(
            self.storyboard,
            "shot-01",
            base=self.base,
            project_dir=self.project,
        )

        self.assertEqual([item.request_id for item in requests], ["glass-chime", "city-hum"])
        self.assertEqual(requests[0].seed, 4101)
        self.assertEqual(requests[1].seed, 4103)

    def test_generates_declared_foley_with_storyboard_settings(self) -> None:
        report = self.project / "audio" / "candidates" / "shot-01-glass-chime" / "report.json"
        with mock.patch(
            "storyboard_sound.generate_candidates", return_value=report
        ) as generate:
            result = generate_sound_request(
                self.storyboard,
                "shot-01",
                "glass-chime",
                base=self.base,
                project_dir=self.project,
            )

        self.assertEqual(result, report.resolve())
        self.assertEqual(generate.call_args.kwargs["prompt"], "a single soft brass service chime")
        self.assertEqual(generate.call_args.kwargs["seed"], 4101)
        self.assertEqual(generate.call_args.kwargs["candidates"], 3)
        self.assertEqual(generate.call_args.kwargs["seconds"], 2.0)

    def test_rejects_unknown_and_external_requests(self) -> None:
        with self.assertRaisesRegex(SoundRequestError, "unknown sound request"):
            generate_sound_request(
                self.storyboard, "shot-01", "missing",
                base=self.base, project_dir=self.project,
            )
        request = self.storyboard["shots"][0]["sound_requests"][1]
        request["provider"] = "external"
        for field in ("output_dir", "duration_seconds", "seed", "candidate_count"):
            request.pop(field)
        with self.assertRaisesRegex(SoundRequestError, "no automatic candidate generator"):
            generate_sound_request(
                self.storyboard, "shot-01", "city-hum",
                base=self.base, project_dir=self.project,
            )

    def test_generates_declared_ambience_layer_with_storyboard_settings(self) -> None:
        report = self.project / "audio" / "candidates" / "shot-01-city-hum" / "report.json"
        with mock.patch(
            "storyboard_sound.generate_candidates", return_value=report
        ) as generate:
            result = generate_sound_request(
                self.storyboard, "shot-01", "city-hum",
                base=self.base, project_dir=self.project,
            )

        self.assertEqual(result, report.resolve())
        self.assertEqual(generate.call_args.kwargs["prompt"], "a continuous muffled casino city hum")
        self.assertEqual(generate.call_args.kwargs["seconds"], 8.0)

    def test_regenerates_with_next_seed_block_and_replaces_only_after_success(self) -> None:
        output_dir = self.project / "audio" / "candidates" / "shot-01-glass-chime"
        output_dir.mkdir(parents=True)
        (output_dir / "candidate-01.wav").write_bytes(b"old")
        (output_dir / "report.json").write_text(json.dumps({
            "settings": {"base_seed": 4101, "candidate_count": 3},
        }), encoding="utf-8")

        def publish_replacement(**kwargs):
            replacement = kwargs["output_dir"]
            replacement.mkdir()
            (replacement / "candidate-01.wav").write_bytes(b"new")
            (replacement / "report.json").write_text("{}", encoding="utf-8")
            return replacement / "report.json"

        with mock.patch(
            "storyboard_sound.generate_candidates", side_effect=publish_replacement
        ) as generate:
            report = generate_sound_request(
                self.storyboard, "shot-01", "glass-chime",
                base=self.base, project_dir=self.project,
            )

        self.assertEqual(report, output_dir.resolve() / "report.json")
        self.assertEqual(generate.call_args.kwargs["seed"], 4104)
        self.assertEqual((output_dir / "candidate-01.wav").read_bytes(), b"new")
        self.assertFalse(any(output_dir.parent.glob(".shot-01-glass-chime-*")))

    def test_failed_regeneration_preserves_current_candidates(self) -> None:
        output_dir = self.project / "audio" / "candidates" / "shot-01-glass-chime"
        output_dir.mkdir(parents=True)
        candidate = output_dir / "candidate-01.wav"
        candidate.write_bytes(b"old")
        (output_dir / "report.json").write_text(json.dumps({
            "settings": {"base_seed": 4101, "candidate_count": 3},
        }), encoding="utf-8")

        with mock.patch(
            "storyboard_sound.generate_candidates",
            side_effect=StableAudio3Error("generation failed"),
        ), self.assertRaisesRegex(SoundRequestError, "generation failed"):
            generate_sound_request(
                self.storyboard, "shot-01", "glass-chime",
                base=self.base, project_dir=self.project,
            )

        self.assertEqual(candidate.read_bytes(), b"old")
        self.assertFalse(any(output_dir.parent.glob(".shot-01-glass-chime-*")))

    def test_rejects_unsafe_output_paths_and_invalid_counts(self) -> None:
        request = self.storyboard["shots"][0]["sound_requests"][0]
        request["output_dir"] = "../outside"
        with self.assertRaisesRegex(SoundRequestError, "inside the storyboard project"):
            sound_requests_for_shot(
                self.storyboard, "shot-01", base=self.base, project_dir=self.project
            )

        request["output_dir"] = "Project/audio/candidates/glass-chime"
        request["candidate_count"] = "three"
        with self.assertRaisesRegex(SoundRequestError, "candidate_count"):
            sound_requests_for_shot(
                self.storyboard, "shot-01", base=self.base, project_dir=self.project
            )


if __name__ == "__main__":
    unittest.main()
