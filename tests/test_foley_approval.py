import json
import shutil
import struct
import tempfile
import unittest
import wave
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest import mock

from approve_foley import parse_args
from foley_approval import (
    APPROVED_ASSET_SCHEMA_VERSION,
    FoleyApprovalError,
    NORMALIZATION_POLICY,
    approve_candidate,
    verify_approved_asset,
)
from stable_audio_3_mlx import CANDIDATE_REPORT_SCHEMA_VERSION, inspect_pcm16_wav


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
class FoleyApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary_directory.name)
        self.candidates = self.base / "audio" / "candidates" / "door"
        self.candidates.mkdir(parents=True)
        self.candidate = self.candidates / "candidate-01.wav"
        self._write_candidate(self.candidate)
        self.report = self.candidates / "report.json"
        self._write_report()
        self.output = self.base / "audio" / "sfx" / "door.wav"

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def _write_candidate(self, path: Path) -> None:
        frames = 88_200
        samples = [1000, -1000] * frames
        with wave.open(str(path), "wb") as output:
            output.setnchannels(2)
            output.setsampwidth(2)
            output.setframerate(44_100)
            output.writeframes(struct.pack(f"<{len(samples)}h", *samples))

    def _write_report(self) -> None:
        media = inspect_pcm16_wav(self.candidate, 2.0)
        payload = {
            "schema_version": CANDIDATE_REPORT_SCHEMA_VERSION,
            "created_at": "2026-09-10T00:00:00+00:00",
            "prompt": "a wooden door latch clicks shut",
            "runtime": {
                "repository": "runtime-repository",
                "revision": "runtime-revision",
                "python_version": "3.11.5",
                "mlx_version": "0.32.2",
                "installation_manifest_sha256": "a" * 64,
            },
            "model": {
                "repository": "model-repository",
                "revision": "model-revision",
                "dit": "sm-sfx",
                "decoder": "same-s",
                "license": "Stability AI Community License",
            },
            "settings": {
                "seconds": 2.0,
                "steps": 8,
                "cfg": 1.0,
                "base_seed": 4203,
                "candidate_count": 1,
                "negative_prompt": None,
                "dit_dtype": "fp16",
            },
            "candidates": [{
                "index": 1,
                "file": self.candidate.name,
                "seed": 4203,
                "elapsed_seconds": 1.0,
                "peak_memory_bytes": None,
                "media": media,
            }],
        }
        self.report.write_text(json.dumps(payload), encoding="utf-8")

    def _approve(self) -> Path:
        return approve_candidate(
            candidate=self.candidate,
            output=self.output,
            trim_start=0.25,
            trim_end=1.75,
            fade_in=0.05,
            fade_out=0.1,
            reviewer="Test Reviewer",
        )

    def test_promotes_normalized_asset_and_verifies_provenance(self) -> None:
        sidecar = self._approve()

        provenance = verify_approved_asset(sidecar)
        with wave.open(str(self.output), "rb") as approved:
            self.assertEqual(approved.getframerate(), 48_000)
            self.assertEqual(approved.getnchannels(), 2)
            self.assertEqual(approved.getsampwidth(), 2)
            self.assertEqual(approved.getnframes(), 72_000)
        self.assertEqual(provenance["normalization"], NORMALIZATION_POLICY)
        self.assertEqual(provenance["selection"]["seed"], 4203)
        self.assertEqual(provenance["output"]["path"], "door.wav")
        self.assertFalse(Path(provenance["source"]["candidate_path"]).is_absolute())

    def test_rejects_changed_source_trim_policy_and_output(self) -> None:
        sidecar = self._approve()
        original_source = self.candidate.read_bytes()
        original_output = self.output.read_bytes()
        original_report = self.report.read_text(encoding="utf-8")
        original_provenance = json.loads(sidecar.read_text(encoding="utf-8"))

        self.candidate.write_bytes(original_source + b"changed")
        with self.assertRaisesRegex(FoleyApprovalError, "source candidate checksum"):
            verify_approved_asset(sidecar)
        self.candidate.write_bytes(original_source)

        self.report.write_text(original_report + " ", encoding="utf-8")
        with self.assertRaisesRegex(FoleyApprovalError, "candidate report checksum"):
            verify_approved_asset(sidecar)
        self.report.write_text(original_report, encoding="utf-8")

        changed = dict(original_provenance)
        changed["edit"] = {**changed["edit"], "trim_start_seconds": 0.5}
        sidecar.write_text(json.dumps(changed), encoding="utf-8")
        with self.assertRaisesRegex(FoleyApprovalError, "fingerprint"):
            verify_approved_asset(sidecar)

        changed = dict(original_provenance)
        changed["normalization"] = {**changed["normalization"], "sample_rate_hz": 44_100}
        sidecar.write_text(json.dumps(changed), encoding="utf-8")
        with self.assertRaisesRegex(FoleyApprovalError, "normalization policy"):
            verify_approved_asset(sidecar)

        changed = dict(original_provenance)
        changed["output"] = {**changed["output"], "duration_seconds": 1.0}
        sidecar.write_text(json.dumps(changed), encoding="utf-8")
        with self.assertRaisesRegex(FoleyApprovalError, "fingerprint"):
            verify_approved_asset(sidecar)

        sidecar.write_text(json.dumps(original_provenance), encoding="utf-8")
        self.output.write_bytes(original_output + b"changed")
        with self.assertRaisesRegex(FoleyApprovalError, "output checksum"):
            verify_approved_asset(sidecar)

    def test_refuses_overwrite_and_leaves_no_partial_publication(self) -> None:
        self.output.parent.mkdir(parents=True)
        self.output.write_bytes(b"existing")

        with self.assertRaisesRegex(FoleyApprovalError, "use --force"):
            self._approve()

        self.assertEqual(self.output.read_bytes(), b"existing")
        self.assertFalse(self.output.with_suffix(".json").exists())
        self.assertFalse(any(self.output.parent.glob(".door-approve-*")))

    def test_force_replaces_existing_asset_and_sidecar(self) -> None:
        self.output.parent.mkdir(parents=True)
        self.output.write_bytes(b"old wav")
        self.output.with_suffix(".json").write_text("old sidecar", encoding="utf-8")

        sidecar = approve_candidate(
            candidate=self.candidate,
            output=self.output,
            trim_start=0.5,
            trim_end=1.5,
            reviewer="Test Reviewer",
            force=True,
        )

        provenance = verify_approved_asset(sidecar)
        self.assertEqual(provenance["edit"]["trim_start_seconds"], 0.5)
        self.assertNotEqual(self.output.read_bytes(), b"old wav")

    def test_failed_ffmpeg_leaves_no_partial_publication(self) -> None:
        failure = mock.Mock(returncode=1, stderr="simulated failure", stdout="")
        with mock.patch("foley_approval.subprocess.run", return_value=failure):
            with self.assertRaisesRegex(FoleyApprovalError, "FFmpeg approval failed"):
                self._approve()

        self.assertFalse(self.output.exists())
        self.assertFalse(self.output.with_suffix(".json").exists())
        self.assertFalse(any(self.output.parent.glob(".door-approve-*")))

    def test_failed_second_publish_restores_existing_pair(self) -> None:
        self.output.parent.mkdir(parents=True)
        sidecar = self.output.with_suffix(".json")
        self.output.write_bytes(b"old wav")
        sidecar.write_text("old sidecar", encoding="utf-8")
        real_replace = __import__("os").replace

        def fail_staged_sidecar(source: str | Path, destination: str | Path) -> None:
            source_path = Path(source)
            if source_path.name == sidecar.name \
                    and source_path.parent.name.startswith(".door-approve-"):
                raise OSError("simulated publication failure")
            real_replace(source, destination)

        with mock.patch("foley_approval.os.replace", side_effect=fail_staged_sidecar):
            with self.assertRaisesRegex(OSError, "simulated publication failure"):
                approve_candidate(
                    candidate=self.candidate,
                    output=self.output,
                    trim_start=0.5,
                    trim_end=1.5,
                    reviewer="Test Reviewer",
                    force=True,
                )

        self.assertEqual(self.output.read_bytes(), b"old wav")
        self.assertEqual(sidecar.read_text(encoding="utf-8"), "old sidecar")
        self.assertFalse(any(self.output.parent.glob(".door-approve-*")))

    def test_rejects_unknown_candidate_report_fields(self) -> None:
        report = json.loads(self.report.read_text(encoding="utf-8"))
        report["unexpected"] = True
        self.report.write_text(json.dumps(report), encoding="utf-8")

        with self.assertRaisesRegex(FoleyApprovalError, "unknown fields"):
            self._approve()

    def test_cli_requires_explicit_review_fields(self) -> None:
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            parse_args(["--candidate", str(self.candidate)])

        args = parse_args([
            "--candidate", str(self.candidate),
            "--trim-start", "0.25",
            "--trim-end", "1.75",
            "--reviewer", "Test Reviewer",
            "--output", str(self.output),
        ])

        self.assertEqual(args.trim_start, 0.25)

    def test_schema_documents_match_runtime_contracts(self) -> None:
        schema_root = Path(__file__).parents[1] / "schemas"
        candidate_schema = json.loads(
            (schema_root / "foley-candidate-report.schema.json").read_text(encoding="utf-8")
        )
        approved_schema = json.loads(
            (schema_root / "foley-approved-asset.schema.json").read_text(encoding="utf-8")
        )

        self.assertEqual(
            candidate_schema["properties"]["schema_version"]["const"],
            CANDIDATE_REPORT_SCHEMA_VERSION,
        )
        self.assertEqual(
            approved_schema["properties"]["schema_version"]["const"],
            APPROVED_ASSET_SCHEMA_VERSION,
        )
        self.assertEqual(
            approved_schema["properties"]["normalization"]["const"],
            NORMALIZATION_POLICY,
        )


if __name__ == "__main__":
    unittest.main()
