import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from shorts_generator.upload_metadata import build_upload_metadata
from shorts_generator.highlights import _format_hook_title
import shorts_generator.youtube_schedule as youtube_schedule
from shorts_generator.youtube_schedule import (
    align_lineup_to_now, assign_hourly_schedule, connection_status, parse_youtube_copy, repair_stale_publish_times, upload_lineup, youtube_api_error, youtube_insert_body,
)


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

    def test_a_lineup_from_last_night_moves_forward_one_hour_from_now(self):
        start = datetime(2026, 12, 1, 12, 42, tzinfo=timezone.utc)
        old = (start - timedelta(hours=10)).isoformat()
        items = [
            {"title": "One", "publish_at": old, "youtube_status": "ready"},
            {"title": "Two", "publish_at": old, "youtube_status": "ready"},
            {"title": "Kept", "publish_at": old, "youtube_video_id": "abc123", "youtube_status": "scheduled"},
        ]
        self.assertTrue(repair_stale_publish_times(items, start))
        times = [datetime.fromisoformat(item["publish_at"]) for item in items[:2]]
        self.assertEqual(times[0], datetime(2026, 12, 1, 13, 42, tzinfo=timezone.utc))
        self.assertEqual(times[1] - times[0], timedelta(hours=1))
        self.assertEqual(items[2]["youtube_video_id"], "abc123")
        self.assertFalse(repair_stale_publish_times(items, start))

    def test_a_future_lineup_moves_to_one_hour_from_the_current_time(self):
        start = datetime(2026, 12, 1, 4, 58, tzinfo=timezone.utc)
        later = (start + timedelta(hours=5)).isoformat()
        items = [
            {"title": "Live", "publish_at": (start + timedelta(hours=3)).isoformat(), "youtube_video_id": "abc123", "youtube_status": "scheduled"},
            {"title": "Next", "publish_at": later, "youtube_status": "ready"},
        ]
        changed, updates = align_lineup_to_now(items, start)
        self.assertTrue(changed)
        self.assertEqual(updates, [])
        self.assertEqual(datetime.fromisoformat(items[0]["publish_at"]), start + timedelta(hours=3))
        self.assertEqual(datetime.fromisoformat(items[1]["publish_at"]), datetime(2026, 12, 1, 5, 58, tzinfo=timezone.utc))
        again, more = align_lineup_to_now(items, start + timedelta(minutes=5))
        self.assertFalse(again)
        self.assertEqual(more, [])

    def test_new_shorts_follow_the_clips_still_waiting(self):
        older = {
            "id": "older", "status": "complete", "finished_at": 10,
            "result": {"shorts": [
                {"upload_metadata": {"youtube_video_id": "abc", "youtube_status": "scheduled", "publish_at": "2026-12-01T05:43:00+00:00"}},
                {"upload_metadata": {"youtube_status": "ready", "publish_at": "2026-12-01T07:43:00+00:00"}},
            ]},
        }
        newer = {
            "id": "newer", "status": "complete", "finished_at": 20,
            "result": {"shorts": [
                {"upload_metadata": {"youtube_status": "ready", "publish_at": "2026-12-01T10:26:00+08:00"}},
                {"upload_metadata": {"youtube_status": "ready"}},
            ]},
        }
        untouched = {"id": "old", "status": "complete", "finished_at": 1, "result": {"shorts": [{"upload_metadata": {}}]}}
        self.assertEqual(upload_lineup([newer, untouched, older]), [("older", 0), ("older", 1), ("newer", 0), ("newer", 1)])
        rows = [older["result"]["shorts"][1]["upload_metadata"], newer["result"]["shorts"][0]["upload_metadata"], newer["result"]["shorts"][1]["upload_metadata"]]
        sent = older["result"]["shorts"][0]["upload_metadata"]
        start = datetime(2026, 12, 1, 9, 40, tzinfo=timezone.utc)
        align_lineup_to_now([sent, *rows], start)
        self.assertEqual(sent["publish_at"], "2026-12-01T05:43:00+00:00")
        times = [datetime.fromisoformat(item["publish_at"]) for item in rows]
        self.assertEqual(times[0], datetime(2026, 12, 1, 10, 40, tzinfo=timezone.utc))
        self.assertEqual(times[1] - times[0], timedelta(hours=1))
        self.assertEqual(times[2] - times[1], timedelta(hours=1))

    def test_a_publish_time_that_already_passed_stays_on_youtube(self):
        start = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
        published = (start - timedelta(hours=2)).isoformat()
        items = [{"title": "Live", "publish_at": published, "youtube_video_id": "abc123", "youtube_status": "scheduled"}]
        changed, updates = align_lineup_to_now(items, start)
        self.assertFalse(changed)
        self.assertEqual(updates, [])
        self.assertEqual(items[0]["publish_at"], published)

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

    def test_an_upload_limit_names_the_channel_limit(self):
        message = youtube_api_error(400, {
            "error": {"message": "The user has exceeded the number of videos they may upload.", "errors": [{"reason": "uploadLimitExceeded"}]}
        }, "open")
        self.assertIn("upload limit", message)
        self.assertNotIn("400", message)

    def test_connection_status_names_missing_settings_without_values(self):
        names = ["YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"]
        for number in range(1, 10):
            names.extend([f"YOUTUBE_CLIENT_ID_{number}", f"YOUTUBE_CLIENT_SECRET_{number}", f"YOUTUBE_REFRESH_TOKEN_{number}"])
        previous = {name: os.environ.pop(name, None) for name in names}
        previous_path = youtube_schedule.ACCOUNTS_PATH
        try:
            with tempfile.TemporaryDirectory() as folder:
                youtube_schedule.ACCOUNTS_PATH = Path(folder) / "accounts.json"
                status = connection_status()
            self.assertFalse(status["connected"])
            self.assertIn("YOUTUBE_CLIENT_ID", status["missing"])
            self.assertTrue(set(status["missing"]).issubset({"YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"}))
        finally:
            youtube_schedule.ACCOUNTS_PATH = previous_path
            for name, value in previous.items():
                if value is not None:
                    os.environ[name] = value

    def test_numbered_accounts_stay_separate_and_hide_tokens(self):
        names = ["YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"]
        for number in range(1, 10):
            names.extend([f"YOUTUBE_CLIENT_ID_{number}", f"YOUTUBE_CLIENT_SECRET_{number}", f"YOUTUBE_REFRESH_TOKEN_{number}"])
        previous = {name: os.environ.pop(name, None) for name in names}
        previous_path = youtube_schedule.ACCOUNTS_PATH
        os.environ["YOUTUBE_CLIENT_ID_1"] = "client-one"
        os.environ["YOUTUBE_CLIENT_SECRET_1"] = "secret-one"
        os.environ["YOUTUBE_REFRESH_TOKEN_1"] = "token-one"
        os.environ["YOUTUBE_CLIENT_ID_2"] = "client-two"
        os.environ["YOUTUBE_CLIENT_SECRET_2"] = "secret-two"
        try:
            with tempfile.TemporaryDirectory() as folder:
                youtube_schedule.ACCOUNTS_PATH = Path(folder) / "accounts.json"
                status = connection_status()
                self.assertEqual(youtube_schedule._client_pair("1")[0], "client-one")
                self.assertEqual(youtube_schedule._client_pair("2")[0], "client-two")
                self.assertEqual(youtube_schedule._token_for("1"), "token-one")
                self.assertEqual(youtube_schedule._token_for("2"), "")
            self.assertEqual([item["id"] for item in status["accounts"]], ["1", "2"])
            self.assertTrue(status["accounts"][0]["ready"])
            self.assertTrue(status["accounts"][1]["needs_sign_in"])
            self.assertNotIn("token-one", json.dumps(status))
            self.assertNotIn("secret-one", json.dumps(status))
        finally:
            youtube_schedule.ACCOUNTS_PATH = previous_path
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


if __name__ == "__main__":
    unittest.main()
