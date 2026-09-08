import json
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

from storyboard_audio import AudioErrorCode, StoryboardAudioError
from storyboard_media import build_shot_mix, mux_shot_video, probe_media


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class StoryboardMediaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary_directory.name)
        self.dialogue = self.base / "audio" / "dialogue"
        self.dialogue.mkdir(parents=True)
        self._write_tone(self.dialogue / "line-01.wav", 0.4, 440)
        self._write_tone(self.dialogue / "line-02.wav", 0.5, 660)
        self.shot = {
            "id": "shot-01",
            "dialogue": [
                {
                    "id": "line-01",
                    "character": "speaker",
                    "text": "First.",
                    "start_seconds": 0.25,
                    "output_file": "audio/dialogue/line-01.wav",
                },
                {
                    "id": "line-02",
                    "character": "speaker",
                    "text": "Second.",
                    "start_seconds": 1.0,
                    "output_file": "audio/dialogue/line-02.wav",
                },
            ],
            "audio": {
                "mode": "postproduction",
                "mix_file": "audio/mixes/shot-01.wav",
                "output_file": "clips/final/shot-01.mp4",
            },
            "video": {
                "audio": False,
                "duration": 2,
                "output_file": "clips/raw/shot-01.mp4",
            },
        }

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def _write_tone(self, path: Path, duration: float, frequency: int) -> None:
        sample_rate = 24_000
        frames = round(duration * sample_rate)
        samples = [
            round(8_000 * __import__("math").sin(2 * __import__("math").pi * frequency * i / sample_rate))
            for i in range(frames)
        ]
        with wave.open(str(path), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(sample_rate)
            output.writeframes(struct.pack(f"<{frames}h", *samples))

    def _write_video(self, path: Path, duration: float = 2) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                f"color=c=black:s=320x180:r=24:d={duration:g}", "-an",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-y", str(path),
            ],
            check=True,
        )

    def test_builds_exact_duration_mix_and_reuses_sidecar(self) -> None:
        first = build_shot_mix(self.shot, self.base)
        second = build_shot_mix(self.shot, self.base)

        self.assertFalse(first.reused)
        self.assertTrue(second.reused)
        probe = probe_media(first.output_path)
        self.assertAlmostEqual(probe.duration_seconds, 2.0, delta=0.03)
        self.assertEqual(probe.audio_streams, 1)
        sidecar = json.loads(first.sidecar_path.read_text(encoding="utf-8"))
        self.assertEqual(sidecar["dialogue"][1]["start_seconds"], 1.0)
        self.assertIn("-filter_complex", sidecar["ffmpeg_argv"])

    def test_rejects_overlap_and_tail_overrun(self) -> None:
        self.shot["dialogue"][1]["start_seconds"] = 0.5
        with self.assertRaises(StoryboardAudioError) as overlap:
            build_shot_mix(self.shot, self.base)
        self.assertEqual(overlap.exception.issues[0].code, AudioErrorCode.TIMING_INVALID)

        self.shot["dialogue"][1]["start_seconds"] = 1.6
        with self.assertRaises(StoryboardAudioError) as overrun:
            build_shot_mix(self.shot, self.base)
        self.assertEqual(overrun.exception.issues[0].code, AudioErrorCode.OUTPUT_TOO_LONG)

    def test_does_not_reuse_corrupt_cached_mix(self) -> None:
        first = build_shot_mix(self.shot, self.base)
        first.output_path.write_bytes(b"truncated")

        second = build_shot_mix(self.shot, self.base)

        self.assertFalse(second.reused)
        self.assertAlmostEqual(probe_media(second.output_path).duration_seconds, 2.0, delta=0.03)

    def test_muxes_one_video_and_one_audio_stream(self) -> None:
        mix = build_shot_mix(self.shot, self.base)
        raw_video = self.base / self.shot["video"]["output_file"]
        self._write_video(raw_video)

        result = mux_shot_video(self.shot, self.base, mix.output_path)

        probe = probe_media(result.output_path)
        self.assertEqual(probe.video_streams, 1)
        self.assertEqual(probe.audio_streams, 1)
        self.assertAlmostEqual(probe.duration_seconds, 2.0, delta=0.08)

    def test_rejects_raw_video_with_wrong_duration(self) -> None:
        mix = build_shot_mix(self.shot, self.base)
        raw_video = self.base / self.shot["video"]["output_file"]
        self._write_video(raw_video, 1)

        with self.assertRaises(StoryboardAudioError) as raised:
            mux_shot_video(self.shot, self.base, mix.output_path)

        self.assertEqual(raised.exception.issues[0].code, AudioErrorCode.OUTPUT_TOO_LONG)

    def test_builds_complete_two_shot_dialogue_sequence(self) -> None:
        second = json.loads(json.dumps(self.shot))
        second["id"] = "shot-02"
        second["dialogue"] = [second["dialogue"][1]]
        second["dialogue"][0]["start_seconds"] = 0.4
        second["audio"]["mix_file"] = "audio/mixes/shot-02.wav"
        second["audio"]["output_file"] = "clips/final/shot-02.mp4"
        second["video"]["output_file"] = "clips/raw/shot-02.mp4"

        outputs = []
        for shot in (self.shot, second):
            mix = build_shot_mix(shot, self.base)
            self._write_video(self.base / shot["video"]["output_file"])
            final = mux_shot_video(shot, self.base, mix.output_path)
            outputs.append(probe_media(final.output_path))

        self.assertEqual(len(outputs), 2)
        self.assertTrue(all(item.video_streams == 1 for item in outputs))
        self.assertTrue(all(item.audio_streams == 1 for item in outputs))
        self.assertTrue(all(abs(item.duration_seconds - 2.0) < 0.08 for item in outputs))


if __name__ == "__main__":
    unittest.main()