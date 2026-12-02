"""YouTube chapters become one short each, without a highlight search."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shorts_generator.dashboard import DashboardHandler, rerender_chapter_spoken_captions
from shorts_generator.pipeline import _render_youtube_chapters, generate_shorts
from shorts_generator.youtube_chapters import (
    CAPTION_MISSING_NOTE, NO_CHAPTERS_MESSAGE, apply_generated_chapter_copy,
    chapter_needs_generated_title, chapter_spoken_lines, fill_missing_chapter_copy,
    highlights_from_chapters, normalize_clip_source, parse_caption_text, usable_chapters,
)


class YouTubeChapterTests(unittest.TestCase):
    def test_four_chapters_keep_their_titles_and_times(self):
        raw = [
            {"start_time": 0, "end_time": 40, "title": "Enterable Buildings"},
            {"start_time": 40, "end_time": 95, "title": "Jason And Lucia"},
            {"start_time": 95, "end_time": 130, "title": "Map Brief"},
            {"start_time": 130, "end_time": 180, "title": "Progress"},
            {"start_time": 180, "end_time": 181.5, "title": "Too Short"},
        ]
        chapters = usable_chapters(raw, duration=200)
        highlights = highlights_from_chapters(chapters)
        self.assertEqual(len(highlights), 4)
        self.assertEqual([item["title"] for item in highlights], [
            "Enterable Buildings", "Jason And Lucia", "Map Brief", "Progress",
        ])
        self.assertEqual(highlights[0]["start_time"], 0)
        self.assertEqual(highlights[0]["end_time"], 40)
        self.assertEqual(highlights[0]["hook_title"], "Enterable Buildings")

    def test_a_numbered_chapter_gets_a_title_and_description_from_its_transcript(self):
        self.assertTrue(chapter_needs_generated_title("1"))
        self.assertTrue(chapter_needs_generated_title("Chapter 4"))
        self.assertTrue(chapter_needs_generated_title("Intro"))
        self.assertTrue(chapter_needs_generated_title("General Tips"))
        self.assertTrue(chapter_needs_generated_title("Enterable Buildings"))
        self.assertFalse(chapter_needs_generated_title("Stolen Car Starts The Chase"))
        segments = [
            {"start": 0, "end": 8, "text": "The player steals a car and the chase starts."},
            {"start": 20, "end": 30, "text": "A different chapter talks about the map."},
        ]
        highlights = highlights_from_chapters([
            {"start_time": 0, "end_time": 20, "title": "1"},
            {"start_time": 20, "end_time": 40, "title": "The Map Brief Comes Next"},
        ])

        def ask(prompt):
            self.assertIn("steals a car", prompt)
            self.assertNotIn("different chapter", prompt)
            return '{"title":"Stolen Car Starts The Chase","description":"The player steals a car and the chase starts through the city."}'

        self.assertEqual(fill_missing_chapter_copy(highlights, segments, ask), 1)
        self.assertEqual(highlights[0]["hook_title"], "Stolen Car Starts The Chase")
        self.assertIn("steals a car", highlights[0]["description"])
        self.assertEqual(highlights[1]["hook_title"], "The Map Brief Comes Next")
        self.assertFalse(apply_generated_chapter_copy(highlights[0], '{"title":"4","description":"A number."}'))

    def test_a_video_with_no_chapters_says_find_moments_can_still_be_used(self):
        self.assertEqual(usable_chapters([], duration=90), [])
        with self.assertRaisesRegex(RuntimeError, NO_CHAPTERS_MESSAGE):
            highlights_from_chapters([])

    def test_the_last_chapter_can_end_at_the_video_duration(self):
        chapters = usable_chapters(
            [{"start_time": 12, "end_time": None, "title": "Final Stretch"}],
            duration=50,
        )
        self.assertEqual(chapters[0]["end_time"], 50)

    def test_caption_tracks_keep_the_spoken_line(self):
        vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nEnter the building\n"
        json3 = '{"events":[{"tStartMs":1000,"dDurationMs":2000,"segs":[{"utf8":"Enter the building"}]}]}'
        self.assertEqual(parse_caption_text(vtt, "vtt")[0]["text"], "Enter the building")
        self.assertEqual(parse_caption_text(json3, "json3")[0]["start"], 1.0)
        self.assertEqual(parse_caption_text(json3, "json3")[0]["end"], 3.0)

    def test_create_keeps_find_moments_as_the_default(self):
        web = Path(__file__).resolve().parents[1] / "shorts_generator" / "web"
        html = "\n".join(path.read_text(encoding="utf-8") for path in [web / "dashboard.html", *sorted((web / "js").glob("*.js"))])
        self.assertIn('id="clipSource"', html)
        self.assertIn('value="highlights" selected>Find moments', html)
        self.assertIn('value="youtube_chapters">YouTube chapters', html)
        self.assertIn("Each YouTube chapter becomes one short.", html)
        self.assertEqual(normalize_clip_source(""), "highlights")
        with self.assertRaises(ValueError):
            normalize_clip_source("clips")

    def test_chapter_mode_does_not_start_the_highlight_model(self):
        with patch("shorts_generator.pipeline._run_local", return_value={"shorts": []}) as run_local:
            generate_shorts(
                "https://www.youtube.com/watch?v=abcdefghijk",
                num_clips=3, mode="local", clip_source="youtube_chapters",
            )
        self.assertEqual(run_local.call_args.kwargs["clip_source"], "youtube_chapters")

    def test_spoken_lines_stay_inside_one_chapter(self):
        segments = [
            {"start": 1, "end": 3, "text": "the truck is stuck"},
            {"start": 49, "end": 52, "text": "functional vehicle upgrades"},
            {"start": 72, "end": 74, "text": "the next chapter"},
        ]
        self.assertEqual(chapter_spoken_lines(segments, 49, 72), ["functional vehicle upgrades"])

    def test_missing_youtube_captions_use_the_local_transcript(self):
        spoken = [{"start": 1.0, "end": 4.0, "text": "the truck is stuck", "words": []}]
        captured = {}

        def crop(source, highlights, **kwargs):
            captured["highlights"] = highlights
            captured["kwargs"] = kwargs
            return [
                {"title": item["title"], "start_time": item["start_time"], "end_time": item["end_time"], "clip_url": "kept"}
                for item in highlights
            ]

        stored = {"chapters": [
            {"start_time": 0, "end_time": 20, "title": "Functional Vehicle Upgrades"},
            {"start_time": 20, "end_time": 40, "title": "Map Brief"},
        ], "captions": []}
        with patch("shorts_generator.local.downloader._extract_youtube_video_id", return_value="videoid"), \
             patch("shorts_generator.youtube_chapters.load_markers", return_value=stored), \
             patch("shorts_generator.youtube_chapters.fetch_markers", side_effect=AssertionError("captions were fetched again")), \
             patch("shorts_generator.local.clipper.probe_video", return_value={"duration": 80}), \
             patch("shorts_generator.local.transcriber.transcribe_local", return_value={"segments": spoken, "duration": 80}) as transcribe, \
             patch("shorts_generator.local.clipper.crop_highlights_local", side_effect=crop), \
             patch("shorts_generator.pipeline._organize_final_clips", side_effect=lambda shorts, *_args: (shorts, Path("ready"))), \
             patch("shorts_generator.pipeline.remember_clipped_ranges"), \
             patch("shorts_generator.local.llm.call_local_llm", side_effect=AssertionError("highlight model")):
            result = _render_youtube_chapters(
                "https://www.youtube.com/watch?v=abcdefghijk", "source.mp4", Path("cache"), Path("work"), Path("out"),
                "9:16", True, "full_blur", "bottom", "yellow", 58, "Arial", "bold", 3, 1, 23, None, None, lambda *_args: None,
            )
        self.assertEqual(transcribe.call_count, 1)
        self.assertTrue(captured["kwargs"]["captions"])
        self.assertEqual(captured["kwargs"]["transcript_segments"], spoken)
        self.assertEqual(
            [(item["title"], item["start_time"], item["end_time"]) for item in captured["highlights"]],
            [("Functional Vehicle Upgrades", 0, 20), ("Map Brief", 20, 40)],
        )
        self.assertNotIn("no burned captions", captured["highlights"][0]["description"])
        self.assertEqual(result["chapter_count"], 2)
        self.assertEqual(result["transcript"]["segments"], spoken)

    def test_an_empty_transcript_keeps_the_chapter_and_the_note(self):
        stored = {"chapters": [{"start_time": 0, "end_time": 20, "title": "Functional Vehicle Upgrades"}], "captions": []}

        def crop(source, highlights, **kwargs):
            self.assertFalse(kwargs["captions"])
            self.assertIn("no burned captions", highlights[0]["description"])
            return [{"title": highlights[0]["title"], "start_time": 0, "end_time": 20, "clip_url": "kept"}]

        with patch("shorts_generator.local.downloader._extract_youtube_video_id", return_value="videoid"), \
             patch("shorts_generator.youtube_chapters.load_markers", return_value=stored), \
             patch("shorts_generator.local.clipper.probe_video", return_value={"duration": 40}), \
             patch("shorts_generator.local.transcriber.transcribe_local", return_value={"segments": [], "duration": 40}), \
             patch("shorts_generator.local.clipper.crop_highlights_local", side_effect=crop), \
             patch("shorts_generator.pipeline._organize_final_clips", side_effect=lambda shorts, *_args: (shorts, Path("ready"))), \
             patch("shorts_generator.pipeline.remember_clipped_ranges"):
            result = _render_youtube_chapters(
                "https://www.youtube.com/watch?v=abcdefghijk", "source.mp4", Path("cache"), Path("work"), Path("out"),
                "9:16", True, "full_blur", "bottom", "yellow", 58, "Arial", "bold", 3, 1, 23, None, None, lambda *_args: None,
            )
        self.assertEqual(result["chapter_count"], 1)

    def test_repair_keeps_the_chapter_cut_title_and_upload_details(self):
        spoken = [{"start": 50, "end": 55, "text": "the suspension is upgraded"}]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / "Functional Vehicle Upgrades"
            folder.mkdir()
            source = root / "source.mp4"
            source.write_bytes(b"source")
            previous = folder / "short.mp4"
            previous.write_bytes(b"old")
            metadata = {
                "title": "Functional Vehicle Upgrades",
                "description": "Functional Vehicle Upgrades\n\nFunctional Vehicle Upgrades",
                "hashtags": ["#Gaming", "#Shorts"],
                "thumbnail_hooks": ["Functional Vehicle Upgrades"],
            }
            job = {
                "status": "complete",
                "options": {
                    "clip_source": "youtube_chapters", "captions": True, "output_dir": str(root),
                    "aspect_ratio": "9:16", "framing": "full_blur",
                },
                "output_folder": str(folder),
                "result": {
                    "source_path": str(source),
                    "transcript": {"segments": []},
                    "shorts": [{
                        "title": "Functional Vehicle Upgrades",
                        "hook_title": "Functional Vehicle Upgrades",
                        "start_time": 49,
                        "end_time": 72,
                        "description": CAPTION_MISSING_NOTE,
                        "clip_url": str(previous),
                        "upload_metadata": dict(metadata),
                        "branding": {},
                    }],
                },
            }

            def crop(*args, **kwargs):
                self.assertEqual(args[1], 49)
                self.assertEqual(args[2], 72)
                self.assertEqual(kwargs["hook_title"], "Functional Vehicle Upgrades")
                self.assertEqual(kwargs["transcript_segments"], spoken)
                self.assertTrue(kwargs["captions"])
                self.assertEqual(kwargs["branding_mode"], "retain")
                Path(args[4]).write_bytes(b"new")
                Path(args[4]).with_suffix(".srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nupgraded\n", encoding="utf-8")

            with patch("shorts_generator.dashboard.probe_video", return_value={"duration": 200, "width": 1080, "height": 1920}), \
                 patch("shorts_generator.dashboard.measure_loudness", return_value=-16.0), \
                 patch("shorts_generator.dashboard.upload_enabled", return_value=False), \
                 patch("shorts_generator.pipeline.generate_shorts", side_effect=AssertionError("highlight model")), \
                 patch("shorts_generator.local.llm.call_local_llm", side_effect=AssertionError("highlight model")):
                outcome = rerender_chapter_spoken_captions(job, transcribe=lambda *_args, **_kwargs: {"segments": spoken, "duration": 200}, crop=crop)
            clip = job["result"]["shorts"][0]
            self.assertTrue(outcome["added"])
            self.assertEqual(clip["start_time"], 49)
            self.assertEqual(clip["end_time"], 72)
            self.assertEqual(clip["hook_title"], "Functional Vehicle Upgrades")
            self.assertEqual(clip["upload_metadata"], metadata)
            self.assertEqual(clip["description"], "YouTube chapter")
            self.assertTrue(str(clip["captions_path"]).endswith(".srt"))
            handler = DashboardHandler.__new__(DashboardHandler)
            spoken_text = handler._youtube_transcript(clip, job["result"]["transcript"]["segments"])
            self.assertIn("the suspension is upgraded", spoken_text)
            self.assertNotIn("no burned captions", spoken_text)

    def test_repair_continues_after_finished_chapters(self):
        spoken = [{"start": 1, "end": 2, "text": "already spoken"}]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / "chapters"
            folder.mkdir()
            source = root / "source.mp4"
            source.write_bytes(b"source")
            done = folder / "01 - Intro.mp4"
            done.write_bytes(b"done")
            done.with_suffix(".srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhello\n", encoding="utf-8")
            pending = folder / "02 - Next.mp4"
            pending.write_bytes(b"old")
            recovered = folder / "02 - Next_spoken_abc123.mp4"
            recovered.write_bytes(b"recovered")
            recovered.with_suffix(".srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nnext\n", encoding="utf-8")
            missing = folder / "03 - Later.mp4"
            missing.write_bytes(b"old")
            job = {
                "status": "complete",
                "options": {"clip_source": "youtube_chapters", "captions": True, "output_dir": str(root), "aspect_ratio": "9:16", "framing": "full_blur"},
                "output_folder": str(folder),
                "result": {
                    "source_path": str(source),
                    "transcript": {"segments": spoken, "duration": 90},
                    "shorts": [
                        {"title": "Intro", "hook_title": "Intro", "start_time": 0, "end_time": 10, "clip_url": str(done), "captions_path": str(done.with_suffix(".srt")), "description": "YouTube chapter", "upload_metadata": {"title": "Intro"}},
                        {"title": "Next", "hook_title": "Next", "start_time": 10, "end_time": 20, "clip_url": str(pending), "description": CAPTION_MISSING_NOTE, "upload_metadata": {"title": "Next"}},
                        {"title": "Later", "hook_title": "Later", "start_time": 20, "end_time": 30, "clip_url": str(missing), "description": CAPTION_MISSING_NOTE, "upload_metadata": {"title": "Later"}},
                    ],
                },
            }
            rendered = []

            def crop(*args, **kwargs):
                rendered.append(kwargs["hook_title"])
                Path(args[4]).write_bytes(b"new")
                Path(args[4]).with_suffix(".srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nlater\n", encoding="utf-8")

            def fail_transcribe(*_args, **_kwargs):
                raise AssertionError("transcript already saved")

            with patch("shorts_generator.dashboard.probe_video", return_value={"duration": 90}), \
                 patch("shorts_generator.dashboard.measure_loudness", return_value=-16.0), \
                 patch("shorts_generator.dashboard.upload_enabled", return_value=False):
                outcome = rerender_chapter_spoken_captions(job, transcribe=fail_transcribe, crop=crop)
            self.assertEqual(rendered, ["Later"])
            self.assertEqual(outcome["count"], 3)
            self.assertEqual(Path(job["result"]["shorts"][1]["clip_url"]).name, "02 - Next_spoken_abc123.mp4")
            self.assertEqual(job["result"]["shorts"][0]["start_time"], 0)
            self.assertEqual(job["result"]["shorts"][2]["hook_title"], "Later")

    def test_a_broken_spoken_file_is_rendered_again(self):
        spoken = [{"start": 1, "end": 2, "text": "listen anywhere"}]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / "chapters"
            folder.mkdir()
            source = root / "source.mp4"
            source.write_bytes(b"source")
            original = folder / "26 - Listen to Music Anywhere.mp4"
            original.write_bytes(b"old")
            broken = folder / "26 - Listen to Music Anywhere_spoken_cb9e5d.mp4"
            broken.write_bytes(b"partial")
            broken.with_suffix(".srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nmusic\n", encoding="utf-8")
            job = {
                "status": "complete",
                "options": {"clip_source": "youtube_chapters", "captions": True, "output_dir": str(root), "aspect_ratio": "9:16", "framing": "full_blur"},
                "output_folder": str(folder),
                "result": {
                    "source_path": str(source),
                    "transcript": {"segments": spoken, "duration": 600},
                    "shorts": [{
                        "title": "Listen To Music Anywhere",
                        "hook_title": "Listen To Music Anywhere",
                        "start_time": 548,
                        "end_time": 562,
                        "clip_url": str(original),
                        "description": CAPTION_MISSING_NOTE,
                        "upload_metadata": {"title": "Listen To Music Anywhere"},
                    }],
                },
            }

            def probe(path):
                if str(path).endswith("_spoken_cb9e5d.mp4"):
                    raise subprocess.CalledProcessError(1, "ffprobe")
                if str(path).endswith("source.mp4"):
                    return {"duration": 700}
                return {"duration": 14}

            def crop(*args, **kwargs):
                self.assertEqual(kwargs["hook_title"], "Listen To Music Anywhere")
                self.assertEqual(args[1], 548)
                self.assertEqual(args[2], 562)
                Path(args[4]).write_bytes(b"new")
                Path(args[4]).with_suffix(".srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nmusic\n", encoding="utf-8")

            with patch("shorts_generator.dashboard.probe_video", side_effect=probe), \
                 patch("shorts_generator.dashboard.measure_loudness", return_value=-16.0), \
                 patch("shorts_generator.dashboard.upload_enabled", return_value=False):
                rerender_chapter_spoken_captions(job, crop=crop)
            saved = Path(job["result"]["shorts"][0]["clip_url"])
            self.assertNotEqual(saved.name, broken.name)
            self.assertTrue(saved.with_suffix(".srt").is_file())
            self.assertFalse(broken.exists())

    def test_create_offers_spoken_captions_for_a_finished_chapter_job(self):
        web = Path(__file__).resolve().parents[1] / "shorts_generator" / "web"
        html = "\n".join(path.read_text(encoding="utf-8") for path in [web / "dashboard.html", *sorted((web / "js").glob("*.js"))])
        dashboard = Path(__file__).resolve().parents[1] / "shorts_generator" / "dashboard.py"
        source = dashboard.read_text(encoding="utf-8")
        self.assertIn("Add spoken captions", html)
        self.assertIn('id="captionProgress"', html)
        self.assertIn("chapter-captions", source)


if __name__ == "__main__":
    unittest.main()
