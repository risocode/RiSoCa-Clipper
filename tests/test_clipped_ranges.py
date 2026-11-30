"""Saved clip timestamps must block the same moment on a later job."""
import json
import tempfile
import unittest
from pathlib import Path

from shorts_generator.clipped_ranges import (
    drop_blocked_clips,
    load_blocked_ranges,
    ranges_conflict,
    remember_clipped_ranges,
    source_key,
)
from shorts_generator.highlights import get_highlights


URL = "https://www.youtube.com/watch?v=abcdefghijk"


class ClippedRangeTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory()
        self.root = Path(self._temporary.name)

    def tearDown(self):
        self._temporary.cleanup()

    def test_a_saved_clip_blocks_the_same_moment_and_allows_a_later_one(self):
        ledger = self.ledger()
        remember_clipped_ranges(
            URL,
            [{"start_time": 100, "end_time": 170, "title": "Already cut"}],
            ledger_path=ledger,
        )
        blocked = load_blocked_ranges(URL, ledger_path=ledger, history_dir=self.history())

        self.assertTrue(ranges_conflict(110, 180, blocked))
        self.assertTrue(ranges_conflict(90, 130, blocked))
        self.assertFalse(ranges_conflict(400, 470, blocked))
        self.assertIn(source_key(URL), ledger.read_text(encoding="utf-8"))

    def test_history_clips_are_imported_into_the_ledger(self):
        history = self.history()
        history.mkdir()
        job_id = "a" * 32
        (history / "index.json").write_text(json.dumps({
            "version": 1,
            "jobs": [{"id": job_id, "source_url": URL}],
        }), encoding="utf-8")
        (history / f"{job_id}.json").write_text(json.dumps({
            "version": 1,
            "job": {"result": {"shorts": [
                {"start_time": 30, "end_time": 95, "title": "Old clip"},
                {"start_time": 200, "end_time": 240, "error": "render failed"},
            ]}},
        }), encoding="utf-8")

        blocked = load_blocked_ranges(URL, ledger_path=self.ledger(), history_dir=history)

        self.assertEqual(len(blocked), 1)
        self.assertEqual(blocked[0]["start"], 30)
        self.assertEqual(blocked[0]["end"], 95)
        kept = drop_blocked_clips(
            [{"start_time": 40, "end_time": 100, "title": "Repeat"},
             {"start_time": 300, "end_time": 370, "title": "New"}],
            blocked,
        )
        self.assertEqual([item["title"] for item in kept], ["New"])

    def test_overlapping_saves_stay_one_blocked_window(self):
        ledger = self.ledger()
        remember_clipped_ranges(URL, [{"start": 10, "end": 80}], ledger_path=ledger)
        saved = remember_clipped_ranges(URL, [{"start": 50, "end": 120, "title": "Wider"}], ledger_path=ledger)

        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["start"], 10)
        self.assertEqual(saved[0]["end"], 120)

    def test_highlight_search_skips_a_timestamp_already_clipped(self):
        events = ["The chair breaks during the call.", "Police chase ends at the bridge.", "A boat flips beside the pier."]
        segments = [
            {"start": float(i * 10), "end": float(i * 10 + 10), "text": events[i // 3]}
            for i in range(9)
        ]
        replies = [
            '{"content_type":"commentary","density":"medium"}',
            '{"highlights":[{"title":"Already clipped","start_segment":1,"end_segment":2,'
            '"score":95,"hook_sentence":"The chair breaks during the call.",'
            '"virality_reason":"A useful moment with a payoff."}]}',
            '{"highlights":[]}',
            '{"highlights":[{"title":"New moment","start_segment":1,"end_segment":2,'
            '"score":90,"hook_sentence":"Police chase ends at the bridge.",'
            '"virality_reason":"A useful moment with a payoff."}]}',
        ]
        seen = []

        result = get_highlights(
            {"duration": 90.0, "segments": segments}, num_clips=2,
            llm_fn=lambda prompt: seen.append(prompt) or replies.pop(0),
            anchor_segments=True, requested_candidates=2,
            blocked_ranges=[{"start": 0, "end": 35}],
            completed_windows=[{"start": 0, "end": 90, "stage": "deep_inspection"}],
        )

        self.assertEqual([item["start_time"] for item in result["highlights"]], [40.0])
        self.assertTrue(any("0.0s-35.0s" in prompt for prompt in seen))

    def ledger(self):
        return self.root / "clipped-ranges.json"

    def history(self):
        return self.root / "history"


if __name__ == "__main__":
    unittest.main()
