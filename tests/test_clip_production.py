"""Shorter clips, loudness, captions, and restart recovery."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class ClipLengthTests(unittest.TestCase):
    def test_fifteen_seconds_is_a_valid_shortest_clip(self):
        from shorts_generator.highlights import ensure_minimum_clip_duration, normalize_min_clip_seconds

        self.assertEqual(normalize_min_clip_seconds(15), 15)
        self.assertEqual(normalize_min_clip_seconds(None), 60)
        with self.assertRaises(ValueError):
            normalize_min_clip_seconds(20)
        expanded = ensure_minimum_clip_duration(
            {"start_time": 10, "end_time": 18, "title": "Short moment"}, 120, minimum=15,
        )
        self.assertEqual(expanded["duration"], 15)
        self.assertTrue(expanded["duration_expanded"])
        self.assertIn("15s", expanded["duration_note"])

    def test_a_restart_marks_an_unfinished_job_interrupted(self):
        from shorts_generator.dashboard import JOBS, recover_unfinished_job

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "active-job.json"
            job_id = "b" * 32
            path.write_text(json.dumps({
                "id": job_id, "status": "rendering", "stage": "rendering",
                "options": {"url": "https://www.youtube.com/watch?v=abcdefghijk", "min_clip_seconds": 30},
                "message": "Rendering clip 1", "started_at": 10, "logs": [], "analysis": {},
            }), encoding="utf-8")
            try:
                restored = recover_unfinished_job(path)
                self.assertEqual(restored["status"], "interrupted")
                self.assertIn("dashboard stopped", restored["error"])
                again = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(again["status"], "interrupted")
                second = recover_unfinished_job(path)
                self.assertEqual(second["status"], "interrupted")
            finally:
                JOBS.pop(job_id, None)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg is not installed")
class RenderedClipTests(unittest.TestCase):
    def test_a_short_clip_renders_with_captions_and_audio(self):
        from shorts_generator.local.clipper import available_caption_fonts, crop_clip_local, probe_video

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.mp4"
            output = Path(folder) / "clip.mp4"
            subprocess.run([
                "ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=0x2244aa:s=640x360:d=4",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
                "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source),
            ], check=True, capture_output=True, timeout=60)
            crop_clip_local(
                str(source), 0.5, 2.5, "9:16", str(output),
                transcript_segments=[{"start": 0.4, "end": 2.2, "text": "The boat almost flipped."}],
                captions=True, framing="center", hook_title="The Boat Almost Flipped",
                caption_font_family=available_caption_fonts()[0],
            )
            info = probe_video(str(output))
            self.assertGreater(info["width"], 0)
            self.assertGreater(info["height"], info["width"])
            self.assertEqual(info["video_codec"], "h264")
            self.assertTrue(info["audio_codec"])
            self.assertGreater(info["duration"], 1.5)
            self.assertLess(info["duration"], 3.0)
            self.assertGreater(os.path.getsize(output), 1024)


if __name__ == "__main__":
    unittest.main()
