import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from storyboard_audio import generate_dialogue_audio, raven_profile_for_storyboard
from storyboard_media import build_shot_mix, mux_shot_video, probe_media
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
            (prompts / "shot-01.txt").write_text(
                'Says: "The signal is clean."\n', encoding="utf-8"
            )
            (prompts / "shot-02.txt").write_text(
                'Says: "Hold the line."\n', encoding="utf-8"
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
                                "start_seconds": 0.5,
                                "output_file": "Project/audio/dialogue/line-01.wav",
                            }
                        ],
                        "audio": {
                            "mode": "postproduction",
                            "mix_file": "Project/audio/mixes/shot-01.wav",
                            "output_file": "Project/clips/final/shot-01.mp4",
                        },
                        "video": {
                            "audio": False,
                            "duration": 5,
                            "prompt_file": "Project/prompts/shot-01.txt",
                            "output_file": "Project/clips/raw/shot-01.mp4",
                        },
                    },
                    {
                        "id": "shot-02",
                        "dialogue": [
                            {
                                "id": "shot-02-line-01",
                                "character": "speaker",
                                "text": "Hold the line.",
                                "start_seconds": 0.75,
                                "output_file": "Project/audio/dialogue/line-02.wav",
                            }
                        ],
                        "audio": {
                            "mode": "postproduction",
                            "mix_file": "Project/audio/mixes/shot-02.wav",
                            "output_file": "Project/clips/final/shot-02.mp4",
                        },
                        "video": {
                            "audio": False,
                            "duration": 5,
                            "prompt_file": "Project/prompts/shot-02.txt",
                            "output_file": "Project/clips/raw/shot-02.mp4",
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

            self.assertEqual((first.generated, first.reused), (2, 0))
            self.assertEqual((second.generated, second.reused), (0, 2))
            for shot in storyboard["shots"]:
                raw_video = base / shot["video"]["output_file"]
                raw_video.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    [
                        "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "color=c=black:s=320x180:r=24:d=5", "-an", "-c:v",
                        "libx264", "-pix_fmt", "yuv420p", "-y", str(raw_video),
                    ],
                    check=True,
                )
                mix = build_shot_mix(shot, base)
                final = mux_shot_video(shot, base, mix.output_path)
                probe = probe_media(final.output_path)
                self.assertEqual((probe.video_streams, probe.audio_streams), (1, 1))
                self.assertAlmostEqual(probe.duration_seconds, 5, delta=0.1)


if __name__ == "__main__":
    unittest.main()
