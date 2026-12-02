import unittest

from shorts_generator.upload_metadata import DEFAULT_HASHTAGS, build_upload_metadata


class UploadMetadataTests(unittest.TestCase):
    def setUp(self):
        self.segments = [
            {"start": 0, "end": 8, "text": "A vacation story about beaches and hotels."},
            {"start": 8, "end": 15, "text": "I paid for two bad chairs instead of one good chair."},
            {"start": 15, "end": 22, "text": "The wheel snapped off, so I changed how I shop."},
        ]
        self.clip = {
            "start_time": 8,
            "end_time": 22,
            "title": "Why Cheap Chairs Cost More",
            "hook_sentence": "I paid for two bad chairs instead of one good chair.",
            "thumbnail_hooks": [
                "Two Bad Chairs",
                "One Good Chair",
                "The Wheel Snapped",
            ],
        }

    def test_metadata_uses_clip_passage_and_returns_three_hook_choices(self):
        metadata = build_upload_metadata(self.segments, self.clip)

        self.assertEqual(metadata["title"], self.clip["title"])
        self.assertIn("#Shorts", metadata["hashtags"])
        self.assertIn("#Gaming", metadata["hashtags"])
        self.assertNotIn("#Vacation", metadata["hashtags"])
        self.assertIn("#Shorts", metadata["description"])
        self.assertEqual(metadata["category_id"], "20")
        self.assertIn("Gaming", metadata["tags"])
        self.assertNotIn("#Gaming", metadata["tags"])
        self.assertEqual(len(metadata["thumbnail_hooks"]), 3)
        self.assertEqual(metadata["selected_thumbnail_hook"], 0)
        self.assertEqual(metadata["thumbnail_hooks"][0], "Two Bad Chairs")

    def test_every_clip_gets_ten_default_hashtags_then_five_of_its_own(self):
        metadata = build_upload_metadata(self.segments, self.clip, "9:16")
        tags = metadata["hashtags"]

        self.assertEqual(tags[:10], DEFAULT_HASHTAGS)
        self.assertEqual(len(tags), 15)
        self.assertEqual(len({tag.casefold() for tag in tags}), len(tags))
        for tag in metadata["hashtags"][10:]:
            self.assertNotIn(tag.casefold(), {item.casefold() for item in DEFAULT_HASHTAGS})
        self.assertIn("#Shorts", tags[10:])

    def test_a_regular_video_gets_five_clip_hashtags_without_shorts(self):
        metadata = build_upload_metadata(self.segments, dict(self.clip, duration=240), "9:16")
        self.assertEqual(metadata["hashtags"][:10], DEFAULT_HASHTAGS)
        self.assertEqual(len(metadata["hashtags"]), 15)
        self.assertNotIn("#Shorts", metadata["hashtags"])

    def test_ai_hook_title_becomes_the_upload_title(self):
        clip = dict(self.clip)
        clip["hook_title"] = "Two Bad Chairs / The Wheel Snapped"
        metadata = build_upload_metadata(self.segments, clip)
        self.assertEqual(metadata["title"], "Two Bad Chairs The Wheel Snapped")
        self.assertEqual(metadata["thumbnail_hooks"][0], "Two Bad Chairs The Wheel Snapped")
        self.assertEqual(len(metadata["thumbnail_hooks"]), 3)

    def test_invalid_model_hooks_fall_back_to_transcript_phrases(self):
        self.clip["thumbnail_hooks"] = ["It Gets Better", "Watch This", "A Big Surprise"]

        metadata = build_upload_metadata(self.segments, self.clip)

        self.assertEqual(len(metadata["thumbnail_hooks"]), 3)
        source_words = set("I paid for two bad chairs instead of one good chair the wheel snapped off so changed how shop".lower().split())
        for idea in metadata["thumbnail_hooks"]:
            self.assertTrue(set(idea.lower().split()).issubset(source_words))


if __name__ == "__main__":
    unittest.main()
