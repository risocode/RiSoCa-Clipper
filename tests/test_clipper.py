import tempfile
import unittest
from pathlib import Path

from shorts_generator.local.clipper import (
    _append_branding_overlays,
    _crop_dimensions,
    _hook_title_ass_document,
    _hook_title_lines,
    _hook_title_top,
    _write_clip_ass_captions,
    _write_clip_captions,
)


class NativeCropResolutionTests(unittest.TestCase):
    def test_portrait_crop_uses_source_pixels_without_upscaling(self):
        self.assertEqual(_crop_dimensions(1920, 1080, "9:16"), (608, 1080))
        self.assertEqual(_crop_dimensions(854, 480, "9:16"), (270, 480))

    def test_square_crop_uses_native_source_pixels(self):
        self.assertEqual(_crop_dimensions(1920, 1080, "1:1"), (1080, 1080))


class ClipCaptionTests(unittest.TestCase):
    def test_srt_is_trimmed_and_shifted_to_clip_time(self):
        segments = [
            {"start": 9.0, "end": 10.2, "text": "before clip"},
            {"start": 10.0, "end": 11.0, "text": "opening line"},
            {"start": 11.5, "end": 13.0, "text": "ending line"},
            {"start": 13.0, "end": 14.0, "text": "after clip"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            output = str(Path(tmp) / "short.mp4")
            caption_path = _write_clip_captions(segments, 10.5, 12.0, output)
            text = Path(caption_path).read_text(encoding="utf-8-sig")
        self.assertIn("00:00:00,000 --> 00:00:00,500", text)
        self.assertIn("00:00:01,000 --> 00:00:01,500", text)
        self.assertNotIn("before clip", text)
        self.assertNotIn("after clip", text)

    def test_long_caption_text_is_wrapped_into_readable_lines(self):
        text = "This is a long spoken sentence that should wrap into shorter lines for a vertical clip."
        with tempfile.TemporaryDirectory() as tmp:
            caption_path = _write_clip_captions(
                [{"start": 0.0, "end": 8.0, "text": text}], 0.0, 8.0,
                str(Path(tmp) / "short.mp4"),
            )
            srt = Path(caption_path).read_text(encoding="utf-8-sig")
        caption_lines = srt.split("\n", 2)[2].strip().splitlines()
        self.assertGreater(len(caption_lines), 1)
        self.assertTrue(all(len(line) <= 34 for line in caption_lines))
        self.assertEqual(" ".join(caption_lines), text)

    def test_word_timed_srt_uses_the_spoken_word_boundaries(self):
        words = [
            {"start": 5.0, "end": 5.15, "word": "I"},
            {"start": 5.15, "end": 5.35, "word": " know"},
            {"start": 5.35, "end": 5.52, "word": " the"},
            {"start": 5.52, "end": 5.87, "word": " answer"},
            {"start": 5.87, "end": 5.90, "word": "."},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            caption_path = _write_clip_captions(
                [{"start": 5.0, "end": 6.0, "text": "I know the answer.", "words": words}],
                5.0, 9.0, str(Path(tmp) / "short.mp4"),
            )
            srt = Path(caption_path).read_text(encoding="utf-8-sig")
        self.assertIn("00:00:00,000 --> 00:00:00,900", srt)
        self.assertIn("I know the answer.", srt)

    def test_ass_highlights_each_word_at_its_own_time_and_supports_red(self):
        words = [
            {"start": 5.0, "end": 5.15, "word": "I"},
            {"start": 5.15, "end": 5.35, "word": " know"},
            {"start": 5.35, "end": 5.52, "word": " the"},
            {"start": 5.52, "end": 5.87, "word": " answer"},
            {"start": 5.87, "end": 5.90, "word": "."},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            caption_path = _write_clip_ass_captions(
                [{"start": 5.0, "end": 6.0, "text": "I know the answer.", "words": words}],
                5.0, 9.0, str(Path(tmp) / "short.mp4"), 608, 1080,
                caption_position="bottom", highlight_color="red",
                font_family="Arial",
            )
            ass = Path(caption_path).read_text(encoding="utf-8-sig")
        events = [line for line in ass.splitlines() if line.startswith("Dialogue:")]
        self.assertEqual(len(events), 4)
        self.assertIn("Dialogue: 0,0:00:00.00,0:00:00.15", events[0])
        self.assertIn(r"{\c&H000000FF&\b1}I{\rDefault}", events[0])
        self.assertIn(r"{\c&H000000FF&\b1}know{\rDefault}", events[1])
        for word in ("I", "know", "the", "answer."):
            self.assertIn(word, ass)
        style = next(line for line in ass.splitlines() if line.startswith("Style: Default,"))
        fields = style.removeprefix("Style: Default,").split(",")
        self.assertEqual(fields[17], "2")  # Bottom Center is the default.
        self.assertEqual(fields[1], "44")

    def test_center_position_and_caption_style_settings_are_written_to_ass(self):
        with tempfile.TemporaryDirectory() as tmp:
            caption_path = _write_clip_ass_captions(
                [{"start": 0.0, "end": 2.0, "text": "Centered text."}],
                0.0, 2.0, str(Path(tmp) / "center.mp4"), 608, 1080,
                caption_position="center", font_size=68, font_family="Arial",
                font_style="italic", outline=5, shadow=2,
            )
            ass = Path(caption_path).read_text(encoding="utf-8-sig")
        fields = next(line for line in ass.splitlines() if line.startswith("Style: Default,")).removeprefix("Style: Default,").split(",")
        self.assertEqual((fields[0], fields[1], fields[6], fields[7]), ("Arial", "68", "0", "-1"))
        self.assertEqual((fields[15], fields[16], fields[17]), ("5", "2", "5"))

    def test_legacy_segment_timing_still_generates_plain_ass_captions(self):
        with tempfile.TemporaryDirectory() as tmp:
            caption_path = _write_clip_ass_captions(
                [{"start": 10.0, "end": 12.0, "text": "A readable fallback caption."}],
                10.0, 12.0, str(Path(tmp) / "short.mp4"), 608, 1080,
                font_family="Arial", font_size=52,
            )
            ass = Path(caption_path).read_text(encoding="utf-8-sig")
        self.assertIn("Dialogue: 0,0:00:00.00,0:00:02.00", ass)
        self.assertIn(r"A readable\Nfallback caption.", ass)

    def test_long_caption_text_is_wrapped_into_readable_lines(self):
        text = "This is a long spoken sentence that should wrap into shorter lines for a vertical clip."
        with tempfile.TemporaryDirectory() as tmp:
            caption_path = _write_clip_captions(
                [{"start": 0.0, "end": 8.0, "text": text}], 0.0, 8.0,
                str(Path(tmp) / "short.mp4"),
            )
            srt = Path(caption_path).read_text(encoding="utf-8-sig")
        caption_lines = srt.split("\n", 2)[2].strip().splitlines()
        self.assertGreater(len(caption_lines), 1)
        self.assertTrue(all(len(line) <= 34 for line in caption_lines))
        self.assertEqual(" ".join(caption_lines), text)


class HookTitleOverlayTests(unittest.TestCase):
    def test_hook_title_is_one_short_uppercase_line(self):
        self.assertEqual(
            _hook_title_lines("Hey Mom I Just Won / You 44 Thousand"),
            ["HEY MOM I", "JUST WON"],
        )
        self.assertEqual(
            _hook_title_lines("Hey Mom I Just Won You 44"),
            ["HEY MOM I", "JUST WON YOU 44"],
        )
        self.assertEqual(_hook_title_lines("Car Flip Pass"), ["CAR FLIP PASS"])
        self.assertEqual(_hook_title_lines(""), [])
        self.assertEqual(
            _hook_title_lines("Hidden Mechanics In GTA 6"),
            ["HIDDEN MECHANICS IN", "GTA 6"],
        )
        self.assertEqual(
            _hook_title_lines("If You Steal a Car in GTA 6, / I'll Pay For It!"),
            ["IF YOU STEAL", "A CAR IN GTA 6"],
        )
        self.assertEqual(
            _hook_title_lines("One Two Three Four Five Six Last Lap", "LAST LAP"),
            ["ONE TWO THREE", "FOUR FIVE SIX LAST LAP"],
        )
        self.assertEqual(
            _hook_title_lines("If You Steal a Car in GTA 6, / I'll Pay For It!", "MONEY"),
            ["IF YOU STEAL", "A CAR IN GTA"],
        )
        money = _hook_title_ass_document(
            ["HIDDEN MECHANICS IN", "THE MONEY"], 1080, 1920, 12.0, 100,
            {"title_highlight": "MONEY"},
        )
        self.assertIn("{\\c&H004AE1FF&}MONEY{\\c&H00FFFFFF&}", money)
        self.assertNotIn("{\\c&H004AE1FF&}GTA", money)

    def test_title_is_drawn_under_the_top_logo_for_the_whole_clip(self):
        png = Path(__file__).resolve().parents[1] / "asssets" / "branding" / "top-logo" / "risoca-top-logo-v1.png"
        branding = {
            "top_logo_enabled": True,
            "top_logo_path": str(png),
            "top_logo_width": 46,
            "top_logo_margin": 4,
            "title_margin": 18,
        }
        top = _hook_title_top(1080, 1920, branding)
        wider = dict(branding, top_logo_width=90, top_logo_margin=16)
        self.assertEqual(top, _hook_title_top(1080, 1920, wider))
        self.assertEqual(top, int(round(1920 * 0.18)))
        document = _hook_title_ass_document(
            ["HEY MOM I JUST WON", "YOU 44 THOUSAND"], 1080, 1920, 65.0, top,
        )
        self.assertIn("PlayResX: 1080", document)
        self.assertIn("PlayResY: 1920", document)
        self.assertIn("&H00FFFFFF", document)
        self.assertNotIn("&H004AE1FF", document)
        self.assertIn("HEY MOM I JUST WON", document)
        self.assertIn("YOU 44 THOUSAND", document)
        self.assertIn("{\\an8}", document)
        self.assertIn("0:01:05.00", document)
        styles = [line for line in document.splitlines() if line.startswith("Style:")]
        self.assertEqual(styles[0].split(",")[18], "8")
        self.assertEqual(styles[1].split(",")[18], "8")
        self.assertEqual(styles[0].split(",")[2], styles[1].split(",")[2])
        margin = int(styles[0].split(",")[21])
        self.assertEqual(margin, top)
        self.assertGreater(int(styles[1].split(",")[21]), margin)
        side = styles[0].split(",")
        self.assertEqual(side[19], side[20])
        highlighted = _hook_title_ass_document(
            ["HIDDEN MECHANICS IN", "GTA 6"], 1080, 1920, 29.0, top,
            {"title_highlight": "GTA 6"},
        )
        self.assertIn("{\\c&H004AE1FF&}GTA 6{\\c&H00FFFFFF&}", highlighted)
        self.assertIn("HIDDEN MECHANICS IN", highlighted)
        self.assertNotIn("{\\c&H004AE1FF&}HIDDEN", highlighted)
        styled = _hook_title_ass_document(
            ["ONE SHORT HOOK"], 1080, 1920, 12.0, top,
            {"title_font_size": 60, "title_font_family": "Montserrat", "title_font_style": "regular"},
        )
        style = next(line for line in styled.splitlines() if line.startswith("Style:"))
        fields = style.split(",")
        self.assertEqual(fields[1], "Montserrat")
        self.assertEqual(fields[7], "0")
        self.assertEqual(fields[8], "0")
        self.assertGreater(int(fields[2]), 40)

    def test_follow_logo_is_centered_from_five_seconds_for_two_seconds(self):
        png = Path(__file__).resolve().parents[1] / "asssets" / "branding" / "bottom-follow" / "risoca-bottom-follow-for-more-v1.png"
        graph = []
        label, inputs, index = _append_branding_overlays(
            graph, "framed", crop_w=1080, crop_h=1920, duration=60,
            branding={
                "bottom_follow_enabled": True,
                "bottom_follow_path": str(png),
                "bottom_follow_width": 67,
            },
            next_input_index=1,
        )
        self.assertEqual(label, "with_follow")
        self.assertEqual(index, 2)
        self.assertIn(str(png.resolve()), inputs)
        overlay = graph[-1]
        self.assertIn("overlay=(W-w)/2:(H-h)/2", overlay)
        self.assertIn("enable='between(t\\,5\\,7)'", overlay)
        self.assertNotIn("H-h-", overlay)

        skipped = []
        short_label, short_inputs, short_index = _append_branding_overlays(
            skipped, "framed", crop_w=1080, crop_h=1920, duration=5,
            branding={"bottom_follow_enabled": True, "bottom_follow_path": str(png)},
            next_input_index=1,
        )
        self.assertEqual(short_label, "framed")
        self.assertEqual(short_inputs, [])
        self.assertEqual(short_index, 1)
        self.assertEqual(skipped, [])


class TitleFontCatalogTests(unittest.TestCase):
    def test_pricedown_is_a_title_font_and_not_a_caption_font(self):
        from shorts_generator.local.clipper import available_caption_fonts, available_title_fonts, find_caption_font_file

        self.assertIn("Pricedown", available_title_fonts())
        self.assertNotIn("Pricedown", available_caption_fonts())
        font = find_caption_font_file("Pricedown")
        self.assertIsNotNone(font)
        self.assertEqual(font.name, "Pricedown.otf")
        document = _hook_title_ass_document(
            ["GTA 6"], 1080, 1920, 5.0, 100,
            {"title_font_family": "Pricedown", "title_font_style": "regular"},
        )
        self.assertIn(",Pricedown Black,", document)
        self.assertIsNotNone(find_caption_font_file("Pricedown Black"))
        import tempfile
        from shorts_generator.local.clipper import _write_hook_title_ass
        with tempfile.TemporaryDirectory() as folder:
            ass_path = _write_hook_title_ass(
                "Hidden Mechanics In GTA 6", str(Path(folder) / "clip.mp4"),
                1080, 1920, 8.0,
                {"title_font_family": "Pricedown", "title_font_style": "bold_italic"},
            )
            written = Path(ass_path).read_text(encoding="utf-8-sig")
        self.assertIn(",Pricedown Black,", written)
        self.assertNotIn("DejaVu", written)
        self.assertNotIn(",Arial,", written)


if __name__ == "__main__":
    unittest.main()
