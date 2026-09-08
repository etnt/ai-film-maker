import contextlib
import io
import json
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import run_storyboard


class RunStoryboardDialogueTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary_directory.name)
        self.project = self.base / "Project"
        (self.project / "voices").mkdir(parents=True)
        (self.project / "prompts").mkdir()
        with wave.open(str(self.project / "voices" / "voice.wav"), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(24_000)
            output.writeframes(b"\x00\x00" * 2_400)
        (self.project / "prompts" / "shot.txt").write_text(
            'Says: "Ready."\n', encoding="utf-8"
        )
        self.storyboard_path = self.project / "storyboard.json"
        self.storyboard = {
            "project": {
                "voices": {
                    "speaker": {
                        "provider": "pocket_tts_raven",
                        "voice_id": "speaker-v1",
                        "reference_audio": "Project/voices/voice.wav",
                        "consent": {"basis": "owner"},
                    }
                }
            },
            "shots": [
                {
                    "id": "shot-01",
                    "dialogue": [
                        {
                            "id": "shot-01-line-01",
                            "character": "speaker",
                            "text": "Ready.",
                            "output_file": "Project/audio/dialogue/line.wav",
                        }
                    ],
                    "audio": {"mode": "postproduction"},
                    "video": {
                        "audio": False,
                        "duration": 3,
                        "prompt_file": "Project/prompts/shot.txt",
                    },
                }
            ],
        }
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_validate_dialogue_needs_no_openrouter_key(self) -> None:
        output = io.StringIO()
        with mock.patch.dict("os.environ", {}, clear=True), contextlib.redirect_stdout(output):
            run_storyboard.main(
                [
                    "--storyboard",
                    str(self.storyboard_path),
                    "--base-dir",
                    str(self.base),
                    "--validate-dialogue",
                ]
            )

        self.assertIn("1 dialogue line", output.getvalue())
        self.assertIn("1 voice", output.getvalue())

    def test_validate_dialogue_reports_unknown_selected_shot(self) -> None:
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as raised:
            run_storyboard.main(
                [
                    "--storyboard",
                    str(self.storyboard_path),
                    "--base-dir",
                    str(self.base),
                    "--validate-dialogue",
                    "--shots",
                    "missing-shot",
                ]
            )

        self.assertEqual(raised.exception.code, 1)
        self.assertIn("unknown shot id", errors.getvalue())

    def test_voices_only_needs_no_openrouter_key_and_stages_one_batch(self) -> None:
        installation = SimpleNamespace(
            raven_revision="revision",
            onnx_runtime_version="1.23.2",
            model_manifest_sha256="a" * 64,
        )
        provider = mock.MagicMock()
        provider.base_url = None
        provider.__enter__.return_value = provider
        generation = SimpleNamespace(generated=1, reused=0)
        output = io.StringIO()
        with (
            mock.patch.dict("os.environ", {}, clear=True),
            mock.patch.object(run_storyboard, "load_raven_installation", return_value=installation),
            mock.patch.object(run_storyboard, "PocketTtsRavenProvider", return_value=provider),
            mock.patch.object(run_storyboard, "generate_dialogue_audio", return_value=generation),
            contextlib.redirect_stdout(output),
        ):
            run_storyboard.main(
                [
                    "--storyboard", str(self.storyboard_path),
                    "--base-dir", str(self.base),
                    "--voices-only",
                ]
            )

        provider.stage_voice.assert_called_once_with(
            "speaker-v1", (self.project / "voices" / "voice.wav").resolve()
        )
        self.assertIn("1 generated, 0 reused", output.getvalue())


if __name__ == "__main__":
    unittest.main()