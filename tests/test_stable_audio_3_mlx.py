import hashlib
import json
import platform
import sys
import tempfile
import unittest
from pathlib import Path

from stable_audio_3_mlx import (
    DEPENDENCY_VERSIONS,
    INSTALLATION_SCHEMA_VERSION,
    MLX_VERSION,
    PYTHON_VERSION,
    RUNTIME_REVISION,
    WEIGHT_FILES,
    WEIGHT_REPOSITORY,
    WEIGHT_REVISION,
    StableAudio3Error,
    generate_candidates,
    installation_directory,
    load_installation,
    runtime_manifest_sha256,
)
from tools.setup_stable_audio_3_mlx import copy_runtime_source


class StableAudio3InstallationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.cache_root = Path(self.temporary_directory.name)
        self.root = installation_directory(self.cache_root)
        self.runtime = self.root / "runtime"
        (self.runtime / "scripts").mkdir(parents=True)
        (self.runtime / "models" / "mlx").mkdir(parents=True)
        (self.runtime / "scripts" / "sa3_mlx.py").write_text("", encoding="utf-8")
        (self.runtime / "requirements.txt").write_text("mlx>=0.30\n", encoding="utf-8")
        python = self.runtime / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text("", encoding="utf-8")
        weights = []
        for index, remote in enumerate(WEIGHT_FILES):
            name = remote.removeprefix("MLX/")
            path = self.runtime / "models" / "mlx" / name
            data = f"weight-{index}".encode()
            path.write_bytes(data)
            weights.append({
                "path": name,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            })
        manifest = {
            "schema_version": INSTALLATION_SCHEMA_VERSION,
            "runtime_revision": RUNTIME_REVISION,
            "weight_repository": WEIGHT_REPOSITORY,
            "weight_revision": WEIGHT_REVISION,
            "mlx_version": MLX_VERSION,
            "python_version": PYTHON_VERSION,
            "dependencies": DEPENDENCY_VERSIONS,
            "platform": "test-platform",
            "architecture": "test-architecture",
            "runtime": "runtime",
            "python": "runtime/.venv/bin/python",
            "runtime_manifest_sha256": runtime_manifest_sha256(self.runtime),
            "weights": weights,
        }
        (self.root / "manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_loads_pinned_installation(self) -> None:
        installation = load_installation(
            self.cache_root,
            expected_platform="test-platform",
            expected_architecture="test-architecture",
        )

        self.assertEqual(installation.runtime, self.runtime)
        self.assertEqual(installation.python, self.runtime / ".venv" / "bin" / "python")

    def test_rejects_changed_weight(self) -> None:
        (self.runtime / "models" / "mlx" / "dit_sm-sfx_f16.npz").write_bytes(b"changed")

        with self.assertRaisesRegex(StableAudio3Error, "integrity validation"):
            load_installation(
                self.cache_root,
                expected_platform="test-platform",
                expected_architecture="test-architecture",
            )

    def test_generates_deterministic_candidate_set_and_report(self) -> None:
        self._write_fake_python(
            """#!/usr/bin/env python3
import struct, sys, wave
from pathlib import Path
args = sys.argv[2:]
def value(flag): return args[args.index(flag) + 1]
seconds = float(value('--seconds'))
seed = int(value('--seed'))
output = Path(value('--out'))
frames = round(seconds * 44100)
with wave.open(str(output), 'wb') as wav:
    wav.setnchannels(2); wav.setsampwidth(2); wav.setframerate(44100)
    sample = min(30000, seed)
    wav.writeframes(struct.pack('<' + 'h' * frames * 2, *([sample, -sample] * frames)))
"""
        )
        output = self.cache_root / "candidates"

        report_path = generate_candidates(
            prompt="a wooden door latch clicks shut",
            output_dir=output,
            seed=4203,
            candidates=2,
            seconds=1,
            cache_root=self.cache_root,
        )

        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual([item["seed"] for item in report["candidates"]], [4203, 4204])
        self.assertEqual(report["model"]["dit"], "sm-sfx")
        self.assertEqual(report["settings"]["candidate_count"], 2)
        self.assertEqual(report["candidates"][0]["media"]["sample_rate"], 44100)
        self.assertTrue((output / "candidate-01.wav").is_file())
        self.assertFalse(any(output.parent.glob(".candidates-*")))

    def test_removes_partial_set_when_runtime_writes_invalid_wav(self) -> None:
        self._write_fake_python(
            """#!/usr/bin/env python3
import sys
from pathlib import Path
args = sys.argv[2:]
Path(args[args.index('--out') + 1]).write_bytes(b'not a wav')
"""
        )
        output = self.cache_root / "invalid-candidates"

        with self.assertRaisesRegex(StableAudio3Error, "unreadable"):
            generate_candidates(
                prompt="a glass bottle taps a table",
                output_dir=output,
                seed=1,
                candidates=2,
                seconds=1,
                cache_root=self.cache_root,
            )

        self.assertFalse(output.exists())
        self.assertFalse(any(output.parent.glob(".invalid-candidates-*")))

    def _write_fake_python(self, content: str) -> None:
        fake_python = self.runtime / ".venv" / "bin" / "python"
        fake_python.write_text(content, encoding="utf-8")
        fake_python.chmod(0o755)
        manifest_path = self.root / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["runtime_manifest_sha256"] = runtime_manifest_sha256(self.runtime)
        manifest["platform"] = sys.platform
        manifest["architecture"] = platform.machine()
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


class StableAudio3SetupTests(unittest.TestCase):
    def test_copies_model_definitions_but_not_weight_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "source"
            destination = root / "destination"
            (source / "models" / "defs").mkdir(parents=True)
            (source / "models" / "mlx").mkdir()
            (source / "models" / "defs" / "pipeline.py").write_text(
                "model = True\n", encoding="utf-8"
            )
            (source / "models" / "mlx" / "weight.npz").write_bytes(b"weight")

            copy_runtime_source(source, destination)

            self.assertTrue((destination / "models" / "defs" / "pipeline.py").is_file())
            self.assertFalse((destination / "models" / "mlx").exists())


if __name__ == "__main__":
    unittest.main()