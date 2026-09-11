import json
import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from storyboard_audio import (
    AUDIO_POLICY_VERSION,
    SIDECAR_SCHEMA_VERSION,
    TEXT_POLICY_VERSION,
    AudioErrorCode,
    StoryboardAudioError,
    canonical_synthesis_fingerprint,
    condition_reference_wav,
    generate_dialogue_audio,
    inspect_wav,
    normalize_tts_text,
    plausible_audio_seconds,
    postprocess_dialogue_wav,
    raven_profile_for_storyboard,
    sidecar_matches,
    split_tts_retry_phrases,
    validate_storyboard_audio,
)
from voice_providers import VoiceResult


def write_pcm16_wav(path: Path, frames: int = 2_400) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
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

    def test_voice_over_uses_speaker_without_visual_prompt_text(self) -> None:
        line = self.storyboard["shots"][0]["dialogue"][0]
        line["speaker"] = line.pop("character")
        line["delivery"] = "voice_over"
        (self.base / "prompts" / "shot-01.txt").write_text(
            "A silent figure watches the signal display.\n", encoding="utf-8"
        )

        result = validate_storyboard_audio(self.storyboard, self.base)

        self.assertEqual(result.voice_keys, ("narrator",))

    def test_rejects_ambiguous_speaker_and_invalid_delivery(self) -> None:
        line = self.storyboard["shots"][0]["dialogue"][0]
        line["speaker"] = "narrator"
        line["delivery"] = "internal"

        with self.assertRaises(StoryboardAudioError) as raised:
            validate_storyboard_audio(self.storyboard, self.base)

        messages = "\n".join(str(issue) for issue in raised.exception.issues)
        self.assertIn("exactly one of speaker or character", messages)
        self.assertIn("on_screen, off_screen, or voice_over", messages)

    def test_ignores_unmanaged_shot_without_dialogue_or_audio(self) -> None:
        self.storyboard["shots"].append(
            {
                "id": "shot-02",
                "video": {"duration": 5, "audio": True},
            }
        )

        result = validate_storyboard_audio(self.storyboard, self.base)

        self.assertEqual(result.shot_ids, ("shot-01", "shot-02"))
        self.assertEqual(result.dialogue_count, 1)

    def test_validates_approved_timed_sfx(self) -> None:
        write_pcm16_wav(self.base / "audio" / "sfx" / "chair-creak.wav")
        self.storyboard["shots"][0]["audio"]["ambience_gain_db"] = -24.0
        self.storyboard["shots"][0]["audio"]["sfx"] = [
            {
                "id": "chair-creak",
                "file": "audio/sfx/chair-creak.wav",
                "start_seconds": 0.4,
                "gain_db": -10.0,
                "fade_in_seconds": 0.01,
                "fade_out_seconds": 0.02,
                "room_size": 35.0,
                "reverb_amount": 45.0,
                "distance": 20.0,
                "position": -30.0,
                "wall_material": 70.0,
            }
        ]

        result = validate_storyboard_audio(self.storyboard, self.base)

        self.assertEqual(result.shot_ids, ("shot-01",))

    def test_rejects_malformed_sfx_entries(self) -> None:
        write_pcm16_wav(self.base / "audio" / "sfx" / "chair-creak.wav")
        self.storyboard["shots"][0]["audio"]["sfx"] = [
            {
                "id": "chair-creak",
                "file": "audio/sfx/chair-creak.wav",
                "start_seconds": 5.0,
                "gain_db": 13.0,
                "fade_in_seconds": 0.2,
                "room_size": 101.0,
                "reverb_amount": -1.0,
                "position": -101.0,
                "unknown": True,
            },
            {
                "id": "chair-creak",
                "file": "audio/sfx/missing.wav",
                "start_seconds": 0.0,
                "fade_out_seconds": -1.0,
            },
        ]

        with self.assertRaises(StoryboardAudioError) as raised:
            validate_storyboard_audio(self.storyboard, self.base)

        messages = "\n".join(str(issue) for issue in raised.exception.issues)
        self.assertIn("unknown SFX fields", messages)
        self.assertIn("duplicate SFX id", messages)
        self.assertIn("must begin before the shot ends", messages)
        self.assertIn("between -60 and 12 dB", messages)
        self.assertIn("file does not exist", messages)
        self.assertIn("finite non-negative number", messages)
        self.assertIn("room_size", messages)
        self.assertIn("reverb_amount", messages)
        self.assertIn("position", messages)

    def test_rejects_missing_ambience_and_invalid_gain(self) -> None:
        self.storyboard["shots"][0]["audio"].update(
            {
                "ambience_file": "audio/ambience/missing.wav",
                "ambience_gain_db": -61.0,
            }
        )

        with self.assertRaises(StoryboardAudioError) as raised:
            validate_storyboard_audio(self.storyboard, self.base)

        messages = "\n".join(str(issue) for issue in raised.exception.issues)
        self.assertIn("audio.ambience_file", messages)
        self.assertIn("file does not exist", messages)
        self.assertIn("between -60 and 12 dB", messages)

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
            json.dumps({"schema_version": SIDECAR_SCHEMA_VERSION, "synthesis_fingerprint": "expected"}),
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
        self.storyboard["shots"][0]["dialogue"][0]["delivery"] = "voice_over"
        third = generate_dialogue_audio(
            self.storyboard, self.base, provider, runtime=runtime
        )

        self.assertEqual((first.generated, first.reused), (1, 0))
        self.assertEqual((second.generated, second.reused), (0, 1))
        self.assertEqual((third.generated, third.reused), (1, 0))
        self.assertEqual(len(provider.requests), 2)
        sidecar = json.loads(
            (self.base / "audio" / "dialogue" / "shot-01-line-01.json").read_text()
        )
        self.assertEqual(sidecar["dialogue_id"], "shot-01-line-01")
        self.assertEqual(sidecar["speaker"], "narrator")
        self.assertEqual(sidecar["delivery"], "voice_over")
        self.assertEqual(sidecar["output"]["sample_format"], "pcm_s16le")

    def test_generates_voice_over_with_registered_speaker(self) -> None:
        class FakeProvider:
            def synthesize(self, request):
                write_pcm16_wav(request.output_path)
                return VoiceResult(request.output_path, {})

        line = self.storyboard["shots"][0]["dialogue"][0]
        line["speaker"] = line.pop("character")
        line["delivery"] = "voice_over"
        (self.base / "prompts" / "shot-01.txt").write_text(
            "A silent figure watches the signal display.\n", encoding="utf-8"
        )

        result = generate_dialogue_audio(
            self.storyboard,
            self.base,
            FakeProvider(),
            runtime={
                "engine_revision": "revision-one",
                "onnx_runtime_version": "1.23.2",
                "model_manifest_sha256": "a" * 64,
            },
        )

        sidecar = json.loads(result.output_paths[0].with_suffix(".json").read_text())
        self.assertEqual(sidecar["speaker"], "narrator")
        self.assertEqual(sidecar["delivery"], "voice_over")

    def test_normalizes_visual_quotes_and_splits_at_clauses(self) -> None:
        text = '\u201cDon\u2019t stop," she said; the signal is still clean.'

        normalized = normalize_tts_text(text)
        phrases = split_tts_retry_phrases(normalized, max_chars=28)

        self.assertEqual(normalized, "Don't stop, she said; the signal is still clean.")
        self.assertEqual(phrases, ["Don't stop, she said;", "the signal is still clean."])
        self.assertEqual(plausible_audio_seconds("1234567890"), 5.0)
        self.assertGreaterEqual(TEXT_POLICY_VERSION, 2)
        self.assertGreaterEqual(AUDIO_POLICY_VERSION, 2)

    def test_retries_runaway_output_before_publishing(self) -> None:
        class RetryProvider:
            def __init__(self) -> None:
                self.requests = []

            def synthesize(self, request):
                self.requests.append(request)
                frames = 240_000 if len(self.requests) == 1 else 2_400
                write_pcm16_wav(request.output_path, frames=frames)
                return VoiceResult(request.output_path, {})

        provider = RetryProvider()
        runtime = {
            "engine_revision": "revision-one",
            "onnx_runtime_version": "1.23.2",
            "model_manifest_sha256": "a" * 64,
        }

        result = generate_dialogue_audio(
            self.storyboard, self.base, provider, runtime=runtime
        )

        self.assertEqual(result.generated, 1)
        self.assertEqual(len(provider.requests), 2)
        self.assertFalse(any(self.base.rglob("*.part*")))
        sidecar = json.loads(
            (self.base / "audio" / "dialogue" / "shot-01-line-01.json").read_text()
        )
        self.assertEqual(sidecar["provider_metadata"]["retry_count"], 1)

    def test_trim_and_fade_removes_silence_and_zeroes_edges(self) -> None:
        source = self.base / "source.wav"
        destination = self.base / "processed.wav"
        samples = [0] * 480 + [16_000] * 2_400 + [0] * 480
        with wave.open(str(source), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(24_000)
            output.writeframes(struct.pack(f"<{len(samples)}h", *samples))

        info = postprocess_dialogue_wav(source, destination)

        self.assertLess(info.frame_count, len(samples))
        with wave.open(str(destination), "rb") as result:
            processed = struct.unpack(
                f"<{result.getnframes()}h", result.readframes(result.getnframes())
            )
        self.assertEqual(processed[0], 0)
        self.assertEqual(processed[-1], 0)

    def test_conditions_quiet_reference_without_changing_source(self) -> None:
        source = self.base / "quiet-reference.wav"
        destination = self.base / "conditioned.wav"
        samples = [0] * 480 + [1_000] * 2_400 + [0] * 480
        with wave.open(str(source), "wb") as output:
            output.setnchannels(2)
            output.setsampwidth(2)
            output.setframerate(44_100)
            stereo = [sample for value in samples for sample in (value, value)]
            output.writeframes(struct.pack(f"<{len(stereo)}h", *stereo))
        original = source.read_bytes()

        info = condition_reference_wav(source, destination)

        self.assertEqual(source.read_bytes(), original)
        self.assertLess(info.frame_count, len(samples))
        self.assertEqual(info.sample_rate_hz, 24_000)
        self.assertEqual(info.channels, 1)
        with wave.open(str(destination), "rb") as result:
            conditioned = struct.unpack(
                f"<{result.getnframes()}h", result.readframes(result.getnframes())
            )
        self.assertGreater(max(conditioned), 10_000)

    def test_rejects_severely_clipped_reference(self) -> None:
        source = self.base / "clipped-reference.wav"
        with wave.open(str(source), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(24_000)
            output.writeframes(struct.pack("<2400h", *([32_767] * 2_400)))

        with self.assertRaisesRegex(StoryboardAudioError, "clipped") as raised:
            condition_reference_wav(source, self.base / "conditioned.wav")

        self.assertEqual(raised.exception.issues[0].code, AudioErrorCode.VOICE_INVALID)

    def test_interruption_invalidates_existing_sidecar(self) -> None:
        class InterruptingProvider:
            def synthesize(self, request):
                raise KeyboardInterrupt

        output = self.base / "audio" / "dialogue" / "shot-01-line-01.wav"
        sidecar = output.with_suffix(".json")
        write_pcm16_wav(output)
        sidecar.write_text(
            json.dumps({"schema_version": SIDECAR_SCHEMA_VERSION, "synthesis_fingerprint": "old"}),
            encoding="utf-8",
        )
        runtime = {
            "engine_revision": "revision-one",
            "onnx_runtime_version": "1.23.2",
            "model_manifest_sha256": "a" * 64,
        }

        with self.assertRaises(KeyboardInterrupt):
            generate_dialogue_audio(
                self.storyboard,
                self.base,
                InterruptingProvider(),
                runtime=runtime,
                force=True,
            )

        self.assertFalse(sidecar.exists())
        self.assertFalse(any(self.base.rglob("*.part*")))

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

    def test_default_raven_profile_is_accepted_profile_b(self) -> None:
        self.assertEqual(
            raven_profile_for_storyboard(self.storyboard),
            {
                "precision": "int8",
                "temperature": 0.2,
                "lsd_steps": 4,
                "threads": 0,
                "soften_commas": True,
            },
        )


if __name__ == "__main__":
    unittest.main()