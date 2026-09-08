import json
import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from storyboard_audio import (
    AudioErrorCode,
    StoryboardAudioError,
    canonical_synthesis_fingerprint,
    generate_dialogue_audio,
    inspect_wav,
    raven_profile_for_storyboard,
    sidecar_matches,
    validate_storyboard_audio,
)
from voice_providers import VoiceResult


def write_pcm16_wav(path: Path, frames: int = 2_400) -> None:
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(24_000)
        output.writeframes(b"\x00\x00" * frames)


def float32_wav_bytes(samples: tuple[float, ...]) -> bytes:
    data = struct.pack(f"<{len(samples)}f", *samples)
    fmt = struct.pack("<HHIIHH", 3, 1, 24_000, 96_000, 4, 32)
    body = b"fmt " + struct.pack("<I", len(fmt)) + fmt
    body += b"data" + struct.pack("<I", len(data)) + data
    return b"RIFF" + struct.pack("<I", len(body) + 4) + b"WAVE" + body


class StoryboardAudioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary_directory.name)
        (self.base / "voices").mkdir()
        (self.base / "prompts").mkdir()
        write_pcm16_wav(self.base / "voices" / "narrator.wav")
        (self.base / "prompts" / "shot-01.txt").write_text(
            'Says: "The signal is clean."\n', encoding="utf-8"
        )
        self.storyboard = {
            "project": {
                "voices": {
                    "narrator": {
                        "provider": "pocket_tts_raven",
                        "voice_id": "narrator-v1",
                        "reference_audio": "voices/narrator.wav",
                        "consent": {"basis": "owner"},
                        "settings": {
                            "precision": "int8",
                            "temperature": 0.2,
                            "lsd_steps": 4,
                            "threads": 0,
                            "soften_commas": True,
                        },
                    }
                }
            },
            "shots": [
                {
                    "id": "shot-01",
                    "dialogue": [
                        {
                            "id": "shot-01-line-01",
                            "character": "narrator",
                            "text": "The signal is clean.",
                            "start_seconds": 0.5,
                            "output_file": "audio/dialogue/shot-01-line-01.wav",
                        }
                    ],
                    "audio": {"mode": "postproduction"},
                    "video": {
                        "audio": False,
                        "duration": 5,
                        "prompt_file": "prompts/shot-01.txt",
                    },
                }
            ],
        }

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_validates_complete_local_configuration(self) -> None:
        result = validate_storyboard_audio(self.storyboard, self.base)

        self.assertEqual(result.dialogue_count, 1)
        self.assertEqual(result.voice_keys, ("narrator",))
        self.assertEqual(result.shot_ids, ("shot-01",))

    def test_reports_multiple_schema_failures_with_stable_codes(self) -> None:
        line = self.storyboard["shots"][0]["dialogue"][0]
        line["character"] = "missing"
        line["output_file"] = "../outside.wav"
        self.storyboard["shots"][0]["video"]["audio"] = True

        with self.assertRaises(StoryboardAudioError) as raised:
            validate_storyboard_audio(self.storyboard, self.base)

        codes = {issue.code for issue in raised.exception.issues}
        self.assertIn(AudioErrorCode.UNKNOWN_VOICE, codes)
        self.assertIn(AudioErrorCode.UNSAFE_PATH, codes)
        self.assertIn(AudioErrorCode.INVALID_AUDIO_MODE, codes)

    def test_rejects_dialogue_that_drifted_from_prompt(self) -> None:
        self.storyboard["shots"][0]["dialogue"][0]["text"] = "Different words."

        with self.assertRaises(StoryboardAudioError) as raised:
            validate_storyboard_audio(self.storyboard, self.base)

        self.assertIn(
            AudioErrorCode.DIALOGUE_PROMPT_MISMATCH,
            {issue.code for issue in raised.exception.issues},
        )

    def test_rejects_malformed_reference_wav(self) -> None:
        (self.base / "voices" / "narrator.wav").write_bytes(b"not a wav")

        with self.assertRaises(StoryboardAudioError) as raised:
            validate_storyboard_audio(self.storyboard, self.base)

        self.assertIn(
            AudioErrorCode.INVALID_WAV,
            {issue.code for issue in raised.exception.issues},
        )

    def test_rejects_duplicate_native_voice_ids(self) -> None:
        self.storyboard["project"]["voices"]["other"] = {
            **self.storyboard["project"]["voices"]["narrator"],
            "reference_audio": "voices/narrator.wav",
        }

        with self.assertRaisesRegex(StoryboardAudioError, "duplicate voice_id"):
            validate_storyboard_audio(self.storyboard, self.base)

    def test_fingerprint_is_canonical_and_invalidates_dependencies(self) -> None:
        inputs = {
            "sidecar_schema": 1,
            "dialogue_text": "The signal is clean.",
            "voice_id": "narrator-v1",
            "reference_audio_sha256": "a" * 64,
            "engine_revision": "revision-one",
            "onnx_runtime_version": "1.23.2",
            "model_manifest_sha256": "b" * 64,
            "settings": {"temperature_milli": 200, "precision": "int8"},
            "sample_rate_hz": 24_000,
            "output_format": "pcm16-wav",
            "text_policy_version": 1,
            "audio_policy_version": 1,
        }
        reordered = dict(reversed(tuple(inputs.items())))

        fingerprint = canonical_synthesis_fingerprint(inputs)

        self.assertEqual(fingerprint, canonical_synthesis_fingerprint(reordered))
        self.assertNotEqual(
            fingerprint,
            canonical_synthesis_fingerprint({**inputs, "engine_revision": "two"}),
        )

    def test_inspects_pcm16_and_raven_float32_wav(self) -> None:
        pcm_path = self.base / "pcm.wav"
        float_path = self.base / "float.wav"
        write_pcm16_wav(pcm_path)
        float_path.write_bytes(float32_wav_bytes((-0.5, 0.0, 0.5)))

        pcm = inspect_wav(pcm_path)
        raven = inspect_wav(float_path)

        self.assertEqual(pcm.sample_format, "pcm_s16le")
        self.assertEqual(pcm.sample_rate_hz, 24_000)
        self.assertAlmostEqual(pcm.duration_seconds, 0.1)
        self.assertEqual(raven.sample_format, "float32le")
        self.assertEqual(raven.frame_count, 3)

    def test_rejects_non_finite_raven_samples(self) -> None:
        path = self.base / "invalid.wav"
        path.write_bytes(float32_wav_bytes((math.nan,)))

        with self.assertRaises(StoryboardAudioError) as raised:
            inspect_wav(path)

        self.assertEqual(
            raised.exception.issues[0].code, AudioErrorCode.INVALID_WAV
        )

    def test_sidecar_requires_matching_fingerprint_and_audio(self) -> None:
        audio_path = self.base / "line.wav"
        sidecar_path = self.base / "line.json"
        write_pcm16_wav(audio_path)
        sidecar_path.write_text(
            json.dumps({"schema_version": 1, "synthesis_fingerprint": "expected"}),
            encoding="utf-8",
        )

        self.assertTrue(sidecar_matches(audio_path, sidecar_path, "expected"))
        self.assertFalse(sidecar_matches(audio_path, sidecar_path, "stale"))
        audio_path.unlink()
        self.assertFalse(sidecar_matches(audio_path, sidecar_path, "expected"))

    def test_generates_then_reuses_dialogue_sidecar(self) -> None:
        class FakeProvider:
            def __init__(self) -> None:
                self.requests = []

            def synthesize(self, request):
                self.requests.append(request)
                write_pcm16_wav(request.output_path)
                return VoiceResult(
                    output_path=request.output_path,
                    provider_metadata={"duration_seconds": 0.1},
                )

        provider = FakeProvider()
        runtime = {
            "engine_revision": "revision-one",
            "onnx_runtime_version": "1.23.2",
            "model_manifest_sha256": "a" * 64,
        }

        first = generate_dialogue_audio(
            self.storyboard, self.base, provider, runtime=runtime
        )
        second = generate_dialogue_audio(
            self.storyboard, self.base, provider, runtime=runtime
        )

        self.assertEqual((first.generated, first.reused), (1, 0))
        self.assertEqual((second.generated, second.reused), (0, 1))
        self.assertEqual(len(provider.requests), 1)
        sidecar = json.loads(
            (self.base / "audio" / "dialogue" / "shot-01-line-01.json").read_text()
        )
        self.assertEqual(sidecar["dialogue_id"], "shot-01-line-01")
        self.assertEqual(sidecar["character"], "narrator")
        self.assertEqual(sidecar["output"]["sample_format"], "pcm_s16le")

    def test_rejects_mixed_process_profiles(self) -> None:
        self.storyboard["project"]["voices"]["other"] = {
            **self.storyboard["project"]["voices"]["narrator"],
            "voice_id": "other-v1",
            "settings": {"temperature": 0.7},
        }
        self.storyboard["shots"][0]["dialogue"].append(
            {
                "id": "shot-01-line-02",
                "character": "other",
                "text": "signal",
                "start_seconds": 1.0,
                "output_file": "audio/dialogue/shot-01-line-02.wav",
            }
        )

        with self.assertRaisesRegex(StoryboardAudioError, "process-level profile"):
            raven_profile_for_storyboard(self.storyboard)


if __name__ == "__main__":
    unittest.main()