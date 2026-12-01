import random
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from shorts_generator import branding


class BrandingDiscoveryTests(unittest.TestCase):
    def test_pricedown_is_listed_for_the_title(self):
        fonts = branding.branding_title_fonts()
        pricedown = next(item for item in fonts if item["family"] == "Pricedown")
        self.assertEqual(pricedown["ass_family"], "Pricedown Black")
        self.assertEqual(pricedown["filename"], "Pricedown.otf")
        self.assertTrue(pricedown["url"].endswith("/api/branding/fonts/Pricedown.otf"))
        self.assertTrue(Path(pricedown["path"]).is_file())
        self.assertEqual(branding.resolve_branding_font("Pricedown.otf").name, "Pricedown.otf")
        self.assertIsNone(branding.resolve_branding_font(r"..\Pricedown.otf"))


    def test_discovers_existing_top_and_bottom_assets(self):
        assets = branding.discover_branding_assets()
        top_names = {item["filename"] for item in assets["top_logo"]}
        bottom_names = {item["filename"] for item in assets["bottom_follow"]}
        self.assertIn("risoca-top-logo-v1.png", top_names)
        self.assertIn("risoca-top-logo-v2.png", top_names)
        self.assertIn("risoca-bottom-follow-for-more-v1.png", bottom_names)
        self.assertIn("risoca-bottom-follow-for-more-v2.png", bottom_names)

    def test_combinations_cover_all_four_pairs(self):
        combos = branding.branding_combinations()
        pairs = {(item["top_logo"], item["bottom_follow"]) for item in combos}
        self.assertEqual(len(pairs), 4)


class BrandingSelectionTests(unittest.TestCase):
    def test_independent_random_selection_hits_all_four_combinations(self):
        settings = branding.normalize_branding_settings({
            "branding_random": True,
            "branding_top_logo": True,
            "branding_bottom_follow": True,
        })
        rng = random.Random(7)
        pairs = []
        for _ in range(200):
            choice = branding.select_clip_branding(settings, mode="new", rng=rng)
            pairs.append((choice["top_logo"], choice["bottom_follow"]))
        counts = Counter(pairs)
        self.assertEqual(len(counts), 4)
        for count in counts.values():
            self.assertGreaterEqual(count, 20)

    def test_manual_versions_are_respected_when_random_is_off(self):
        settings = branding.normalize_branding_settings({
            "branding_random": False,
            "branding_top_logo_version": "v2",
            "branding_bottom_follow_version": "v1",
        })
        choice = branding.select_clip_branding(settings, mode="new", rng=random.Random(1))
        self.assertEqual(choice["top_logo"], "risoca-top-logo-v2.png")
        self.assertEqual(choice["bottom_follow"], "risoca-bottom-follow-for-more-v1.png")
        self.assertFalse(choice["randomized"])

    def test_retain_keeps_previous_selection(self):
        previous = {
            "top_logo": "risoca-top-logo-v1.png",
            "bottom_follow": "risoca-bottom-follow-for-more-v2.png",
            "randomized": True,
        }
        choice = branding.select_clip_branding(
            branding.DEFAULT_BRANDING_SETTINGS, previous=previous, mode="retain",
            rng=random.Random(99),
        )
        self.assertEqual(choice["top_logo"], previous["top_logo"])
        self.assertEqual(choice["bottom_follow"], previous["bottom_follow"])
        self.assertTrue(choice["randomized"])

    def test_missing_assets_are_never_selected(self):
        empty = Path(__file__).resolve().parent / "_missing_branding"
        with patch.object(branding, "branding_root", return_value=empty):
            choice = branding.select_clip_branding(branding.DEFAULT_BRANDING_SETTINGS, mode="new")
        self.assertIsNone(choice["top_logo"])
        self.assertIsNone(choice["bottom_follow"])
        self.assertFalse(choice["top_logo_enabled"])
        self.assertFalse(choice["bottom_follow_enabled"])

    def test_public_metadata_omits_filesystem_paths(self):
        choice = branding.select_clip_branding(
            branding.DEFAULT_BRANDING_SETTINGS, mode="new", rng=random.Random(3),
        )
        public = branding.public_branding_meta(choice)
        self.assertIn("top_logo", public)
        self.assertNotIn("top_logo_path", public)
        self.assertNotIn("bottom_follow_path", public)
        self.assertNotIn("second_logo_path", public)
        self.assertFalse(choice["second_logo_enabled"])
        self.assertNotIn("gta6-logo.png", {item["filename"] for item in branding.discover_branding_assets()["top_logo"]})

    def test_optional_gta_logo_is_separate_from_the_risoca_logo(self):
        settings = branding.normalize_branding_settings({"branding_second_logo": True})
        choice = branding.select_clip_branding(settings, mode="new", rng=random.Random(1))
        self.assertEqual(choice["second_logo"], "gta6-logo.png")
        self.assertTrue(choice["second_logo_enabled"])
        self.assertTrue(Path(choice["second_logo_path"]).is_file())
        self.assertNotEqual(choice["top_logo"], "gta6-logo.png")

    def test_title_font_is_separate_from_caption_defaults(self):
        settings = branding.normalize_branding_settings({
            "branding_title_font_size": 70,
            "branding_title_font_family": "Montserrat",
            "branding_title_font_style": "regular",
        })
        self.assertEqual(settings["branding_title_font_size"], 70)
        self.assertEqual(settings["branding_title_font_family"], "Montserrat")
        self.assertEqual(settings["branding_title_font_style"], "regular")
        choice = branding.select_clip_branding(settings, mode="new", rng=random.Random(1))
        self.assertEqual(choice["title_font_size"], 70)
        self.assertEqual(choice["title_font_family"], "Montserrat")
        self.assertEqual(choice["title_font_style"], "regular")
        self.assertEqual(choice["title_highlight"], "")
        custom = branding.normalize_branding_settings({"branding_title_highlight": " gta 6,  GTA VI "})
        self.assertEqual(custom["branding_title_highlight"], "gta 6, GTA VI")
        self.assertEqual(branding.select_clip_branding(custom, mode="new", rng=random.Random(1))["title_highlight"], "gta 6, GTA VI")
        broken = branding.normalize_branding_settings({"branding_title_font_style": "script", "branding_title_font_size": 9})
        self.assertEqual(broken["branding_title_font_style"], "bold_italic")
        self.assertEqual(broken["branding_title_font_size"], 28)


if __name__ == "__main__":
    unittest.main()
