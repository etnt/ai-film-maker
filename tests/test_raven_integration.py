import os
import shutil
import tempfile
import unittest
from pathlib import Path

from storyboard_audio import generate_dialogue_audio, raven_profile_for_storyboard
from voice_providers.pocket_tts_raven import (
    PocketTtsRavenProvider,
    load_raven_installation,
)


@unittest.skipUnless(os.environ.get("RAVEN_TEST_VOICE"), "set RAVEN_TEST_VOICE")
class RavenIntegrationTests(unittest.TestCase):
    def test_managed_batch_synthesizes_then_reuses_sidecar(self) -> None:
        reference_source = Path(os.environ["RAVEN_TEST_VOICE"]).expanduser().resolve()
        self.assertTrue(reference_source.is_file())
        with tempfile.TemporaryDirectory() as temporary_directory:
            base = Path(temporary_directory)
            project = base / "Project"
            voices = project / "voices"
            prompts = project / "prompts"
            voices.mkdir(parents=True)
            prompts.mkdir()
            reference = voices / reference_source.name
            shutil.copyfile(reference_source, reference)
            (prompts / "shot.txt").write_text(
                'Says: "The signal is clean."\n', encoding="utf-8"
            )
            storyboard = {
                "project": {
                    "voices": {
                        "speaker": {
                            "provider": "pocket_tts_raven",
                            "voice_id": "integration-speaker",
                            "reference_audio": f"Project/voices/{reference.name}",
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
                                "text": "The signal is clean.",
                                "output_file": "Project/audio/dialogue/line.wav",
                            }
                        ],
                        "audio": {"mode": "postproduction"},
                        "video": {
                            "audio": False,
                            "duration": 5,
                            "prompt_file": "Project/prompts/shot.txt",
                        },
                    }
                ],
            }
            installation = load_raven_installation()
            provider = PocketTtsRavenProvider(
                installation=installation,
                voices_dir=voices / ".raven-cache",
                settings=raven_profile_for_storyboard(storyboard),
            )
            provider.stage_voice("integration-speaker", reference)
            runtime = {
                "engine_revision": installation.raven_revision,
                "onnx_runtime_version": installation.onnx_runtime_version,
                "model_manifest_sha256": installation.model_manifest_sha256,
            }
            with provider:
                first = generate_dialogue_audio(
                    storyboard,
                    base,
                    provider,
                    runtime=runtime,
                    project_dir=project,
                )
                second = generate_dialogue_audio(
                    storyboard,
                    base,
                    provider,
                    runtime=runtime,
                    project_dir=project,
                )

            self.assertEqual((first.generated, first.reused), (1, 0))
            self.assertEqual((second.generated, second.reused), (0, 1))
            self.assertTrue((project / "audio" / "dialogue" / "line.wav").is_file())
            self.assertTrue((project / "audio" / "dialogue" / "line.json").is_file())


if __name__ == "__main__":
    unittest.main()
