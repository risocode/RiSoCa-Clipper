import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from shorts_generator.local import downloader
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

    def test_verified_best_available_cache_is_reused_for_same_or_lower_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source_video123_1080p.mp4"
            source.touch()
            source.with_suffix(".request.json").write_text(
                '{"requested_max_height":2160,"source_height":1080}', encoding="utf-8",
            )
            with patch("shorts_generator.local.downloader._video_height", return_value=1080):
                self.assertEqual(_existing_download(tmp, "video123", 2160), str(source))
                self.assertEqual(_existing_download(tmp, "video123", 1080), str(source))
                self.assertIsNone(_existing_download(tmp, "video123", 720))

    def test_requested_resolution_caps_download(self):
        self.assertIn("height<=1080", _format_for("1080"))
        self.assertIn("height<=720", _format_for("720"))

    def test_remote_download_log_does_not_print_the_source_url(self):
        source_url = "https://www.youtube.com/watch?v=video123&si=PRIVATE_SHARE_TOKEN"

        class FakeYDL:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, _url, download):
                self.assert_download = download
                return {"id": "video123", "height": 1080}

            def prepare_filename(self, _info):
                return str(Path(tmp) / "source_video123_1080p.mp4")

        with tempfile.TemporaryDirectory() as tmp:
            fake_ytdlp = SimpleNamespace(YoutubeDL=lambda _options: FakeYDL())
            output = io.StringIO()
            with patch.object(downloader, "_import_ytdlp", return_value=fake_ytdlp), \
                 patch.object(downloader, "_existing_download", return_value=None), \
                 patch.object(downloader, "_video_height", return_value=1080), \
                 patch.object(downloader, "validate_youtube_url", return_value=source_url), \
                 redirect_stdout(output):
                downloader.download_youtube_local(source_url, fmt="1080", out_dir=tmp)
        self.assertNotIn(source_url, output.getvalue())
        self.assertNotIn("PRIVATE_SHARE_TOKEN", output.getvalue())

    def test_auto_whisper_device_uses_ctranslate2_cuda_detection(self):
        from types import SimpleNamespace
        import sys
        fake_runtime = SimpleNamespace(get_cuda_device_count=lambda: 1)
        with patch.object(transcriber, "LOCAL_WHISPER_DEVICE", "auto"), patch.dict(sys.modules, {"ctranslate2": fake_runtime}):
            self.assertEqual(transcriber._resolve_device(), "cuda")

    def test_auto_whisper_device_uses_cpu_when_ctranslate2_has_no_cuda(self):
        from types import SimpleNamespace
        import sys
        fake_runtime = SimpleNamespace(get_cuda_device_count=lambda: 0)
        with patch.object(transcriber, "LOCAL_WHISPER_DEVICE", "auto"), patch.dict(sys.modules, {"ctranslate2": fake_runtime}):
            self.assertEqual(transcriber._resolve_device(), "cpu")

    def test_transcript_cache_is_shared_by_resolution_variants(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(transcriber, "LOCAL_OUTPUT_DIR", tmp):
            low = transcriber._transcript_cache_path(str(Path(tmp) / "source_video123.mp4"))
            high = transcriber._transcript_cache_path(str(Path(tmp) / "source_video123_1080p.mp4"))
        self.assertEqual(low, high)


if __name__ == "__main__":
    unittest.main()
