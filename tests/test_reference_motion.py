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
    new_generated_version_candidate,
    new_motion_output,
    reference_motion_command,
    reference_version_image_command,
    resolve_reference_source,
    save_generated_reference_version,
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
        self.assertIn("-nostdin", command)
        metadata = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertEqual(metadata["reference_id"], "suite")
        self.assertEqual(metadata["source_frame_timestamp_seconds"], 4.625)
        self.assertEqual(metadata["asset_sha256"], hashlib.sha256(b"frame").hexdigest())
        self.assertEqual(frame.read_bytes(), b"frame")

    def test_builds_multi_reference_image_command(self) -> None:
        reference = self.base / "other.png"
        reference.write_bytes(b"reference")
        command = reference_version_image_command(
            python="python3", generator=Path("generate_image.py"),
            source=self.canonical, references=[reference],
            prompt="The same room from the doorway.", output=Path("frame.png"),
            model="openai/gpt-image-2", aspect_ratio="16:9",
        )
        self.assertEqual(
            command[command.index("-i") + 1], str(self.canonical)
        )
        self.assertEqual(command.count("-i"), 2)
        self.assertEqual(command[command.index("-m") + 1], "openai/gpt-image-2")
        self.assertEqual(
            command[command.index("--aspect-ratio") + 1], "16:9"
        )

    def test_rejects_invalid_reference_image_inputs(self) -> None:
        with self.assertRaises(ReferenceMotionError):
            reference_version_image_command(
                python="python3", generator=Path("generate_image.py"),
                source=self.canonical, references=[],
                prompt="text", output=Path("frame.png"),
                model="openai/gpt-image-2", aspect_ratio="16:9",
            )
        with self.assertRaises(ReferenceMotionError):
            reference_version_image_command(
                python="python3", generator=Path("generate_image.py"),
                source=self.canonical, references=[self.canonical],
                prompt="   ", output=Path("frame.png"),
                model="openai/gpt-image-2", aspect_ratio="16:9",
            )
        with self.assertRaises(ReferenceMotionError):
            reference_version_image_command(
                python="python3", generator=Path("generate_image.py"),
                source=self.canonical, references=[self.canonical],
                prompt="text", output=Path("frame.png"),
                model="openai/gpt-image-2", aspect_ratio="5:4",
            )

    def test_saves_generated_version_with_provenance(self) -> None:
        candidate = new_generated_version_candidate(self.project, "suite")
        self.assertRegex(candidate.name, r"^\.generated-[0-9a-f]{16}\.png$")
        self.assertTrue(candidate.parent.is_dir())
        candidate.write_bytes(b"generated")
        source = self.canonical
        reference = self.base / "other.png"
        reference.write_bytes(b"reference")

        frame, sidecar = save_generated_reference_version(
            project_dir=self.project, reference_id="suite",
            candidate=candidate, source=source, references=[reference],
            prompt="The same room from the doorway.",
            model="openai/gpt-image-2", aspect_ratio="3:4",
        )

        self.assertRegex(
            frame.name, r"^frame-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\.png$"
        )
        self.assertEqual(frame.read_bytes(), b"generated")
        self.assertFalse(candidate.exists())
        metadata = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertEqual(metadata["reference_id"], "suite")
        self.assertEqual(metadata["asset"], frame.relative_to(self.project).as_posix())
        self.assertEqual(
            metadata["asset_sha256"], hashlib.sha256(b"generated").hexdigest()
        )
        self.assertEqual(
            metadata["source_image"], source.relative_to(self.project).as_posix()
        )
        self.assertEqual(metadata["reference_images"], ["../other.png"])
        self.assertEqual(metadata["generation_prompt"], "The same room from the doorway.")
        self.assertEqual(metadata["model"], "openai/gpt-image-2")
        self.assertEqual(metadata["aspect_ratio"], "3:4")

    def test_save_requires_existing_candidate(self) -> None:
        with self.assertRaises(ReferenceMotionError):
            save_generated_reference_version(
                project_dir=self.project, reference_id="suite",
                candidate=self.project / "missing.png", source=self.canonical,
                references=[], prompt="text", model="m", aspect_ratio="16:9",
            )


if __name__ == "__main__":
    unittest.main()