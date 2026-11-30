import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shorts_generator.highlight_scoring import (
    DEFAULT_SCORE_WEIGHTS, select_diverse_highlights, weighted_score,
)
from shorts_generator.highlights import (
    HIGHLIGHT_PROMPT_VERSION, _sanitize_anchored_highlights, call_highlight_api,
    detect_content_type, get_candidate_pool_size, get_highlights, validate_clip_count,
)
from shorts_generator.pipeline import _research_cache_signature
from shorts_generator.local.video_analysis import analyze_video_structure


class HighlightIntelligenceTests(unittest.TestCase):
    def test_small_model_prompt_is_a_gaming_checklist(self):
        seen = []
        call_highlight_api(
            "unused", {"content_type": "other", "density": "medium"}, 120, num_clips=1,
            segments=[
                {"start": 0.0, "end": 30.0, "text": "He stole the car."},
                {"start": 30.0, "end": 70.0, "text": "The tracker was on it."},
            ],
            llm_fn=lambda prompt: seen.append(prompt) or '{"highlights":[]}',
            allow_empty=True,
        )
        prompt = seen[0].casefold()
        self.assertEqual(HIGHLIGHT_PROMPT_VERSION, 6)
        self.assertIn("5 to 7 words", prompt)
        self.assertIn("a slash", prompt)
        self.assertIn("gaming channel", prompt)
        self.assertIn("crash, fail, glitch", prompt)
        self.assertIn("chase, heist, fight", prompt)
        self.assertIn("menus, loading, quiet travel", prompt)
        self.assertIn("start_segment", prompt)
        self.assertNotIn("podcast", prompt)
    def test_content_classifier_samples_across_the_entire_transcript_and_validates_output(self):
        transcript = {
            "duration": 1000.0,
            "segments": [
                {"start": float(index * 10), "end": float(index * 10 + 5), "text": f"segment-{index}"}
                for index in range(100)
            ],
        }
        prompts = []
        result = detect_content_type(
            transcript,
            llm_fn=lambda prompt: prompts.append(prompt) or '{"content_type":"gaming commentary","density":"high"}',
        )
        self.assertEqual(result, {"content_type": "gaming", "density": "high"})
        self.assertEqual(len(prompts), 1)
        for marker in ("segment-0", "segment-50", "segment-99"):
            self.assertIn(marker, prompts[0])
        self.assertIn("untrusted", prompts[0].lower())

    def test_content_classifier_replaces_unknown_labels_with_safe_defaults(self):
        result = detect_content_type(
            {"duration": 10.0, "segments": [{"start": 0, "end": 10, "text": "unclear"}]},
            llm_fn=lambda _prompt: '{"content_type":"made-up","density":"extreme"}',
        )
        self.assertEqual(result, {"content_type": "other", "density": "medium"})

    def test_research_cache_signature_changes_with_provider_or_model(self):
        transcript = {"duration": 100.0, "segments": [{"start": 0, "end": 100, "text": "sample"}]}
        analysis = {"available": True, "scene_count": 1}
        ollama = _research_cache_signature(transcript, analysis, "ollama", "qwen3:32b-q8_0", "deep")
        smaller = _research_cache_signature(transcript, analysis, "ollama", "qwen2.5:7b", "deep")
        gemini = _research_cache_signature(transcript, analysis, "gemini", "gemini-3.5-flash-lite", "deep")
        self.assertNotEqual(ollama, smaller)
        self.assertNotEqual(ollama, gemini)

    def test_default_rubric_weights_sum_to_one_hundred(self):
        self.assertEqual(sum(DEFAULT_SCORE_WEIGHTS.values()), 100)
        self.assertEqual(weighted_score({"entertainment": 100}, fallback=0), 20)

    def test_candidate_pool_exceeds_requested_count_and_respects_depth(self):
        self.assertGreater(get_candidate_pool_size(3, "deep"), 3)
        self.assertEqual(get_candidate_pool_size(15, "deep"), 30)
        self.assertLess(get_candidate_pool_size(3, "fast"), get_candidate_pool_size(3, "deep"))

    def test_clip_count_range_is_three_through_fifteen(self):
        self.assertEqual(validate_clip_count("3"), 3)
        self.assertEqual(validate_clip_count(15), 15)
        for value in (0, 1, 2, 16, "bad"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_clip_count(value)

    def test_weighted_scoring_keeps_visual_interest_independent_of_dialogue(self):
        ratings = {key: 0 for key in DEFAULT_SCORE_WEIGHTS}
        ratings["visual_interest"] = 100
        visual_score = weighted_score(ratings, fallback=0)
        ratings["audio_dialogue"] = 100
        ratings["visual_interest"] = 0
        dialogue_score = weighted_score(ratings, fallback=0)
        self.assertEqual(visual_score, 15)
        self.assertEqual(dialogue_score, 5)

    def test_final_selection_removes_duplicates_and_spreads_ties(self):
        items = [
            {"title": "Police chase starts", "description": "A police chase through downtown", "main_event": "Chase", "score": 90, "start_time": 0, "end_time": 20},
            {"title": "Downtown chase continues", "description": "Police chase through the city", "main_event": "Chase", "score": 88, "start_time": 8, "end_time": 25},
            {"title": "Boat flips near the pier", "description": "A boat turns over unexpectedly", "main_event": "Boat flips", "score": 89, "start_time": 480, "end_time": 500},
            {"title": "NPC falls off the bridge", "description": "An NPC falls during gameplay", "main_event": "NPC falls", "score": 88, "start_time": 950, "end_time": 970},
        ]
        selected = select_diverse_highlights(items, 3, duration=1000)
        self.assertEqual(len(selected), 3)
        self.assertNotIn(items[1], selected)
        self.assertEqual(len({item["start_time"] for item in selected}), 3)

    def test_timestamps_come_from_source_segments_and_duration_is_bounded(self):
        segments = [
            {"start": float(i * 10), "end": float(i * 10 + 10), "text": f"The boat crash happens on line {i}."}
            for i in range(10)
        ]
        valid = _sanitize_anchored_highlights([{
            "title": "Boat crash moment", "start_segment": 2, "end_segment": 4,
            "hook_sentence": "The boat crash happens on line 1.", "score": 80,
        }], segments)
        self.assertEqual((valid[0]["start_time"], valid[0]["end_time"]), (10.0, 40.0))
        short_segments = [
            {"start": 0.0, "end": 5.0, "text": "The boat crash starts."},
            {"start": 5.0, "end": 10.0, "text": "The boat crash ends."},
        ]
        too_short = _sanitize_anchored_highlights([{
            "title": "Boat crash", "start_segment": 1, "end_segment": 1,
            "hook_sentence": "The boat crash starts.",
        }], short_segments)
        self.assertEqual(len(too_short), 1)  # Kept as a verified moment; the render pipeline extends it.
        from shorts_generator.highlights import ensure_minimum_clip_duration
        expanded = ensure_minimum_clip_duration(too_short[0], 90)
        self.assertEqual(expanded["duration"], 60)
        self.assertTrue(expanded["duration_expanded"])
        self.assertIsNone(ensure_minimum_clip_duration(too_short[0], 30))

    def test_hour_long_video_discovers_extra_candidates_before_selection(self):
        labels = ["police chase", "boat collision", "npc reaction", "bridge explosion", "hidden cave", "mission escape"]
        segments = [
            {"start": float(i * 30), "end": float(i * 30 + 30),
             "text": f"The {labels[i // 20]} has a distinct setup and payoff."}
            for i in range(120)
        ]
        categories = ["action", "funny_gameplay", "discovery", "story", "visual_spectacle", "gameplay_event"]
        replies = ['{"content_type":"gaming commentary","density":"high"}']
        for index, category in enumerate(categories):
            replies.append(json.dumps({"highlights": [{
                "title": f"Event {index} payoff", "category": category,
                "description": f"A distinct event {index} unfolds and resolves.",
                "reason_selected": "The moment has a clear setup and payoff.",
                "viewer_engagement": "The unexpected change invites viewers to watch through.",
                "start_segment": 1, "end_segment": 2,
                "hook_sentence": f"The {labels[index]} has a distinct setup and payoff.",
                "hook": "Watch what happens next", "main_event": f"Unique {labels[index]}",
                "payoff": f"The {labels[index]} resolves clearly.", "confidence": 0.8,
                "score": 80 + index,
                "scores": {"entertainment": 80 + index, "visual_interest": 90},
            }]}, ensure_ascii=False))
        result = get_highlights(
            {"duration": 3600.0, "segments": segments}, num_clips=3,
            llm_fn=lambda _prompt: replies.pop(0), anchor_segments=True,
            analysis_depth="deep", requested_candidates=6,
        )
        self.assertEqual(len(result["candidates"]), 6)
        self.assertEqual(len(result["highlights"]), 3)
        self.assertGreater(result["analysis_summary"]["candidates_verified"], 3)
        self.assertTrue(all(10 <= item["duration"] <= 90 for item in result["highlights"]))

    def test_silent_video_candidates_are_anchored_to_vision_frame_evidence(self):
        response = json.dumps({"moments": [{
            "evidence_id": 1, "title": "NPC falls beside bridge", "category": "funny_gameplay",
            "description": "An NPC falls beside the bridge.",
            "reason_selected": "The visible unusual pose is a funny visual beat.",
            "viewer_engagement": "The unusual pose invites a second look.", "confidence": 0.9,
            "scores": {"visual_interest": 90, "entertainment": 85},
        }]})
        called = []
        result = get_highlights(
            {"duration": 120.0, "segments": []}, num_clips=3,
            llm_fn=lambda prompt: called.append(prompt) or response,
            anchor_segments=True,
            video_analysis={"scene_count": 4, "vision_observations": [{
                "time": 60.0, "description": "An NPC falls beside the bridge.",
                "category": "funny", "confidence": 0.85,
            }]},
        )
        self.assertEqual(len(called), 1)
        self.assertEqual(len(result["highlights"]), 1)
        candidate = result["highlights"][0]
        self.assertEqual((candidate["start_time"], candidate["end_time"]), (50.0, 70.0))
        self.assertEqual(candidate["evidence"][0]["type"], "vision_frame")
        self.assertEqual(result["analysis_summary"]["final_selected"], 1)

    def test_video_reconnaissance_samples_the_full_short_source(self):
        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest("OpenCV is optional in this environment")
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / "scene-sample.avi")
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), 5.0, (64, 64))
            if not writer.isOpened():
                self.skipTest("OpenCV has no MJPG writer")
            colors = [(0, 0, 255), (0, 255, 0), (255, 0, 0), (0, 255, 255)]
            for color in colors:
                for _ in range(10):
                    writer.write(np.full((64, 64, 3), color, dtype=np.uint8))
            writer.release()
            analysis = analyze_video_structure(path, depth="deep")
        self.assertTrue(analysis["available"])
        self.assertEqual(analysis["depth"], "deep")
        self.assertGreaterEqual(analysis["samples_analyzed"], 3)
        self.assertGreaterEqual(analysis["scene_count"], 2)
        self.assertAlmostEqual(analysis["duration"], 8.0, delta=0.2)


if __name__ == "__main__":
    unittest.main()
