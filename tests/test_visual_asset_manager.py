import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import run_storyboard
from visual_asset_manager import (
    VisualAssetManagerError,
    approve_visual_asset_candidate,
    list_visual_asset_candidates,
)


class VisualAssetManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary_directory.name).resolve()
        self.project = self.base / "Project"
        self.candidate_dir = (
            self.project / "images" / "candidates" / "assets" / "left_arm_tool"
        )
        self.candidate_dir.mkdir(parents=True)
        self.candidate = self.candidate_dir / "candidate-20260911T120000Z.png"
        self.candidate.write_bytes(b"candidate image")
        self.report = self.candidate.with_suffix(".json")
        self.report.write_text(json.dumps({
            "schema_version": 1,
            "asset_id": "left_arm_tool",
            "reference_id": "tool_sheet",
            "created_at": "2026-09-11T12:00:00+00:00",
            "prompt_file": "Project/prompts/ref-tool.txt",
            "model": "openai/gpt-image-2",
            "candidate": {
                "file": self.candidate.name,
                "sha256": hashlib.sha256(self.candidate.read_bytes()).hexdigest(),
                "size": self.candidate.stat().st_size,
            },
        }), encoding="utf-8")
        self.canonical = self.project / "images" / "ref-tool.png"
        self.canonical.parent.mkdir(parents=True, exist_ok=True)
        self.canonical.write_bytes(b"approved version one")

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_lists_reported_candidates_and_ignores_unreported_files(self) -> None:
        (self.candidate_dir / "unreported.png").write_bytes(b"not eligible")

        candidates = list_visual_asset_candidates(
            self.project, "left_arm_tool"
        )

        self.assertEqual([item.path for item in candidates], [self.candidate])
        self.assertEqual(candidates[0].sha256, hashlib.sha256(b"candidate image").hexdigest())

    def test_approval_backs_up_canonical_and_records_reviewer(self) -> None:
        provenance = approve_visual_asset_candidate(
            project_dir=self.project,
            asset_id="left_arm_tool",
            reference_id="tool_sheet",
            candidate_file=self.candidate.name,
            canonical=self.canonical,
            reviewer="Test Reviewer",
        )

        self.assertEqual(self.canonical.read_bytes(), b"candidate image")
        payload = json.loads(provenance.read_text(encoding="utf-8"))
        self.assertEqual(payload["reviewer"], "Test Reviewer")
        self.assertEqual(payload["candidate_sha256"], hashlib.sha256(b"candidate image").hexdigest())
        backup = self.project / payload["previous_version"]
        self.assertEqual(backup.read_bytes(), b"approved version one")

    def test_approval_rejects_tampered_or_unsafe_candidate(self) -> None:
        self.candidate.write_bytes(b"tampered")
        with self.assertRaisesRegex(VisualAssetManagerError, "checksum"):
            approve_visual_asset_candidate(
                project_dir=self.project,
                asset_id="left_arm_tool",
                reference_id="tool_sheet",
                candidate_file=self.candidate.name,
                canonical=self.canonical,
                reviewer="Test Reviewer",
            )

        with self.assertRaisesRegex(VisualAssetManagerError, "filename"):
            approve_visual_asset_candidate(
                project_dir=self.project,
                asset_id="left_arm_tool",
                reference_id="tool_sheet",
                candidate_file="../candidate.png",
                canonical=self.canonical,
                reviewer="Test Reviewer",
            )

    def test_approval_requires_reviewer(self) -> None:
        with self.assertRaisesRegex(VisualAssetManagerError, "reviewer"):
            approve_visual_asset_candidate(
                project_dir=self.project,
                asset_id="left_arm_tool",
                reference_id="tool_sheet",
                candidate_file=self.candidate.name,
                canonical=self.canonical,
                reviewer=" ",
            )

    def test_generation_writes_reported_candidate_without_replacing_canonical(self) -> None:
        prompt = self.project / "prompts" / "ref-tool.txt"
        prompt.parent.mkdir(parents=True)
        prompt.write_text("An inspectable tool reference.", encoding="utf-8")
        storyboard = {
            "project": {
                "reference_images": {
                    "tool_sheet": {
                        "prompt_file": "Project/prompts/ref-tool.txt",
                        "output_file": "Project/images/ref-tool.png",
                        "model": "openai/gpt-image-2",
                        "aspect_ratio": "3:4",
                    },
                },
                "assets": {
                    "left_arm_tool": {
                        "type": "character_prop",
                        "name": "Left-arm tool",
                        "description": "A fixed tool.",
                        "references": [{"ref": "tool_sheet"}],
                    },
                },
            },
            "shots": [],
        }

        def write_candidate(payload, api_key, output, label):
            output.write_bytes(b"new candidate")
            return output

        with mock.patch.object(
            run_storyboard, "post_image", side_effect=write_candidate
        ) as post_image:
            candidate = run_storyboard.generate_visual_asset_candidate(
                storyboard,
                "left_arm_tool",
                "tool_sheet",
                "key",
                self.base,
                now="20260911T130000Z",
            )

        self.assertEqual(self.canonical.read_bytes(), b"approved version one")
        self.assertEqual(candidate.name, "candidate-20260911T130000Z.png")
        report = json.loads(candidate.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(report["asset_id"], "left_arm_tool")
        self.assertEqual(report["reference_id"], "tool_sheet")
        self.assertEqual(report["candidate"]["sha256"], hashlib.sha256(b"new candidate").hexdigest())
        self.assertEqual(post_image.call_args.args[0]["prompt"], "An inspectable tool reference.")

    def test_generation_rejects_reference_not_bound_to_asset(self) -> None:
        storyboard = {
            "project": {
                "reference_images": {
                    "other": {
                        "prompt_file": "Project/prompts/other.txt",
                        "output_file": "Project/images/other.png",
                    },
                },
                "assets": {
                    "left_arm_tool": {
                        "type": "character_prop",
                        "name": "Left-arm tool",
                        "description": "A fixed tool.",
                        "references": [],
                    },
                },
            },
            "shots": [],
        }

        with self.assertRaisesRegex(run_storyboard.VisualAssetError, "not bound"):
            run_storyboard.generate_visual_asset_candidate(
                storyboard, "left_arm_tool", "other", "key", self.base
            )


if __name__ == "__main__":
    unittest.main()