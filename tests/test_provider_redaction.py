import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from shorts_generator import downloader, muapi, transcriber
from shorts_generator.highlights import call_muapi_llm


class ProviderRedactionTests(unittest.TestCase):
    def test_muapi_shape_summary_omits_values(self):
        secret = "SIGNED_URL_TOKEN_abc123"
        summary = muapi.describe_payload_shape({"video_url": secret, "status": "failed"})
        self.assertIn("video_url[str]", summary)
        self.assertNotIn(secret, summary)

    @patch("shorts_generator.muapi._headers", return_value={"x-api-key": "test-only"})
    @patch("shorts_generator.muapi.requests.post")
    def test_muapi_submit_error_does_not_include_response_body(self, post, _headers):
        response = Mock(status_code=403, text="PRIVATE_PROVIDER_RESPONSE")
        post.return_value = response
        with self.assertRaises(muapi.MuAPIError) as error:
            muapi.submit("example", {})
        self.assertNotIn("PRIVATE_PROVIDER_RESPONSE", str(error.exception))

    def test_provider_shape_errors_do_not_echo_payload_values(self):
        secret = "SIGNED_URL_TOKEN_abc123"
        with self.assertRaises(RuntimeError) as download_error:
            downloader._extract_video_url({"debug": secret})
        self.assertNotIn(secret, str(download_error.exception))

        with self.assertRaises(RuntimeError) as transcript_error:
            transcriber._extract_verbose_payload({"debug": secret})
        self.assertNotIn(secret, str(transcript_error.exception))

        with patch("shorts_generator.highlights.muapi.run", return_value={"debug": secret}):
            with self.assertRaises(RuntimeError) as highlight_error:
                call_muapi_llm("test prompt")
        self.assertNotIn(secret, str(highlight_error.exception))

    @patch("shorts_generator.downloader.muapi.run")
    def test_download_logs_hide_youtube_and_signed_media_urls(self, run):
        youtube_url = "https://www.youtube.com/watch?v=private-video"
        media_url = "https://storage.example/video.mp4?token=SIGNED_URL_TOKEN_abc123"
        run.return_value = {"video_url": media_url}
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(downloader.download_youtube(youtube_url), media_url)
        self.assertNotIn(youtube_url, output.getvalue())
        self.assertNotIn("SIGNED_URL_TOKEN_abc123", output.getvalue())


if __name__ == "__main__":
    unittest.main()
