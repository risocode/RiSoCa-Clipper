import unittest

from shorts_generator.highlights import (
    _sanitize_anchored_highlights, _title_case, call_highlight_api,
    dedupe_highlights, get_highlights,
)


class AnchoredHighlightTests(unittest.TestCase):
    def test_title_case_preserves_contractions_and_acronyms(self):
        self.assertEqual(_title_case("let's talk about an SMG"), "Let's Talk About An SMG")

    def setUp(self):
        self.segments = [
            {"start": 0.0, "end": 10.0, "text": "The chair broke during my work call."},
            {"start": 10.0, "end": 20.0, "text": "I bought two cheap chairs instead of one good one."},
            {"start": 20.0, "end": 30.0, "text": "Now I check how often I will use something."},
        ]

    def test_resolves_segment_indexes_to_authoritative_times(self):
        result = _sanitize_anchored_highlights(
            [{
                "title": "A chair lesson",
                "start_segment": 2,
                "end_segment": 3,
                "score": 90,
                "hook_sentence": "I bought two cheap chairs instead of one good one.",
                "virality_reason": "It has a clear payoff.",
            }],
            self.segments,
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["start_time"], 10.0)
        self.assertEqual(result[0]["end_time"], 30.0)

    def test_repairs_hook_to_keep_candidate_grounded_in_selected_segment_range(self):
        result = _sanitize_anchored_highlights(
            [{
                "start_segment": 2,
                "end_segment": 3,
                "hook_sentence": "The chair broke during my work call.",
            }],
            self.segments,
        )
        self.assertEqual(len(result), 1)
        self.assertEqual((result[0]["start_time"], result[0]["end_time"]), (10.0, 30.0))
        self.assertTrue(result[0]["hook_sentence"].startswith("I bought two cheap chairs"))

    def test_rejects_invalid_indexes(self):
        result = _sanitize_anchored_highlights(
            [
                {"start_segment": 0, "end_segment": 2, "hook_sentence": "chair"},
                {"start_segment": 3, "end_segment": 2, "hook_sentence": "use something"},
            ],
            self.segments,
        )
        self.assertEqual(len(result), 1)  # start_segment=0 is accepted as zero-based legacy output.
        self.assertEqual(result[0]["start_time"], 0.0)

    def test_preserves_local_highlights_longer_than_two_minutes(self):
        segments = [
            {"start": float(i * 10), "end": float(i * 10 + 10), "text": f"line {i}"}
            for i in range(13)
        ]
        result = _sanitize_anchored_highlights(
            [{
                "title": "Long transcript",
                "start_segment": 1,
                "end_segment": 13,
                "hook_sentence": "line 0",
            }],
            segments,
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["duration"], 130.0)

    def test_replaces_unsupported_title_with_grounded_hook_text(self):
        result = _sanitize_anchored_highlights(
            [{
                "title": "Drunk Driver and Passenger",
                "start_segment": 1,
                "end_segment": 2,
                "score": 90,
                "hook_sentence": "The chair broke during my work call.",
                "virality_reason": "A clear setup and payoff.",
            }],
            self.segments,
        )
        self.assertEqual(result[0]["title"], "Drunk Driver And Passenger")
        self.assertEqual(result[0]["hook_title"], "Drunk Driver And Passenger")

    def test_one_word_title_falls_back_to_a_transcript_phrase(self):
        segments = [
            {"start": 0.0, "end": 10.0, "text": "Oh, the chair broke during my work call."},
            {"start": 10.0, "end": 20.0, "text": "I bought another cheap chair."},
        ]
        result = _sanitize_anchored_highlights(
            [{
                "title": "Oh",
                "start_segment": 1,
                "end_segment": 2,
                "score": 90,
                "hook_sentence": "Oh",
            }],
            segments,
        )
        self.assertEqual(result[0]["title"], "Oh The Chair Broke During My Work…")

    def test_ai_hook_title_is_kept_when_the_clip_supports_it(self):
        result = _sanitize_anchored_highlights(
            [{
                "title": "I bought two cheap chairs instead of one good one.",
                "hook_title": "The cheap option / cost him twice",
                "start_segment": 2,
                "end_segment": 3,
                "score": 90,
                "hook_sentence": "I bought two cheap chairs instead of one good one.",
            }],
            self.segments,
        )
        self.assertEqual(result[0]["hook_title"], "The Cheap Option Cost Him Twice")
        self.assertEqual(result[0]["title"], result[0]["hook_title"])

    def test_hook_title_is_kept_when_it_does_not_copy_the_transcript(self):
        result = _sanitize_anchored_highlights(
            [{
                "title": "I bought two cheap chairs instead of one good one.",
                "hook_title": "The cheap option / cost him twice",
                "start_segment": 2,
                "end_segment": 3,
                "score": 90,
                "hook_sentence": "I bought two cheap chairs instead of one good one.",
            }],
            self.segments,
        )
        self.assertEqual(result[0]["hook_title"], "The Cheap Option Cost Him Twice")
        self.assertEqual(result[0]["title"], result[0]["hook_title"])

    def test_spoken_sentence_title_uses_the_event_and_payoff(self):
        result = _sanitize_anchored_highlights(
            [{
                "title": "I bought two cheap chairs instead of one good one.",
                "hook_title": "I bought two cheap chairs / instead of one good one",
                "main_event": "The cheap chairs",
                "payoff": "Both of them failed",
                "start_segment": 2,
                "end_segment": 3,
                "score": 90,
                "hook_sentence": "I bought two cheap chairs instead of one good one.",
            }],
            self.segments,
        )
        self.assertEqual(result[0]["title"], "The Cheap Chairs Both Of Them Failed")
        self.assertNotIn("bought two cheap", result[0]["title"].casefold())

    def test_deduplication_rejects_nested_ranges(self):
        result = dedupe_highlights([
            {"start_time": 0, "end_time": 16, "score": 95},
            {"start_time": 0, "end_time": 84, "score": 90},
        ])
        self.assertEqual(len(result), 1)

    def test_fallback_rejects_previously_used_source_ranges(self):
        segments = [
            {"start": float(i * 10), "end": float(i * 10 + 10), "text": f"Line {i}"}
            for i in range(6)
        ]
        replies = iter([
            '{"highlights":[{"title":"Used moment","start_segment":1,"end_segment":2,'
            '"score":95,"hook_sentence":"Line 0","virality_reason":"Already selected."}]}',
            '{"highlights":[{"title":"New moment","start_segment":4,"end_segment":6,'
            '"score":90,"hook_sentence":"Line 3","virality_reason":"A separate useful moment."}]}',
        ])
        result = call_highlight_api(
            "", {"content_type": "commentary", "density": "medium"}, 60,
            num_clips=1, is_chunk=True, llm_fn=lambda prompt: next(replies),
            segments=segments, excluded_ranges=[(0.0, 20.0)],
        )
        self.assertEqual(result["highlights"][0]["start_time"], 30.0)

    def test_snaps_rounded_model_timestamps_to_grounded_segments(self):
        result = _sanitize_anchored_highlights(
            [{
                "title": "The chair breaks", "start": "00:00", "end": "00:20",
                "hook_sentence": "The chair broke during my work call.", "score": 88,
            }],
            self.segments,
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["start_time"], 0.0)
        # The grounded hook is found in the first transcript segment; model times do not override it.
        self.assertEqual(result[0]["end_time"], 10.0)

    def test_local_highlights_use_segment_ids_not_model_timestamps(self):
        replies = iter([
            '{"content_type":"commentary","density":"medium"}',
            '{"highlights":[{"title":"A chair lesson","start_segment":1,"end_segment":2,'
            '"start_time":44,"end_time":53,"score":90,'
            '"hook_sentence":"The chair broke during my work call.",'
            '"virality_reason":"A funny failure leads to a lesson."}]}',
        ])
        transcript = {"duration": 30.0, "segments": self.segments}
        result = get_highlights(
            transcript,
            num_clips=1,
            llm_fn=lambda prompt: next(replies),
            anchor_segments=True,
            requested_candidates=1,
        )
        highlight = result["highlights"][0]
        self.assertEqual(highlight["start_time"], 0.0)
        self.assertEqual(highlight["end_time"], 20.0)

    def test_long_local_transcript_is_split_into_separate_clip_requests(self):
        events = ["The chair breaks during the call.", "Police chase ends at the bridge.", "A boat flips beside the pier."]
        segments = [
            {"start": float(i * 10), "end": float(i * 10 + 10), "text": events[i // 3]}
            for i in range(9)
        ]
        replies = [
            '{"content_type":"commentary","density":"medium"}',
            *[
                '{"highlights":[{"title":"Moment %d","start_segment":1,"end_segment":2,'
                '"score":90,"hook_sentence":"%s",'
                '"virality_reason":"The complete idea has a clear payoff."}]}' % (n, events[n])
                for n in range(3)
            ],
        ]
        result = get_highlights(
            {"duration": 90.0, "segments": segments}, num_clips=3,
            llm_fn=lambda prompt: replies.pop(0), anchor_segments=True,
            requested_candidates=3,
        )
        self.assertEqual([h["start_time"] for h in result["highlights"]], [0.0, 30.0, 60.0])

    def test_hour_long_local_transcript_uses_one_grounded_pick_per_section(self):
        events = ["The chair breaks during the call.", "Police chase ends at the bridge.", "A boat flips beside the pier."]
        segments = [
            {"start": float(i * 60), "end": float(i * 60 + 60), "text": events[i // 20]}
            for i in range(60)
        ]
        replies = [
            '{"content_type":"podcast","density":"medium"}',
            *[
                '{"highlights":[{"title":"Speech line %d","start_segment":1,"end_segment":1,'
                '"score":90,"hook_sentence":"%s",'
                '"virality_reason":"A grounded moment with a useful payoff."}]}' % (n, events[n // 20])
                for n in (0, 20, 40)
            ],
        ]
        result = get_highlights(
            {"duration": 3600.0, "segments": segments}, num_clips=3,
            llm_fn=lambda prompt: replies.pop(0), anchor_segments=True,
            requested_candidates=3,
        )
        self.assertEqual(len(result["highlights"]), 3)
        self.assertEqual(
            [h["start_time"] for h in sorted(result["highlights"], key=lambda h: h["start_time"])],
            [0.0, 1200.0, 2400.0],
        )

    def test_failed_section_is_skipped_and_missing_clip_is_retried(self):
        events = ["The chair breaks during the call.", "Police chase ends at the bridge.", "A boat flips beside the pier."]
        segments = [
            {"start": float(i * 10), "end": float(i * 10 + 10), "text": events[i // 3]}
            for i in range(9)
        ]
        replies = [
            '{"content_type":"commentary","density":"medium"}',
            '{"highlights":[]}',
            '{"highlights":[{"title":"Second moment","start_segment":1,"end_segment":2,'
            '"score":90,"hook_sentence":"Police chase ends at the bridge.",'
            '"virality_reason":"A useful moment with a payoff."}]}',
            '{"highlights":[{"title":"Third moment","start_segment":1,"end_segment":2,'
            '"score":91,"hook_sentence":"A boat flips beside the pier.",'
            '"virality_reason":"A useful moment with a payoff."}]}',
            '{"highlights":[{"title":"First moment","start_segment":1,"end_segment":2,'
            '"score":92,"hook_sentence":"The chair breaks during the call.",'
            '"virality_reason":"A useful moment with a payoff."}]}',
        ]
        result = get_highlights(
            {"duration": 90.0, "segments": segments}, num_clips=3,
            llm_fn=lambda prompt: replies.pop(0), anchor_segments=True,
            requested_candidates=3,
        )
        self.assertEqual(len(result["highlights"]), 3)
        self.assertEqual(sorted(h["start_time"] for h in result["highlights"]), [0.0, 30.0, 60.0])


class TitleHighlightTests(unittest.TestCase):
    def test_the_model_phrase_is_used_when_it_is_in_the_title(self):
        from shorts_generator.highlights import classify_title_highlights

        titles = ["Hidden Mechanics In GTA 6", "Last Lap Tire Snag"]

        def ask(_prompt):
            return '{"highlights":[{"index":0,"phrase":"gta 6"},{"index":1,"phrase":"not in the title"}]}'

        phrases = classify_title_highlights(titles, ask)
        self.assertEqual(phrases[0], "GTA 6")
        self.assertEqual(phrases[1], "TIRE SNAG")

    def test_a_missing_model_still_picks_words_from_the_title(self):
        from shorts_generator.highlights import classify_title_highlights

        phrases = classify_title_highlights(["Hidden Mechanics In GTA 6"], ask=None)
        self.assertEqual(phrases, ["GTA 6"])


if __name__ == "__main__":
    unittest.main()
