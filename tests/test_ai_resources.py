import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shorts_generator import ai_resources
from shorts_generator import dashboard


class AIResourceTests(unittest.TestCase):
    def test_windows_settings_stay_under_the_project_and_override_is_honored(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"CLIPPER_CONFIG_DIR": directory}, clear=False):
                self.assertEqual(ai_resources.resolve_ai_config_dir(), Path(directory).resolve())
        with patch.object(ai_resources.os, "name", "nt"), patch.dict(os.environ, {"CLIPPER_CONFIG_DIR": ""}, clear=False):
            resolved = ai_resources.resolve_ai_config_dir()
        self.assertEqual(resolved, (ai_resources.AI_ROOT / "Config").resolve())
        self.assertNotIn("clipper-state", resolved.as_posix())

    def test_central_store_paths_live_under_ai_root(self):
        self.assertEqual(ai_resources.OLLAMA_MODELS_DIR, ai_resources.AI_ROOT / "Models" / "Ollama")
        self.assertEqual(ai_resources.CACHE_PROCESSING, ai_resources.AI_ROOT / "Cache" / "Processing")
        self.assertEqual(ai_resources.CACHE_WHISPER, ai_resources.AI_ROOT / "Cache" / "Whisper")
        self.assertEqual(ai_resources.AI_TEMP_DIR, ai_resources.AI_ROOT / "Temp")

    def test_directory_size_and_human_readable_size(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "one.bin").write_bytes(b"1234")
            child = root / "nested"
            child.mkdir()
            (child / "two.bin").write_bytes(b"567890")
            self.assertEqual(ai_resources.directory_bytes(root), 10)
        self.assertEqual(ai_resources.format_bytes(1024), "1.0 KB")

    def test_selected_models_are_saved_as_plain_project_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "ai-settings.json"
            with patch.object(ai_resources, "AI_SETTINGS_PATH", settings_path):
                saved = ai_resources.save_selected_models("qwen2.5:7b", "qwen3-vl:8b")
                loaded = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["selected_text_model"], "qwen2.5:7b")
            self.assertEqual(loaded["selected_vision_model"], "qwen3-vl:8b")

    def test_empty_vision_selection_disables_local_vision(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "ai-settings.json"
            with patch.object(ai_resources, "AI_SETTINGS_PATH", settings_path):
                ai_resources.save_selected_models("qwen2.5:3b", "")
                self.assertEqual(ai_resources.selected_vision_model("qwen3-vl:8b"), "")

    def test_safe_cache_clear_never_removes_model_or_whisper_weights(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "AI"
            model_dir = root / "Models" / "Ollama"
            whisper_dir = root / "Cache" / "Whisper"
            temp_dir = root / "Temp"
            vision_dir = root / "Cache" / "Vision"
            transcription_dir = root / "Cache" / "Transcription"
            processing_dir = root / "Cache" / "Processing"
            for folder in (model_dir, whisper_dir, temp_dir, vision_dir, transcription_dir, processing_dir):
                folder.mkdir(parents=True)
                (folder / "sample.bin").write_bytes(b"cache")
            with (
                patch.object(dashboard, "AI_ROOT", root),
                patch.object(dashboard, "AI_TEMP_DIR", temp_dir),
                patch.object(dashboard, "CACHE_VISION", vision_dir),
                patch.object(dashboard, "CACHE_TRANSCRIPTION", transcription_dir),
                patch.object(dashboard, "CACHE_PROCESSING", processing_dir),
            ):
                cleared = dashboard._clear_safe_ai_caches()
            self.assertGreater(cleared, 0)
            self.assertTrue((model_dir / "sample.bin").is_file())
            self.assertTrue((whisper_dir / "sample.bin").is_file())
            self.assertEqual(list(temp_dir.iterdir()), [])
            self.assertEqual(list(vision_dir.iterdir()), [])
            self.assertEqual(list(transcription_dir.iterdir()), [])
            self.assertEqual(list(processing_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
