import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import shorts_generator.dashboard as dashboard
from shorts_generator.dashboard import DashboardHandler, OUTPUT_ROOT, _event


class DashboardMetadataTests(unittest.TestCase):
    def test_download_file_uses_the_clip_title(self):
        self.assertEqual(
            dashboard._clip_download_name("The Cheap Option / Cost Him Twice", ".mp4"),
            "The Cheap Option - Cost Him Twice.mp4",
        )
        self.assertEqual(dashboard._clip_download_name("  ", ".mp4"), "Clip.mp4")
        self.assertNotIn("/", dashboard._clip_download_name("A / B: C", ".srt"))

    def test_edited_title_replaces_the_saved_hook_title(self):
        clip = {"title": "Old Title", "hook_title": "Old Title", "upload_metadata": {"title": "Old Title", "description": "Keep me"}}
        self.assertEqual(dashboard._edited_hook_title({"title": "  New Title  "}, clip), "New Title")
        self.assertEqual(dashboard._edited_hook_title({}, clip), "Old Title")
        with self.assertRaisesRegex(ValueError, "1-100"):
            dashboard._edited_hook_title({"title": "  "}, clip)
    def test_existing_clip_rerender_uses_current_saved_framing_and_caption_settings(self):
        original = dict(dashboard.RENDER_SETTINGS)
        try:
            dashboard.RENDER_SETTINGS.update({
                "framing": "full_blur", "caption_font_family": "Roboto", "captions": False,
            })
            old_job_options = {
                "provider": "ollama", "model": "qwen3:32b-q8_0", "aspect_ratio": "9:16",
                "framing": "auto", "caption_font_family": "Arial", "captions": True,
            }
            options = dashboard._options_with_current_render_settings(old_job_options)
            self.assertEqual(options["framing"], "full_blur")
            self.assertEqual(options["caption_font_family"], "Roboto")
            self.assertFalse(options["captions"])
            self.assertEqual(options["provider"], "ollama")
            self.assertEqual(options["aspect_ratio"], "9:16")
        finally:
            dashboard.RENDER_SETTINGS.clear()
            dashboard.RENDER_SETTINGS.update(original)

    def test_progress_advances_by_completed_work_and_holds_during_waits(self):
        job = {
            "id": "progress-test",
            "stage": "finding_highlights",
            "status": "finding_highlights",
            "progress": None,
            "overall_progress": 45.0,
            "logs": [],
        }

        _event(job, "finding_highlights", 25, "Completed transcript section one")
        progressed = job["overall_progress"]
        _event(job, "finding_highlights", None, "The model is reviewing the next section")
        self.assertEqual(job["progress"], 25)
        self.assertEqual(job["overall_progress"], progressed)

        _event(job, "rendering", 0, "Starting clip rendering")
        self.assertGreaterEqual(job["overall_progress"], progressed)

    def test_editable_upload_fields_are_saved_to_the_upload_package(self):
        with tempfile.TemporaryDirectory() as root:
            output_root = Path(root)
            output_folder = output_root / "job-folder"
            output_folder.mkdir()
            original_root = dashboard.OUTPUT_ROOT
            try:
                dashboard.OUTPUT_ROOT = output_root
                job = {
                    "id": "test-job",
                    "status": "complete",
                    "output_folder": str(output_folder),
                    "options": {"url": "https://www.youtube.com/watch?v=sample"},
                    "result": {"shorts": [{
                        "clip_url": str(output_folder / "clip.mp4"),
                        "start_time": 5,
                        "end_time": 20,
                        "title": "Original title",
                        "upload_metadata": {},
                    }]},
                }
                handler = object.__new__(DashboardHandler)
                handler._read_json = Mock(return_value={"clips": [{
                    "index": 0,
                    "title": "Edited title",
                    "description": "Edited description",
                    "hashtags": ["#Chairs", "#Shorts"],
                    "thumbnail_hooks": ["Two Bad Chairs", "One Good Chair", "Wheel Snapped Off"],
                    "selected_thumbnail_hook": 1,
                }]})
                response = Mock()
                handler._json = response

                handler._save_upload_metadata(job)

                response.assert_called_once()
                self.assertEqual(response.call_args.args[0], 200)
                saved = json.loads((output_folder / "upload_metadata.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["clips"][0]["title"], "Edited title")
                self.assertEqual(saved["clips"][0]["hashtags"], ["#Chairs", "#Shorts"])
                self.assertEqual(saved["clips"][0]["selected_thumbnail_hook"], 1)
            finally:
                dashboard.OUTPUT_ROOT = original_root


if __name__ == "__main__":
    unittest.main()
