import os
import unittest
from datetime import datetime, timedelta, timezone

from shorts_generator.upload_metadata import build_upload_metadata
from shorts_generator.highlights import _format_hook_title
from shorts_generator.youtube_schedule import assign_hourly_schedule, connection_status, parse_youtube_copy, youtube_insert_body


class YouTubeScheduleTests(unittest.TestCase):
    def test_new_clip_metadata_matches_a_gaming_upload(self):
        metadata = build_upload_metadata(
            [{"start": 0, "end": 70, "text": "He stole the car and the chase started."}],
            {"start_time": 0, "end_time": 70, "duration": 70, "title": "The Chase Starts", "hook_sentence": "He stole the car and the chase started."},
        )
        self.assertEqual(metadata["category_id"], "20")
        self.assertEqual(metadata["privacy_status"], "private")
        self.assertFalse(metadata["made_for_kids"])
        self.assertEqual(metadata["youtube_format"], "short")
        self.assertIn("#Shorts", metadata["description"])
        self.assertIn("Gaming", metadata["tags"])
        self.assertTrue(all(not tag.startswith("#") for tag in metadata["tags"]))

    def test_a_long_portrait_clip_is_a_regular_video(self):
        metadata = build_upload_metadata([], {"title": "Long Fight", "duration": 240, "hook_sentence": ""}, "9:16")
        self.assertEqual(metadata["youtube_format"], "video")
        self.assertNotIn("#Shorts", metadata["hashtags"])

    def test_publish_times_are_one_hour_apart(self):
        start = datetime(2026, 12, 1, 3, 20, tzinfo=timezone.utc)
        items = assign_hourly_schedule([{"title": "One"}, {"title": "Two"}, {"title": "Three"}], start)
        times = [datetime.fromisoformat(item["publish_at"]) for item in items]
        self.assertEqual(times[0], datetime(2026, 12, 1, 4, 20, tzinfo=timezone.utc))
        self.assertEqual(times[1] - times[0], timedelta(hours=1))
        self.assertEqual(times[2] - times[1], timedelta(hours=1))
        self.assertTrue(all(item["publish_at_utc"].endswith("Z") for item in items))

    def test_upload_body_schedules_a_private_gaming_video(self):
        body = youtube_insert_body({
            "title": "The Chase / Starts Now",
            "description": "The chase begins.\n\n#Gaming #Shorts",
            "tags": ["#Gaming", "Shorts"],
            "publish_at_utc": "2026-12-01T04:20:00Z",
        })
        self.assertEqual(body["snippet"]["categoryId"], "20")
        self.assertEqual(body["snippet"]["tags"], ["Gaming", "Shorts"])
        self.assertEqual(body["status"]["privacyStatus"], "private")
        self.assertEqual(body["status"]["publishAt"], "2026-12-01T04:20:00Z")
        self.assertFalse(body["status"]["selfDeclaredMadeForKids"])

    def test_a_slash_title_becomes_one_short_hook(self):
        self.assertEqual(_format_hook_title("Monster Player / NPC Reaction"), "Monster Player NPC Reaction")
        self.assertEqual(
            _format_hook_title("Players Discover A New Way To / This Mechanic Adds Depth To Hand-to-hand"),
            "This Mechanic Adds Depth To Hand-to-hand",
        )
        self.assertLessEqual(len(_format_hook_title("Players Discover A New Way To / This Mechanic Adds Depth To Hand-to-hand").split()), 7)

    def test_ai_copy_keeps_a_short_gaming_upload(self):
        improved = parse_youtube_copy(
            '```json\n{"title":" He Stole the Siren ","description":"The player uses the stolen siren to pull an NPC over.","tags":["#Police","Siren"]}\n```',
            True,
        )
        self.assertEqual(improved["title"], "He Stole The Siren")
        self.assertNotIn("/", improved["title"])
        self.assertIn("#Gaming", improved["description"])
        self.assertIn("#Shorts", improved["description"])
        self.assertEqual(improved["tags"][:3], ["Gaming", "Shorts", "Police"])
        self.assertTrue(all(not tag.startswith("#") for tag in improved["tags"]))

    def test_ai_copy_for_a_regular_video_omits_shorts(self):
        improved = parse_youtube_copy(
            '{"title":"Long Chase","description":"The chase keeps going. #Shorts","tags":["Shorts","Chase"]}',
            False,
        )
        self.assertNotIn("#Shorts", improved["description"])
        self.assertNotIn("Shorts", improved["tags"])
        self.assertIn("Gaming", improved["tags"])

    def test_connection_status_names_missing_settings_without_values(self):
        previous = {name: os.environ.pop(name, None) for name in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")}
        try:
            status = connection_status()
            self.assertFalse(status["connected"])
            self.assertIn("YOUTUBE_CLIENT_ID", status["missing"])
            self.assertTrue(set(status["missing"]).issubset({"YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"}))
        finally:
            for name, value in previous.items():
                if value is not None:
                    os.environ[name] = value


if __name__ == "__main__":
    unittest.main()
