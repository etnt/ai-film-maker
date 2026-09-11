import contextlib
import io
import json
import unittest
import urllib.error
from unittest import mock

import generate_video


class GenerateVideoHttpErrorTests(unittest.TestCase):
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