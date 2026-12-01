import unittest

from shorts_generator.model_router import route_grok_models, route_models


INSTALLED = [
    {"name": "qwen2.5:3b", "vision": False},
    {"name": "qwen2.5:7b", "vision": False},
    {"name": "qwen3-vl:8b", "vision": True},
]


class ModelRouterTests(unittest.TestCase):
    def test_automatic_keeps_each_task_on_a_fitting_local_model(self):
        plan = route_models(INSTALLED, "automatic")
        self.assertEqual(plan["highlight_model"], "qwen2.5:7b")
        self.assertEqual(plan["copy_model"], "qwen2.5:3b")
        self.assertEqual(plan["vision_model"], "qwen3-vl:8b")
        self.assertNotIn("qwen3-vl", plan["highlight_model"])

    def test_quality_uses_the_strongest_text_model_not_the_vision_model(self):
        plan = route_models(INSTALLED, "quality")
        self.assertEqual(plan["highlight_model"], "qwen2.5:7b")
        self.assertEqual(plan["copy_model"], "qwen2.5:7b")
        self.assertEqual(plan["vision_model"], "qwen3-vl:8b")

    def test_a_missing_midsize_model_falls_back_to_the_installed_text_model(self):
        plan = route_models([{"name": "qwen2.5:3b"}, {"name": "qwen3-vl:8b", "vision": True}], "balanced")
        self.assertEqual(plan["highlight_model"], "qwen2.5:3b")
        self.assertEqual(plan["copy_model"], "qwen2.5:3b")
        self.assertEqual(plan["vision_model"], "qwen3-vl:8b")

    def test_manual_vision_selection_does_not_take_the_highlight_job(self):
        plan = route_models(INSTALLED, "manual", "qwen3-vl:8b")
        self.assertEqual(plan["highlight_model"], "qwen2.5:7b")
        self.assertEqual(plan["vision_model"], "qwen3-vl:8b")

    def test_manual_text_selection_is_honored(self):
        plan = route_models(INSTALLED, "manual", "qwen2.5:3b")
        self.assertEqual(plan["highlight_model"], "qwen2.5:3b")
        self.assertEqual(plan["vision_model"], "qwen3-vl:8b")

    def test_an_unknown_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            route_models(INSTALLED, "cloud")


GROK_MODELS = [
    "grok-4.20-0309-non-reasoning",
    "grok-4.20-0309-reasoning",
    "grok-4.20-multi-agent-0309",
    "grok-4.3",
    "grok-4.5",
    "grok-4.6",
    "grok-4.7",
]


class GrokRouterTests(unittest.TestCase):
    def test_automatic_uses_the_newest_model_for_highlights_and_the_fast_model_for_titles(self):
        plan = route_grok_models(GROK_MODELS, "automatic")
        self.assertEqual(plan["highlight_model"], "grok-4.7")
        self.assertEqual(plan["copy_model"], "grok-4.20-0309-non-reasoning")
        self.assertEqual(plan["vision_model"], "grok-4.7")

    def test_a_dated_snapshot_does_not_outrank_the_current_flagship(self):
        plan = route_grok_models(GROK_MODELS, "quality")
        self.assertEqual(plan["highlight_model"], "grok-4.7")
        self.assertEqual(plan["copy_model"], "grok-4.7")
        self.assertEqual(plan["vision_model"], "grok-4.7")

    def test_balanced_keeps_the_newest_model_for_the_hardest_jobs_only(self):
        plan = route_grok_models(GROK_MODELS, "balanced")
        self.assertEqual(plan["highlight_model"], "grok-4.6")
        self.assertEqual(plan["copy_model"], "grok-4.20-0309-non-reasoning")
        self.assertEqual(plan["vision_model"], "grok-4.6")

    def test_manual_selection_is_used_for_highlights(self):
        plan = route_grok_models(GROK_MODELS, "manual", "grok-4.3")
        self.assertEqual(plan["highlight_model"], "grok-4.3")
        self.assertEqual(plan["copy_model"], "grok-4.20-0309-non-reasoning")
        self.assertEqual(plan["vision_model"], "grok-4.3")


if __name__ == "__main__":
    unittest.main()
