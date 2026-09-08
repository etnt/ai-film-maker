import importlib.util
import math
import struct
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("run_smoke_test.py")
SPEC = importlib.util.spec_from_file_location("raven_phase0", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def wav_bytes(format_code: int, bits: int, sample_rate: int, samples: bytes) -> bytes:
    channels = 1
    block_align = channels * bits // 8
    byte_rate = sample_rate * block_align
    fmt = struct.pack(
        "<HHIIHH", format_code, channels, sample_rate, byte_rate, block_align, bits
    )
    body = b"fmt " + struct.pack("<I", len(fmt)) + fmt
    body += b"data" + struct.pack("<I", len(samples)) + samples
    return b"RIFF" + struct.pack("<I", len(body) + 4) + b"WAVE" + body


class InspectWavTests(unittest.TestCase):
    def test_accepts_raven_float32_output(self) -> None:
        samples = struct.pack("<fff", -0.5, 0.0, 0.5)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "output.wav"
            path.write_bytes(wav_bytes(3, 32, 24_000, samples))

            result = MODULE.inspect_wav(path)

        self.assertEqual(result["sample_format"], "float")
        self.assertEqual(result["sample_rate_hz"], 24_000)
        self.assertEqual(result["frame_count"], 3)

    def test_rejects_non_finite_float_output(self) -> None:
        samples = struct.pack("<f", math.nan)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "output.wav"
            path.write_bytes(wav_bytes(3, 32, 24_000, samples))

            with self.assertRaisesRegex(MODULE.SmokeTestError, "non-finite"):
                MODULE.inspect_wav(path)


class ProfileParserTests(unittest.TestCase):
    def test_extracts_current_raven_timing_labels(self) -> None:
        profile = """
Loading (precision=int8, threads=5)...
  Loaded in 0.29s
  2.42s audio in 0.72s (RTFx: 3.35x)
  First chunk latency: 619ms
"""

        self.assertEqual(MODULE.parse_first_audio_millis(profile), 619.0)
        self.assertEqual(
            MODULE.parse_profile_seconds(
                profile, r"Loaded\s+in\s+(\d+(?:\.\d+)?)\s*s"
            ),
            0.29,
        )
        self.assertEqual(
            MODULE.parse_profile_seconds(
                profile, r"audio\s+in\s+(\d+(?:\.\d+)?)\s*s"
            ),
            0.72,
        )


if __name__ == "__main__":
    unittest.main()