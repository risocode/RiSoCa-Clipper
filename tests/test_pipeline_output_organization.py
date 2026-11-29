import errno
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shorts_generator import pipeline
from shorts_generator.pipeline import _organize_final_clips, _safe_folder_part


class PipelineOutputOrganizationTests(unittest.TestCase):
    def test_keeps_only_successful_videos_and_uses_the_top_ai_title(self):
        with tempfile.TemporaryDirectory() as temp:
            output_root = Path(temp) / "Youtube Clips"
            work_dir = output_root / ".clipper-working-test"
            run_dir = work_dir / "clips_20261128_120000"
            run_dir.mkdir(parents=True)
            first = run_dir / "short_01.mp4"
            second = run_dir / "short_02.mp4"
            failed = run_dir / "short_03.mp4"
            first.write_bytes(b"video one")
            second.write_bytes(b"video two")
            failed.write_bytes(b"partial video")
            (run_dir / "short_01.srt").write_text("temporary captions", encoding="utf-8")
            (run_dir / "short_01.ass").write_text("temporary styled captions", encoding="utf-8")

            shorts = [
                {"clip_url": str(first), "title": "Second best moment", "score": 80, "start_time": 0, "end_time": 61,
                 "captions_path": str(run_dir / "short_01.srt")},
                {"clip_url": str(second), "title": "AI title: Best / Moment", "score": 95, "start_time": 0, "end_time": 75},
                {"clip_url": str(failed), "title": "Failed moment", "score": 100, "start_time": 0, "end_time": 60, "error": "render failed"},
            ]

            saved, folder = _organize_final_clips(shorts, work_dir, output_root)

            self.assertEqual(folder.name, "AI title Best Moment")
            self.assertEqual(len(saved), 2)
            self.assertTrue(Path(saved[0]["clip_url"]).is_file())
            self.assertTrue(Path(saved[1]["clip_url"]).is_file())
            self.assertEqual(Path(saved[0]["clip_url"]).name, "01 - Second best moment.mp4")
            self.assertEqual(Path(saved[1]["clip_url"]).name, "02 - AI title Best Moment.mp4")
            self.assertTrue(all(path.suffix == ".mp4" for path in folder.iterdir()))
            self.assertNotIn("captions_path", saved[0])
            self.assertFalse(failed.exists())

    def test_duplicate_ai_folder_title_gets_a_suffix_without_overwriting(self):
        with tempfile.TemporaryDirectory() as temp:
            output_root = Path(temp) / "Youtube Clips"
            existing = output_root / "Same title"
            existing.mkdir(parents=True)
            old_video = existing / "previous.mp4"
            old_video.write_bytes(b"keep this old output")
            work_dir = output_root / ".clipper-working-test"
            run_dir = work_dir / "clips_20261128_120001"
            run_dir.mkdir(parents=True)
            new_video = run_dir / "short_01.mp4"
            new_video.write_bytes(b"new video")

            _saved, folder = _organize_final_clips(
                [{"clip_url": str(new_video), "title": "Same title", "score": 90, "start_time": 0, "end_time": 60}],
                work_dir,
                output_root,
            )

            self.assertEqual(folder.name, "Same title (2)")
            self.assertEqual(old_video.read_bytes(), b"keep this old output")

    def test_copies_clips_when_the_output_drive_rejects_rename(self):
        with tempfile.TemporaryDirectory() as temp:
            output_root = Path(temp) / "Youtube Clips"
            work_dir = output_root / ".clipper-working-test"
            run_dir = work_dir / "clips_20261129_121240"
            run_dir.mkdir(parents=True)
            video = run_dir / "short_01.mp4"
            video.write_bytes(b"finished clip")
            real_rename = Path.rename

            def reject_cross_device_directory_rename(self, target):
                if self.is_dir() and self.parent == work_dir:
                    raise OSError(errno.EXDEV, "Invalid cross-device link", str(self))
                return real_rename(self, target)

            with patch.object(Path, "rename", reject_cross_device_directory_rename):
                saved, folder = _organize_final_clips(
                    [{"clip_url": str(video), "title": "Hey Mom I Just Won You 44", "score": 90,
                      "start_time": 0, "end_time": 60}],
                    work_dir,
                    output_root,
                )

            final = Path(saved[0]["clip_url"])
            self.assertEqual(folder, output_root / "Hey Mom I Just Won You 44")
            self.assertEqual(final.read_bytes(), b"finished clip")
            self.assertFalse(run_dir.exists())

    def test_folder_parts_are_safe_for_windows_names(self):
        self.assertEqual(_safe_folder_part(r"  bad:/\name.  ", "fallback"), "bad name")
        self.assertEqual(_safe_folder_part("CON", "fallback"), "CON Clip")
        self.assertEqual(_safe_folder_part("", "AI Selected Clips"), "AI Selected Clips")

    def test_local_run_removes_its_temporary_workspace_after_success(self):
        with tempfile.TemporaryDirectory() as temp:
            output_root = Path(temp) / "Youtube Clips"

            def fake_run(*_args, **kwargs):
                workspace = kwargs["work_dir"]
                self.assertTrue(workspace.is_dir())
                (workspace / "temporary-source.mp4").write_bytes(b"temporary")
                final = output_root / "AI title"
                final.mkdir(parents=True)
                (final / "01 - clip.mp4").write_bytes(b"final")
                return {"output_folder": str(final)}

            with patch.object(pipeline, "_run_local_in_workspace", side_effect=fake_run):
                result = pipeline._run_local(
                    "https://www.youtube.com/watch?v=sample",
                    1,
                    "9:16",
                    "1080",
                    None,
                    output_root=str(output_root),
                )

            self.assertEqual(result["output_folder"], str(output_root / "AI title"))
            self.assertEqual([path.name for path in output_root.iterdir()], ["AI title"])


if __name__ == "__main__":
    unittest.main()
