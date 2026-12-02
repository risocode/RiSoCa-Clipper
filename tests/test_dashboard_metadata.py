import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import shorts_generator.dashboard as dashboard
from shorts_generator.dashboard import DashboardHandler, OUTPUT_ROOT, _event


class DashboardMetadataTests(unittest.TestCase):
    def test_clip_filename_keeps_the_title_only(self):
        self.assertEqual(
            dashboard._clip_filename(Path(r"D:\Clips\44 - Quickly Turn Off the Radio_spoken_f68aed_edit_48bbc7.mp4")).name,
            "44 - Quickly Turn Off the Radio.mp4",
        )
        self.assertEqual(
            dashboard._clip_filename(Path(r"D:\Clips\02 - Near Spin Leads To Epic Flip_edit_d9927a.mp4")).name,
            "02 - Near Spin Leads To Epic Flip.mp4",
        )
        self.assertEqual(dashboard._clip_filename(Path(r"D:\Clips\01 - Insane Last Lap Tire Snag.mp4")).name, "01 - Insane Last Lap Tire Snag.mp4")

    def test_a_new_render_replaces_the_previous_clip_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            previous = root / "01 - Clip.mp4"
            previous.write_bytes(b"old")
            previous.with_suffix(".srt").write_text("old", encoding="utf-8")
            previous.with_suffix(".ass").write_text("old", encoding="utf-8")
            current = root / "01 - Clip_edit_abc123.mp4"
            current.write_bytes(b"new")
            current.with_suffix(".srt").write_text("new", encoding="utf-8")
            dashboard._remove_replaced_clip_files(previous, current)
            self.assertFalse(previous.exists())
            self.assertFalse(previous.with_suffix(".srt").exists())
            self.assertFalse(previous.with_suffix(".ass").exists())
            self.assertEqual(current.read_bytes(), b"new")
            self.assertEqual(current.with_suffix(".srt").read_text(encoding="utf-8"), "new")
            dashboard._remove_replaced_clip_files(current, current)
            self.assertTrue(current.exists())

    def test_download_file_uses_the_clip_title(self):
        self.assertEqual(
            dashboard._clip_download_name("The Cheap Option / Cost Him Twice", ".mp4"),
            "The Cheap Option - Cost Him Twice.mp4",
        )
        self.assertEqual(dashboard._clip_download_name("  ", ".mp4"), "Clip.mp4")
        self.assertNotIn("/", dashboard._clip_download_name("A / B: C", ".srt"))

    def test_uploaded_clips_stay_out_of_the_title_refresh(self):
        uploaded = {"upload_metadata": {"youtube_video_id": "abc12345678", "youtube_status": "scheduled", "title": "Already Sent"}}
        waiting = {"title": "Hidden Mechanics In GTA 6", "upload_metadata": {"youtube_status": "ready", "title": "Hidden Mechanics In GTA 6"}}
        self.assertFalse(dashboard._clip_needs_title_refresh(uploaded))
        self.assertTrue(dashboard._clip_needs_title_refresh(waiting))
        self.assertEqual(dashboard._saved_clip_title(waiting), "Hidden Mechanics In GTA 6")
        job = {
            "id": "screenjob",
            "status": "complete",
            "result": {"shorts": [
                waiting | {"start_time": 1, "end_time": 20},
                uploaded | {"start_time": 0, "end_time": 12},
            ]},
        }
        dashboard.JOBS["screenjob"] = job
        try:
            targets = dashboard._title_refresh_targets([
                {"job_id": "screenjob", "index": 0, "title": "Typed Title", "start": 2, "end": 18, "branding_mode": "retain"},
                {"job_id": "screenjob", "index": 1, "title": "Leave the uploaded clip"},
            ])
        finally:
            dashboard.JOBS.pop("screenjob", None)
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0][2], "Typed Title")
        self.assertEqual(targets[0][3], 2.0)
        self.assertEqual(targets[0][4], 18.0)
        self.assertTrue(dashboard._clip_is_on_youtube(uploaded))
        self.assertFalse(dashboard._clip_is_on_youtube(waiting))
        page = "\n".join(path.read_text(encoding="utf-8") for path in [Path("shorts_generator/web/dashboard.html"), *sorted(Path("shorts_generator/web/js").glob("*.js"))])
        self.assertIn("Update all titles", page)
        self.assertIn("'Update clip'", page)
        self.assertIn("/api/youtube/refresh-titles", page)
        self.assertIn("YT Scheduler", page)
        self.assertIn("YT Uploads", page)
        self.assertIn("/api/youtube/uploads", page)
        self.assertIn("libraryPager", page)
        self.assertIn("youtubePager", page)
        self.assertIn("uploadsPager", page)
        self.assertIn("PAGE_SIZE=25", page)
        self.assertNotIn(">YT Upload<", page)

    def test_a_chapter_under_one_minute_can_be_updated(self):
        job = {"options": {"clip_source": "youtube_chapters", "min_clip_seconds": 60}}
        clip = {"start_time": 0, "end_time": 29, "title": "Hidden Mechanics In GTA 6"}
        self.assertEqual(dashboard._edit_clip_floor(job, clip), 3)
        highlight = {"options": {"clip_source": "highlights", "min_clip_seconds": 60}}
        long_clip = {"start_time": 0, "end_time": 70}
        short_clip = {"start_time": 10, "end_time": 40}
        self.assertEqual(dashboard._edit_clip_floor(highlight, long_clip), 60)
        self.assertEqual(dashboard._edit_clip_floor(highlight, short_clip), 3)
        page = "\n".join(path.read_text(encoding="utf-8") for path in Path("shorts_generator/web/js").glob("*.js"))
        self.assertIn("clip_source==='youtube_chapters')return 3", page)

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
            dashboard.RENDER_SETTINGS.update({
                "caption_preset": "viral",
                "branding_title_font_family": "Impact",
                "branding_title_font_style": "bold",
                "branding_title_font_size": 52,
            })
            updated = dashboard._options_with_current_render_settings(old_job_options)
            self.assertEqual(updated["provider"], "ollama")
            self.assertEqual(updated["aspect_ratio"], "9:16")
            self.assertEqual(updated["caption_preset"], "viral")
            self.assertEqual(updated["branding_title_font_family"], "Impact")
            self.assertEqual(updated["branding_title_font_style"], "bold")
            self.assertEqual(updated["branding_title_font_size"], 52)
            self.assertEqual(updated["caption_font_family"], "Roboto")
            self.assertEqual(dashboard._caption_preset("not-a-preset"), "")
        finally:
            dashboard.RENDER_SETTINGS.clear()
            dashboard.RENDER_SETTINGS.update(original)

    def test_caption_preset_and_title_font_reload_from_saved_settings(self):
        original_path = dashboard.RENDER_SETTINGS_PATH
        original = dict(dashboard.RENDER_SETTINGS)
        try:
            with tempfile.TemporaryDirectory() as folder:
                from shorts_generator.local.clipper import available_caption_fonts
                family = available_caption_fonts()[0]
                path = Path(folder) / "dashboard-settings.json"
                saved = dict(original)
                saved.update({
                    "caption_preset": "viral",
                    "caption_font_family": family,
                    "branding_title_font_family": family,
                    "branding_title_font_style": "bold_italic",
                    "branding_title_font_size": 40,
                    "caption_font_size": original.get("caption_font_size") or 50,
                })
                path.write_text(json.dumps(saved), encoding="utf-8")
                dashboard.RENDER_SETTINGS_PATH = path
                loaded = dashboard._load_render_settings()
            self.assertEqual(loaded["caption_preset"], "viral")
            self.assertEqual(loaded["branding_title_font_style"], "bold_italic")
            self.assertEqual(loaded["branding_title_font_size"], 40)
            self.assertEqual(loaded["caption_font_size"], saved["caption_font_size"])
            self.assertEqual(loaded["branding_title_font_family"], saved["branding_title_font_family"])
        finally:
            dashboard.RENDER_SETTINGS_PATH = original_path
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

    def test_upload_save_keeps_existing_hooks_when_the_form_omits_them(self):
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
                        "upload_metadata": {
                            "thumbnail_hooks": ["Kept One", "Kept Two", "Kept Three"],
                            "selected_thumbnail_hook": 2,
                            "tags": ["Old Tag"],
                            "publish_at": "2026-12-03T06:00:00",
                        },
                    }]},
                }
                handler = object.__new__(DashboardHandler)
                handler._read_json = Mock(return_value={"clips": [{
                    "index": 0,
                    "title": "Edited title",
                    "description": "Edited description",
                    "hashtags": ["#Chairs"],
                    "tags": ["GTA 6", "Hidden Mechanics"],
                }]})
                handler._json = Mock()
                handler._save_upload_metadata(job)
                saved = job["result"]["shorts"][0]["upload_metadata"]
                self.assertEqual(saved["title"], "Edited title")
                self.assertEqual(saved["thumbnail_hooks"], ["Kept One", "Kept Two", "Kept Three"])
                self.assertEqual(saved["selected_thumbnail_hook"], 2)
                self.assertEqual(saved["tags"], ["GTA 6", "Hidden Mechanics"])
                self.assertEqual(saved["publish_at"], "2026-12-03T06:00:00")
            finally:
                dashboard.OUTPUT_ROOT = original_root

    def test_saved_settings_stay_on_disk_after_save(self):
        original_path = dashboard.RENDER_SETTINGS_PATH
        original = dict(dashboard.RENDER_SETTINGS)
        try:
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "dashboard-settings.json"
                dashboard.RENDER_SETTINGS_PATH = path
                saved = dict(original)
                saved.update({
                    "branding_title_font_family": "Pricedown",
                    "branding_title_font_size": 64,
                    "branding_title_margin": 17,
                    "branding_title_highlight": "",
                })
                dashboard._save_render_settings(saved)
                self.assertTrue(path.is_file())
                self.assertFalse(path.with_name(path.name + ".tmp").exists())
                loaded = dashboard._load_render_settings()
                self.assertEqual(loaded["branding_title_font_family"], "Pricedown")
                self.assertEqual(loaded["branding_title_font_size"], 64)
                self.assertEqual(loaded["branding_title_margin"], 17)
                self.assertEqual(loaded["branding_title_highlight"], "")
        finally:
            dashboard.RENDER_SETTINGS_PATH = original_path
            dashboard.RENDER_SETTINGS.clear()
            dashboard.RENDER_SETTINGS.update(original)


    def test_uploaded_clip_stays_unchanged_when_details_are_saved_or_edited(self):
        with tempfile.TemporaryDirectory() as root:
            output_root = Path(root)
            output_folder = output_root / "job-folder"
            output_folder.mkdir()
            original_root = dashboard.OUTPUT_ROOT
            try:
                dashboard.OUTPUT_ROOT = output_root
                job = {
                    "id": "sent-job",
                    "status": "complete",
                    "output_folder": str(output_folder),
                    "options": {"url": "https://www.youtube.com/watch?v=sample"},
                    "result": {"shorts": [
                        {
                            "clip_url": str(output_folder / "sent.mp4"),
                            "start_time": 0,
                            "end_time": 12,
                            "title": "Sent Title",
                            "upload_metadata": {
                                "title": "Sent Title",
                                "description": "Keep this description",
                                "youtube_video_id": "abc12345678",
                                "youtube_status": "scheduled",
                            },
                        },
                        {
                            "clip_url": str(output_folder / "waiting.mp4"),
                            "start_time": 20,
                            "end_time": 40,
                            "title": "Waiting Title",
                            "upload_metadata": {"title": "Waiting Title"},
                        },
                    ]},
                }
                handler = object.__new__(DashboardHandler)
                handler._read_json = Mock(return_value={"clips": [
                    {"index": 0, "title": "Changed sent", "description": "Changed", "hashtags": [], "accepted": False},
                    {"index": 1, "title": "Changed waiting", "description": "New description", "hashtags": ["#Gaming"], "accepted": True},
                ]})
                response = Mock()
                handler._json = response
                handler._save_upload_metadata(job)
                self.assertEqual(response.call_args.args[0], 200)
                sent = job["result"]["shorts"][0]["upload_metadata"]
                waiting = job["result"]["shorts"][1]["upload_metadata"]
                self.assertEqual(sent["title"], "Sent Title")
                self.assertEqual(sent["description"], "Keep this description")
                self.assertEqual(sent["youtube_video_id"], "abc12345678")
                self.assertEqual(waiting["title"], "Changed waiting")
                handler._read_json = Mock(return_value={"index": 0, "start": 1, "end": 10, "title": "Changed sent"})
                handler._edit_clip_timing(job)
                self.assertEqual(response.call_args.args[0], 400)
                self.assertEqual(job["result"]["shorts"][0]["upload_metadata"]["title"], "Sent Title")
            finally:
                dashboard.OUTPUT_ROOT = original_root


    def test_library_pages_keep_only_the_saved_clips_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            inside = root / "50 Hidden Mechanic in GTA 6"
            outside = root.parent / "other-clips"
            inside.mkdir()
            outside.mkdir()
            clip = inside / "clip.mp4"
            clip.write_bytes(b"clip")
            original = dashboard.OUTPUT_ROOT
            dashboard.OUTPUT_ROOT = root
            try:
                self.assertTrue(dashboard._inside_saved_clips(inside, need_dir=True))
                self.assertTrue(dashboard._inside_saved_clips(clip))
                self.assertFalse(dashboard._inside_saved_clips(outside, need_dir=True))
                self.assertFalse(dashboard._inside_saved_clips(root, need_dir=True))
            finally:
                dashboard.OUTPUT_ROOT = original
                outside.rmdir()

    def test_a_video_with_no_clip_files_stays_off_the_list(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            video = root / "Intro"
            history = root / "history"
            video.mkdir()
            history.mkdir()
            clip = video / "01 - Intro.mp4"
            job_id = "b" * 32
            (history / f"{job_id}.json").write_text(json.dumps({"job": {"id": job_id, "result": {"shorts": [{"clip_url": str(clip), "title": "Intro"}]}}}), encoding="utf-8")
            original_root = dashboard.OUTPUT_ROOT
            original_history = dashboard.HISTORY_DIR
            dashboard.OUTPUT_ROOT = root
            dashboard.HISTORY_DIR = history
            try:
                self.assertFalse(dashboard._history_entry_has_clips({"id": job_id, "output_folder": str(video)}))
                clip.write_bytes(b"clip")
                self.assertTrue(dashboard._history_entry_has_clips({"id": job_id, "output_folder": str(video)}))
            finally:
                dashboard.OUTPUT_ROOT = original_root
                dashboard.HISTORY_DIR = original_history


if __name__ == "__main__":
    unittest.main()
