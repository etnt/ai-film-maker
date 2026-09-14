import contextlib
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import generate_video


class GenerateVideoHttpErrorTests(unittest.TestCase):
    def test_build_payload_rejects_hailuo_frame_and_reference_images(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            reference = Path(directory) / "reference.png"
            reference.write_bytes(b"\x89PNG\r\n\x1a\nreference")
            args = generate_video.parse_args([
                "--prompt", "A controlled shot.",
                "--image", str(reference),
                "--reference-image", str(reference),
            ])

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
                generate_video.build_payload(args)

        self.assertIn(
            "cannot combine --image/--last-image with --reference-image",
            stderr.getvalue(),
        )

    def test_build_payload_encodes_inline_reference_images(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            reference = Path(directory) / "reference.png"
            reference.write_bytes(b"\x89PNG\r\n\x1a\nreference")
            args = generate_video.parse_args([
                "--prompt", "A controlled shot.",
                "--reference-image", str(reference),
            ])

            payload = generate_video.build_payload(args)

        self.assertEqual(len(payload["input_references"]), 1)
        self.assertTrue(
            payload["input_references"][0]["image_url"]["url"].startswith(
                "data:image/png;base64,"
            )
        )

    def test_build_payload_rejects_references_for_unsupported_model(self) -> None:
        args = generate_video.parse_args([
            "--prompt", "A controlled shot.",
            "--model", "kwaivgi/kling-v3.0-std",
            "--reference-image", "reference.png",
        ])

        with self.assertRaises(SystemExit):
            generate_video.build_payload(args)

    def test_reports_provider_real_person_privacy_rejection(self) -> None:
        body = json.dumps({
            "error": {
                "message": (
                    "HTTP 400: InputImageSensitiveContentDetected."
                    "PrivacyInformation: input image may contain real person"
                ),
            },
        }).encode("utf-8")
        error = urllib.error.HTTPError(
            "https://openrouter.ai/api/v1/videos",
            400,
            "Bad Request",
            {},
            io.BytesIO(body),
        )
        stderr = io.StringIO()

        with mock.patch("generate_video.urllib.request.urlopen", side_effect=error), \
                contextlib.redirect_stderr(stderr), \
                self.assertRaises(SystemExit):
            generate_video.http_request_json(
                "https://openrouter.ai/api/v1/videos",
                "test-key",
                {"model": "bytedance/seedance-2.0"},
            )

        output = stderr.getvalue()
        self.assertIn("privacy safety filter rejected the input image", output)
        self.assertIn("retrying the same image", output)
        self.assertNotIn("rejected as malformed", output)


if __name__ == "__main__":
    unittest.main()