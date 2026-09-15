import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import generate_image


class GenerateImageTests(unittest.TestCase):
    def test_build_payload_without_reference_is_text_to_image(self) -> None:
        args = generate_image.parse_args([
            "--prompt", "A brass airlock",
            "--output", "airlock.png",
        ])

        payload = generate_image.build_payload(args)

        self.assertEqual(payload["model"], "openai/gpt-image-2")
        self.assertEqual(payload["quality"], "medium")
        self.assertEqual(payload["aspect_ratio"], "16:9")
        self.assertNotIn("input_references", payload)

    def test_build_payload_encodes_each_reference_image(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.png"
            second = Path(directory) / "second.png"
            first.write_bytes(b"\x89PNG\r\n\x1a\nfirst")
            second.write_bytes(b"\x89PNG\r\n\x1a\nsecond")
            args = generate_image.parse_args([
                "--prompt", "Preserve the set",
                "--reference-image", str(first),
                "--reference-image", str(second),
                "--output", "candidate.png",
            ])

            payload = generate_image.build_payload(args)

        self.assertEqual(len(payload["input_references"]), 2)
        self.assertTrue(payload["input_references"][0]["image_url"]["url"].startswith(
            "data:image/png;base64,"
        ))

    def test_dry_run_redacts_image_data_and_needs_no_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            reference = Path(directory) / "source.png"
            reference.write_bytes(b"\x89PNG\r\n\x1a\nsource")
            stdout = io.StringIO()

            with mock.patch.dict("os.environ", {}, clear=True), \
                    contextlib.redirect_stdout(stdout):
                generate_image.main([
                    "--prompt", "Remove the subject",
                    "--reference-image", str(reference),
                    "--output", "candidate.png",
                    "--dry-run",
                ])

        output = stdout.getvalue()
        payload = json.loads(output.split("\nDry run:", 1)[0])
        self.assertEqual(
            payload["input_references"][0]["image_url"]["url"],
            "data:<redacted>",
        )

    def test_existing_output_requires_force_before_submission(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "existing.png"
            output.write_bytes(b"existing")

            with mock.patch("generate_image.post_image") as post, \
                    contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                generate_image.main([
                    "--prompt", "A brass airlock",
                    "--output", str(output),
                    "--api-key", "test-key",
                ])

        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()