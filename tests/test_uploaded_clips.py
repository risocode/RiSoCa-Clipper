import tempfile
import unittest
from pathlib import Path

from shorts_generator.uploaded_clips import match_upload, remember_upload


class UploadLedgerTests(unittest.TestCase):
    def test_same_file_and_overlapping_time_are_remembered_once(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = Path(folder) / "uploaded-clips.json"
            clip = Path(folder) / "clip.mp4"
            clip.write_bytes(b"clip")
            first = remember_upload(
                source="https://www.youtube.com/watch?v=abcdefghijk",
                start=10,
                end=70,
                file_path=str(clip),
                video_id="video-one",
                title="Monster Player NPC Reaction",
                publish_at="2026-12-01T05:35:00",
                ledger_path=ledger,
            )
            again = remember_upload(
                source="https://youtu.be/abcdefghijk",
                start=12,
                end=68,
                file_path=str(clip),
                video_id="video-one",
                title="Monster Player NPC Reaction",
                ledger_path=ledger,
            )
            self.assertEqual(first["youtube_video_id"], "video-one")
            self.assertEqual(again["youtube_video_id"], "video-one")
            matched = match_upload(
                source="https://www.youtube.com/watch?v=abcdefghijk",
                start=20,
                end=80,
                file_path="",
                ledger_path=ledger,
            )
            self.assertEqual(matched["youtube_video_id"], "video-one")
            later = match_upload(
                source="https://www.youtube.com/watch?v=abcdefghijk",
                start=400,
                end=460,
                file_path="",
                ledger_path=ledger,
            )
            self.assertIsNone(later)
            self.assertEqual(ledger.read_text(encoding="utf-8").count("video-one"), 1)
            other = remember_upload(
                source="https://www.youtube.com/watch?v=abcdefghijk",
                start=10,
                end=70,
                file_path=str(clip),
                video_id="video-two",
                title="Monster Player NPC Reaction",
                channel_id="second",
                ledger_path=ledger,
            )
            self.assertEqual(other["youtube_video_id"], "video-two")
            self.assertEqual(match_upload(file_path=str(clip), channel_id="default", ledger_path=ledger)["youtube_video_id"], "video-one")
            self.assertEqual(match_upload(file_path=str(clip), channel_id="second", ledger_path=ledger)["youtube_video_id"], "video-two")


if __name__ == "__main__":
    unittest.main()
