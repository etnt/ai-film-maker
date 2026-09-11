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

    def _write_video(self, path: Path, duration: float = 2, *, audio: bool = False) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        command = [
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
            f"color=c=black:s=320x180:r=24:d={duration:g}",
        ]
        if audio:
            command.extend((
                "-f", "lavfi", "-i", f"sine=frequency=220:duration={duration:g}",
                "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac",
            ))
        else:
            command.append("-an")
        command.extend((
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-y", str(path),
        ))
        subprocess.run(command, check=True)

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
        self.assertEqual(sidecar["dialogue"][1]["speaker"], "speaker")
        self.assertEqual(sidecar["dialogue"][1]["delivery"], "on_screen")
        self.assertIn("-filter_complex", sidecar["ffmpeg_argv"])
        filter_graph = sidecar["ffmpeg_argv"][
            sidecar["ffmpeg_argv"].index("-filter_complex") + 1
        ]
        self.assertIn("apad=whole_dur=2,atrim=duration=2[mix]", filter_graph)

    def test_mixes_timed_sfx_and_invalidates_changed_gain(self) -> None:
        sfx_path = self.base / "audio" / "sfx" / "chair-creak.wav"
        sfx_path.parent.mkdir(parents=True)
        self._write_tone(sfx_path, 0.3, 880)
        self.shot["audio"]["sfx"] = [
            {
                "id": "chair-creak",
                "file": "audio/sfx/chair-creak.wav",
                "start_seconds": 0.6,
                "gain_db": -10.0,
                "fade_in_seconds": 0.01,
                "fade_out_seconds": 0.05,
            }
        ]

        first = build_shot_mix(self.shot, self.base)
        reused = build_shot_mix(self.shot, self.base)
        sidecar = json.loads(first.sidecar_path.read_text(encoding="utf-8"))
        filter_graph = sidecar["ffmpeg_argv"][
            sidecar["ffmpeg_argv"].index("-filter_complex") + 1
        ]

        self.assertFalse(first.reused)
        self.assertTrue(reused.reused)
        self.assertEqual(sidecar["sfx"][0]["id"], "chair-creak")
        self.assertEqual(sidecar["sfx"][0]["start_seconds"], 0.6)
        self.assertEqual(len(sidecar["sfx"][0]["sha256"]), 64)
        self.assertIn("volume=-10dB", filter_graph)
        self.assertIn("afade=t=in:st=0:d=0.01", filter_graph)
        self.assertIn("afade=t=out:st=0.25:d=0.05", filter_graph)
        self.assertIn("adelay=600:all=1", filter_graph)

        self.shot["audio"]["sfx"][0]["gain_db"] = -8.0
        changed = build_shot_mix(self.shot, self.base)

        self.assertFalse(changed.reused)
        changed_sidecar = json.loads(changed.sidecar_path.read_text(encoding="utf-8"))
        self.assertEqual(changed_sidecar["sfx"][0]["gain_db"], -8.0)

        self._write_tone(sfx_path, 0.3, 990)
        changed_source = build_shot_mix(self.shot, self.base)

        self.assertFalse(changed_source.reused)

    def test_applies_reviewable_dialogue_and_sfx_ranges(self) -> None:
        sfx_path = self.base / "audio" / "sfx" / "movement.wav"
        sfx_path.parent.mkdir(parents=True)
        self._write_tone(sfx_path, 0.8, 880)
        self.shot["dialogue"][0].update({"gain_db": -4.0, "end_seconds": 0.5})
        self.shot["audio"]["sfx"] = [{
            "id": "movement",
            "file": "audio/sfx/movement.wav",
            "start_seconds": 0.8,
            "end_seconds": 1.2,
            "gain_db": -8.0,
        }]

        result = build_shot_mix(self.shot, self.base)
        sidecar = json.loads(result.sidecar_path.read_text(encoding="utf-8"))
        filter_graph = sidecar["ffmpeg_argv"][
            sidecar["ffmpeg_argv"].index("-filter_complex") + 1
        ]

        self.assertEqual(sidecar["dialogue"][0]["gain_db"], -4.0)
        self.assertEqual(sidecar["dialogue"][0]["end_seconds"], 0.5)
        self.assertEqual(sidecar["sfx"][0]["end_seconds"], 1.2)
        self.assertIn("volume=-4dB,atrim=duration=0.25,adelay=250", filter_graph)
        self.assertIn("volume=-8dB,atrim=duration=0.4,adelay=800", filter_graph)

    def test_crops_natural_sfx_duration_at_shot_end(self) -> None:
        sfx_path = self.base / "audio" / "sfx" / "room-tone.wav"
        sfx_path.parent.mkdir(parents=True)
        self._write_tone(sfx_path, 1.0, 220)
        self.shot["audio"]["sfx"] = [{
            "id": "room-tone",
            "file": "audio/sfx/room-tone.wav",
            "start_seconds": 1.5,
            "fade_out_seconds": 0.1,
        }]

        result = build_shot_mix(self.shot, self.base)
        sidecar = json.loads(result.sidecar_path.read_text(encoding="utf-8"))
        filter_graph = sidecar["ffmpeg_argv"][
            sidecar["ffmpeg_argv"].index("-filter_complex") + 1
        ]

        self.assertIsNone(sidecar["sfx"][0]["end_seconds"])
        self.assertEqual(sidecar["sfx"][0]["duration_seconds"], 0.5)
        self.assertIn("atrim=duration=0.5", filter_graph)
        self.assertIn("afade=t=out:st=0.4:d=0.1", filter_graph)

    def test_applies_per_layer_acoustic_controls(self) -> None:
        self.shot["dialogue"][0].update({
            "room_size": 40.0,
            "reverb_amount": 35.0,
            "distance": 60.0,
            "position": 50.0,
            "wall_material": 75.0,
        })

        result = build_shot_mix(self.shot, self.base)
        sidecar = json.loads(result.sidecar_path.read_text(encoding="utf-8"))
        filter_graph = sidecar["ffmpeg_argv"][
            sidecar["ffmpeg_argv"].index("-filter_complex") + 1
        ]

        self.assertEqual(sidecar["dialogue"][0]["room_size"], 40.0)
        self.assertEqual(sidecar["dialogue"][0]["reverb_amount"], 35.0)
        self.assertIn("highpass=f=128", filter_graph)
        self.assertIn("lowpass=f=6300", filter_graph)
        self.assertIn("asplit=2[dialogue0dry][dialogue0wetinput]", filter_graph)
        self.assertIn("aecho=0:1:26|52:0.22|0.121", filter_graph)
        self.assertIn("lowpass=f=9625", filter_graph)
        self.assertIn("volume=0.522499[dialogue0wet]", filter_graph)
        self.assertIn("stereotools=balance_out=0.5", filter_graph)

    def test_zero_reverb_amount_keeps_nonzero_room_size_dry(self) -> None:
        self.shot["dialogue"][0].update({
            "room_size": 40.0,
            "reverb_amount": 0.0,
            "wall_material": 75.0,
        })

        result = build_shot_mix(self.shot, self.base)
        sidecar = json.loads(result.sidecar_path.read_text(encoding="utf-8"))
        filter_graph = sidecar["ffmpeg_argv"][
            sidecar["ffmpeg_argv"].index("-filter_complex") + 1
        ]

        self.assertEqual(sidecar["dialogue"][0]["room_size"], 40.0)
        self.assertEqual(sidecar["dialogue"][0]["reverb_amount"], 0.0)
        self.assertNotIn("aecho=", filter_graph)
        self.assertNotIn("dialogue0wet", filter_graph)

    def test_builds_sfx_only_mix_with_explicit_ambience_gain(self) -> None:
        ambience_path = self.base / "audio" / "ambience" / "room.wav"
        sfx_path = self.base / "audio" / "sfx" / "glass.wav"
        ambience_path.parent.mkdir(parents=True)
        sfx_path.parent.mkdir(parents=True)
        self._write_tone(ambience_path, 0.4, 220)
        self._write_tone(sfx_path, 0.2, 880)
        self.shot["dialogue"] = []
        self.shot["audio"].update(
            {
                "ambience_file": "audio/ambience/room.wav",
                "ambience_gain_db": -24.0,
                "ambience_distance": 10.0,
                "sfx": [
                    {
                        "id": "glass",
                        "file": "audio/sfx/glass.wav",
                        "start_seconds": 1.0,
                        "position": -25.0,
                    }
                ],
            }
        )

        result = build_shot_mix(self.shot, self.base)
        sidecar = json.loads(result.sidecar_path.read_text(encoding="utf-8"))
        filter_graph = sidecar["ffmpeg_argv"][
            sidecar["ffmpeg_argv"].index("-filter_complex") + 1
        ]

        self.assertAlmostEqual(probe_media(result.output_path).duration_seconds, 2.0, delta=0.03)
        self.assertEqual(sidecar["dialogue"], [])
        self.assertEqual(sidecar["ambience"]["gain_db"], -24.0)
        self.assertEqual(sidecar["ambience"]["distance"], 10.0)
        self.assertEqual(sidecar["sfx"][0]["position"], -25.0)
        self.assertIn("volume=-24dB", filter_graph)
        self.assertIn("highpass=f=88", filter_graph)
        self.assertIn("lowpass=f=11050", filter_graph)
        self.assertIn("stereotools=balance_out=-0.25", filter_graph)
        self.assertIn("adelay=1000:all=1", filter_graph)

    def test_places_ambience_with_reviewable_start_and_end(self) -> None:
        ambience_path = self.base / "audio" / "ambience" / "room.wav"
        ambience_path.parent.mkdir(parents=True)
        self._write_tone(ambience_path, 0.4, 220)
        self.shot["audio"].update({
            "ambience_file": "audio/ambience/room.wav",
            "ambience_gain_db": -18.0,
            "ambience_start_seconds": 0.3,
            "ambience_end_seconds": 1.7,
        })

        result = build_shot_mix(self.shot, self.base)
        sidecar = json.loads(result.sidecar_path.read_text(encoding="utf-8"))
        filter_graph = sidecar["ffmpeg_argv"][
            sidecar["ffmpeg_argv"].index("-filter_complex") + 1
        ]

        self.assertEqual(sidecar["ambience"]["start_seconds"], 0.3)
        self.assertEqual(sidecar["ambience"]["end_seconds"], 1.7)
        self.assertIn("volume=-18dB,atrim=duration=1.4,adelay=300", filter_graph)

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
        self.assertAlmostEqual(probe.duration_seconds, 2.0, delta=0.1)

    def test_replaces_raw_provider_audio_with_postproduction_mix(self) -> None:
        mix = build_shot_mix(self.shot, self.base)
        raw_video = self.base / self.shot["video"]["output_file"]
        self._write_video(raw_video, audio=True)

        result = mux_shot_video(self.shot, self.base, mix.output_path)

        probe = probe_media(result.output_path)
        sidecar = json.loads(result.sidecar_path.read_text(encoding="utf-8"))
        self.assertEqual(probe.video_streams, 1)
        self.assertEqual(probe.audio_streams, 1)
        self.assertEqual(sidecar["raw_video_audio_streams"], 1)
        self.assertEqual(sidecar["mux_policy_version"], 2)
        self.assertEqual(sidecar["ffmpeg_argv"].count("0:v:0"), 1)
        self.assertNotIn("0:a:0", sidecar["ffmpeg_argv"])

    def test_trims_small_provider_duration_overrun(self) -> None:
        mix = build_shot_mix(self.shot, self.base)
        raw_video = self.base / self.shot["video"]["output_file"]
        self._write_video(raw_video, 2.125, audio=True)

        result = mux_shot_video(self.shot, self.base, mix.output_path)

        probe = probe_media(result.output_path)
        self.assertAlmostEqual(probe.duration_seconds, 2.0, delta=0.1)
        self.assertEqual(probe.video_streams, 1)
        self.assertEqual(probe.audio_streams, 1)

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