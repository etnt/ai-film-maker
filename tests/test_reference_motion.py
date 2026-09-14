import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from reference_motion import (
    ReferenceMotionError,
    extract_reference_frame,
    new_motion_output,
    reference_motion_command,
    resolve_reference_source,
)


class ReferenceMotionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary_directory.name).resolve()
        self.project = self.base / "Project"
        self.canonical = self.project / "images" / "ref-suite.png"
        self.canonical.parent.mkdir(parents=True)
        self.canonical.write_bytes(b"canonical")
        self.storyboard = {"project": {"reference_images": {
            "suite": {"output_file": "Project/images/ref-suite.png"},
        }}}

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_builds_fixed_hailuo_exploration_command(self) -> None:
        command = reference_motion_command(
            python="python3", generator=Path("generate_video.py"),
            source=self.canonical, prompt="Slow lateral dolly right.",
            output=Path("motion.mp4"),
        )
        self.assertEqual(command[command.index("--duration") + 1], "5")
        self.assertEqual(command[command.index("--resolution") + 1], "2K")
        self.assertEqual(command[command.index("--aspect-ratio") + 1], "16:9")
        self.assertEqual(command[command.index("--model") + 1], "minimax/hailuo-3")
        self.assertIn("--no-audio", command)

    def test_resolves_only_canonical_or_versioned_sources(self) -> None:
        self.assertEqual(resolve_reference_source(
            self.storyboard, "suite", None, self.base, self.project
        ), self.canonical)
        with self.assertRaises(ReferenceMotionError):
            resolve_reference_source(
                self.storyboard, "suite", "outside.png", self.base, self.project
            )

    def test_allocates_unique_motion_candidate_names(self) -> None:
        first = new_motion_output(self.project, "suite")
        second = new_motion_output(self.project, "suite")

        self.assertNotEqual(first, second)
        self.assertRegex(
            first.name,
            r"^motion-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}\.mp4$",
        )

    def test_extracts_version_with_provenance(self) -> None:
        motion = self.project / "images/candidates/references/suite/motion/motion-20260914T120000Z.mp4"
        motion.parent.mkdir(parents=True)
        motion.write_bytes(b"motion")

        def write_frame(command, **kwargs):
            Path(command[-1]).write_bytes(b"frame")
            return SimpleNamespace(returncode=0, stdout="")

        with mock.patch("reference_motion.shutil.which", return_value="/usr/bin/ffmpeg"), \
                mock.patch("reference_motion.subprocess.run", side_effect=write_frame) as run:
            frame, sidecar = extract_reference_frame(
                project_dir=self.project, reference_id="suite",
                motion_file=motion.name, timestamp=4.625,
            )

        command = run.call_args.args[0]
        self.assertEqual(command[command.index("-ss") + 1], "4.625000")
        metadata = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertEqual(metadata["reference_id"], "suite")
        self.assertEqual(metadata["source_frame_timestamp_seconds"], 4.625)
        self.assertEqual(metadata["asset_sha256"], hashlib.sha256(b"frame").hexdigest())
        self.assertEqual(frame.read_bytes(), b"frame")


if __name__ == "__main__":
    unittest.main()