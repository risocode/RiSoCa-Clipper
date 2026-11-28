import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shorts_generator.local.downloader import _existing_download, _format_for
from shorts_generator.local import transcriber


class ResolutionAwareCacheTests(unittest.TestCase):
    def test_lower_resolution_cache_is_not_reused_for_higher_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            low = Path(tmp) / "source_video123.mp4"
            high = Path(tmp) / "source_video123_1080p.mp4"
            low.touch()
            high.touch()
            with patch("shorts_generator.local.downloader._video_height", side_effect=lambda path: 480 if path == str(low) else 1080):
                self.assertEqual(_existing_download(tmp, "video123", 1080), str(high))
                self.assertIsNone(_existing_download(tmp, "video123", 1440))

    def test_requested_resolution_caps_download(self):
        self.assertIn("height<=1080", _format_for("1080"))
        self.assertIn("height<=720", _format_for("720"))

    def test_transcript_cache_is_shared_by_resolution_variants(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(transcriber, "LOCAL_OUTPUT_DIR", tmp):
            low = transcriber._transcript_cache_path(str(Path(tmp) / "source_video123.mp4"))
            high = transcriber._transcript_cache_path(str(Path(tmp) / "source_video123_1080p.mp4"))
        self.assertEqual(low, high)


if __name__ == "__main__":
    unittest.main()
