import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from shorts_generator.dashboard import DashboardHandler, OUTPUT_ROOT, _event


class DashboardMetadataTests(unittest.TestCase):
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
        with tempfile.TemporaryDirectory(dir=OUTPUT_ROOT) as output_folder:
            job = {
                "id": "test-job",
                "status": "complete",
                "output_folder": output_folder,
                "options": {"url": "https://www.youtube.com/watch?v=sample"},
                "result": {"shorts": [{
                    "clip_url": str(Path(output_folder) / "clip.mp4"),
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
            saved = json.loads((Path(output_folder) / "upload_metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["clips"][0]["title"], "Edited title")
            self.assertEqual(saved["clips"][0]["hashtags"], ["#Chairs", "#Shorts"])
            self.assertEqual(saved["clips"][0]["selected_thumbnail_hook"], 1)


if __name__ == "__main__":
    unittest.main()
