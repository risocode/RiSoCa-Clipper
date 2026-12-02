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
    align_lineup_to_now, assign_hourly_schedule, channel_view, connection_status, disconnect_account, parse_youtube_copy, repair_stale_publish_times, upload_lineup, upload_limit_error, youtube_api_error, youtube_insert_body, youtube_watch_url,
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

    def test_publish_times_follow_the_fixed_day(self):
        start = datetime(2026, 12, 1, 3, 20, tzinfo=timezone.utc)
        items = assign_hourly_schedule([{"title": "One"}, {"title": "Two"}, {"title": "Three"}], start)
        times = [datetime.fromisoformat(item["publish_at"]) for item in items]
        self.assertEqual(times[0], datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc))
        self.assertEqual(times[1], datetime(2026, 12, 1, 11, 0, tzinfo=timezone.utc))
        self.assertEqual(times[2], datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc))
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
        self.assertEqual(times[0], datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc))
        self.assertEqual(times[1], datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc))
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
        self.assertEqual(datetime.fromisoformat(items[1]["publish_at"]), datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc))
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
        self.assertEqual(upload_lineup([newer, untouched, older]), [("old", 0), ("older", 0), ("older", 1), ("newer", 0), ("newer", 1)])
        rows = [older["result"]["shorts"][1]["upload_metadata"], newer["result"]["shorts"][0]["upload_metadata"], newer["result"]["shorts"][1]["upload_metadata"]]
        sent = older["result"]["shorts"][0]["upload_metadata"]
        start = datetime(2026, 12, 1, 9, 40, tzinfo=timezone.utc)
        align_lineup_to_now([sent, *rows], start)
        self.assertEqual(sent["publish_at"], "2026-12-01T05:43:00+00:00")
        times = [datetime.fromisoformat(item["publish_at"]) for item in rows]
        self.assertEqual(times[0], datetime(2026, 12, 1, 11, 0, tzinfo=timezone.utc))
        self.assertEqual(times[1], datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(times[2], datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc))

    def test_a_passed_slot_moves_to_the_next_fixed_time(self):
        start = datetime(2026, 12, 1, 20, 30, tzinfo=timezone.utc)
        items = assign_hourly_schedule([{"title": "Late"}, {"title": "Morning"}], start)
        times = [datetime.fromisoformat(item["publish_at"]) for item in items]
        self.assertEqual(times[0], datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc))
        self.assertEqual(times[1], datetime(2026, 12, 2, 6, 0, tzinfo=timezone.utc))

    def test_a_scheduled_slot_stays_reserved_for_that_clip(self):
        start = datetime(2026, 12, 1, 5, 0, tzinfo=timezone.utc)
        held = datetime(2026, 12, 1, 11, 0, tzinfo=timezone.utc).isoformat()
        items = [
            {"title": "Sent", "publish_at": held, "youtube_video_id": "abc123", "youtube_status": "scheduled"},
            {"title": "Next", "youtube_status": "ready"},
            {"title": "After", "youtube_status": "ready"},
        ]
        changed, updates = align_lineup_to_now(items, start)
        self.assertTrue(changed)
        self.assertEqual(updates, [])
        self.assertEqual(items[0]["publish_at"], held)
        self.assertEqual(datetime.fromisoformat(items[1]["publish_at"]), datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc))
        self.assertEqual(datetime.fromisoformat(items[2]["publish_at"]), datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc))

    def test_a_far_scheduled_clip_keeps_its_time_and_the_next_clip_starts_now(self):
        start = datetime(2026, 12, 2, 7, 16, tzinfo=timezone.utc)
        held = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc).isoformat()
        items = [
            {"title": "Sent", "publish_at": held, "youtube_video_id": "abc123", "youtube_status": "scheduled"},
            {"title": "Find Dynamic Missions", "youtube_status": "ready"},
            {"title": "Melee Combat Depth", "youtube_status": "ready"},
        ]
        changed, updates = align_lineup_to_now(items, start)
        self.assertTrue(changed)
        self.assertEqual(updates, [])
        self.assertEqual(items[0]["publish_at"], held)
        self.assertEqual(datetime.fromisoformat(items[1]["publish_at"]), datetime(2026, 12, 2, 11, 0, tzinfo=timezone.utc))
        self.assertEqual(datetime.fromisoformat(items[2]["publish_at"]), datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc))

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
        self.assertEqual(_format_hook_title("Intro"), "Intro")
        self.assertEqual(_format_hook_title("Auto-Drive"), "Auto-Drive")

    def test_ai_copy_keeps_a_short_gaming_upload(self):
        improved = parse_youtube_copy(
            '```json\n{"title":" He Stole The Police Siren ","description":"The player uses the stolen siren to pull an NPC over.","tags":["#Police","Siren"]}\n```',
            True,
        )
        self.assertEqual(improved["title"], "He Stole The Police Siren")
        with self.assertRaises(ValueError):
            parse_youtube_copy('{"title":"Intro","description":"A one word title."}', True)
        self.assertNotIn("/", improved["title"])
        self.assertIn("#Gaming", improved["description"])
        self.assertIn("#Shorts", improved["description"])
        self.assertEqual(improved["tags"][:3], ["Gaming", "Shorts", "Police"])
        self.assertTrue(all(not tag.startswith("#") for tag in improved["tags"]))

    def test_ai_copy_gets_the_default_hashtags_and_five_of_its_own(self):
        from shorts_generator.upload_metadata import DEFAULT_HASHTAGS
        improved = parse_youtube_copy(
            '{"title":"He Stole The Police Siren","description":"The player uses the siren. #Police","tags":["Police","Siren","Chase","Escape","Cops","Night"]}',
            True,
        )
        hashtags = improved["hashtags"]
        self.assertEqual(hashtags[:10], DEFAULT_HASHTAGS)
        self.assertEqual(len(hashtags), 15)
        self.assertEqual(len({tag.casefold() for tag in hashtags}), len(hashtags))
        self.assertEqual(hashtags[10], "#Shorts")
        self.assertTrue(improved["description"].endswith(" ".join(hashtags)))
        self.assertEqual(improved["description"].split().count("#Gaming"), 1)

    def test_ai_copy_for_a_regular_video_omits_shorts(self):
        improved = parse_youtube_copy(
            '{"title":"The Long Chase Keeps Going","description":"The chase keeps going. #Shorts","tags":["Shorts","Chase"]}',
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

    def test_original_client_is_the_only_youtube_app(self):
        names = ["YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"]
        for number in range(1, 10):
            names.extend([f"YOUTUBE_CLIENT_ID_{number}", f"YOUTUBE_CLIENT_SECRET_{number}", f"YOUTUBE_REFRESH_TOKEN_{number}"])
        previous = {name: os.environ.pop(name, None) for name in names}
        previous_path = youtube_schedule.ACCOUNTS_PATH
        os.environ["YOUTUBE_CLIENT_ID"] = "client-original"
        os.environ["YOUTUBE_CLIENT_SECRET"] = "secret-original"
        os.environ["YOUTUBE_REFRESH_TOKEN"] = "token-original"
        os.environ["YOUTUBE_CLIENT_ID_2"] = "client-two"
        os.environ["YOUTUBE_CLIENT_SECRET_2"] = "secret-two"
        try:
            with tempfile.TemporaryDirectory() as folder:
                youtube_schedule.ACCOUNTS_PATH = Path(folder) / "accounts.json"
                status = connection_status()
                self.assertEqual(youtube_schedule._client_pair("default")[0], "client-original")
                self.assertEqual(youtube_schedule._token_for("default"), "token-original")
            self.assertEqual([item["id"] for item in status["accounts"]], ["default"])
            self.assertTrue(status["accounts"][0]["ready"])
            self.assertNotIn("token-original", json.dumps(status))
            self.assertNotIn("secret-original", json.dumps(status))
            self.assertNotIn("client-two", json.dumps(status))
        finally:
            youtube_schedule.ACCOUNTS_PATH = previous_path
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


    def test_disconnect_removes_the_saved_sign_in_and_hides_it(self):
        names = ["YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"]
        for number in range(1, 10):
            names.extend([f"YOUTUBE_CLIENT_ID_{number}", f"YOUTUBE_CLIENT_SECRET_{number}", f"YOUTUBE_REFRESH_TOKEN_{number}"])
        previous = {name: os.environ.pop(name, None) for name in names}
        previous_accounts = youtube_schedule.ACCOUNTS_PATH
        previous_token = youtube_schedule.TOKEN_PATH
        os.environ["YOUTUBE_CLIENT_ID"] = "client-original"
        os.environ["YOUTUBE_CLIENT_SECRET"] = "secret-original"
        try:
            with tempfile.TemporaryDirectory() as folder:
                accounts = Path(folder) / "accounts.json"
                youtube_schedule.ACCOUNTS_PATH = accounts
                youtube_schedule.TOKEN_PATH = Path(folder) / "legacy.json"
                accounts.write_text(json.dumps({"active": "default", "accounts": {"default": {"refresh_token": "saved-token"}}}), encoding="utf-8")
                self.assertTrue(connection_status()["accounts"][0]["ready"])
                status = disconnect_account("default")
                saved = accounts.read_text(encoding="utf-8")
            self.assertEqual(status["accounts"], [])
            self.assertNotIn("saved-token", json.dumps(status))
            self.assertNotIn("saved-token", saved)
            self.assertNotIn("secret-two", json.dumps(status))
        finally:
            youtube_schedule.ACCOUNTS_PATH = previous_accounts
            youtube_schedule.TOKEN_PATH = previous_token
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    def test_a_new_sign_in_brings_back_a_removed_default_card(self):
        from shorts_generator.youtube_oauth import remember_account_token
        names = ["YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"]
        previous = {name: os.environ.pop(name, None) for name in names}
        previous_accounts = youtube_schedule.ACCOUNTS_PATH
        previous_token = youtube_schedule.TOKEN_PATH
        os.environ["YOUTUBE_CLIENT_ID"] = "client-original"
        os.environ["YOUTUBE_CLIENT_SECRET"] = "secret-original"
        try:
            with tempfile.TemporaryDirectory() as folder:
                accounts = Path(folder) / "accounts.json"
                youtube_schedule.ACCOUNTS_PATH = accounts
                youtube_schedule.TOKEN_PATH = Path(folder) / "legacy.json"
                accounts.write_text(json.dumps({"active": "", "accounts": {"default": {"removed": True}}}), encoding="utf-8")
                self.assertEqual(connection_status()["accounts"], [])
                remember_account_token("default", "token-returned")
                status = connection_status()
            self.assertEqual([item["id"] for item in status["accounts"]], ["default"])
            self.assertTrue(status["accounts"][0]["ready"])
            self.assertNotIn("token-returned", json.dumps(status))
        finally:
            youtube_schedule.ACCOUNTS_PATH = previous_accounts
            youtube_schedule.TOKEN_PATH = previous_token
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    def test_two_channels_share_one_client_and_disconnect_separately(self):
        names = ["YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"]
        previous = {name: os.environ.pop(name, None) for name in names}
        previous_accounts = youtube_schedule.ACCOUNTS_PATH
        previous_token = youtube_schedule.TOKEN_PATH
        os.environ["YOUTUBE_CLIENT_ID"] = "client-original"
        os.environ["YOUTUBE_CLIENT_SECRET"] = "secret-original"
        try:
            with tempfile.TemporaryDirectory() as folder:
                accounts = Path(folder) / "accounts.json"
                youtube_schedule.ACCOUNTS_PATH = accounts
                youtube_schedule.TOKEN_PATH = Path(folder) / "legacy.json"
                accounts.write_text(json.dumps({"active": "default", "accounts": {
                    "default": {"refresh_token": "token-main"},
                    "second": {"refresh_token": "token-other", "channel_title": "Other channel"},
                }}), encoding="utf-8")
                status = connection_status()
                self.assertEqual([item["id"] for item in status["accounts"]], ["default", "second"])
                self.assertEqual(youtube_schedule._client_pair("second")[0], "client-original")
                self.assertTrue(all(item["ready"] for item in status["accounts"]))
                self.assertNotIn("token-main", json.dumps(status))
                self.assertNotIn("token-other", json.dumps(status))
                status = disconnect_account("default")
                saved = json.loads(accounts.read_text(encoding="utf-8"))
                self.assertFalse(saved["accounts"]["default"].get("refresh_token"))
                self.assertEqual(saved["accounts"]["second"]["refresh_token"], "token-other")
                ready = {item["id"]: item["ready"] for item in status["accounts"]}
                self.assertNotIn("default", ready)
                self.assertTrue(saved["accounts"]["default"].get("removed"))
                self.assertTrue(ready["second"])
        finally:
            youtube_schedule.ACCOUNTS_PATH = previous_accounts
            youtube_schedule.TOKEN_PATH = previous_token
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    def test_a_clip_sent_on_one_channel_stays_open_for_the_other(self):
        metadata = {"title": "Shared clip", "youtube_video_id": "video-main", "youtube_status": "scheduled", "publish_at": "2026-12-01T05:00:00+00:00"}
        main = channel_view(metadata, "default")
        other = channel_view(metadata, "second")
        self.assertEqual(main["youtube_video_id"], "video-main")
        self.assertEqual(main["youtube_status"], "scheduled")
        self.assertEqual(other["youtube_video_id"], "")
        self.assertEqual(other["youtube_status"], "ready")

    def test_a_video_id_becomes_a_watch_url(self):
        self.assertEqual(youtube_watch_url("abc123"), "https://www.youtube.com/watch?v=abc123")
        self.assertEqual(youtube_watch_url(""), "")
        self.assertTrue(upload_limit_error("YouTube has reached this channel's upload limit."))
        self.assertFalse(upload_limit_error("The clip file is missing."))


if __name__ == "__main__":
    unittest.main()
