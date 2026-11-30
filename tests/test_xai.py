import unittest
from unittest import mock
from unittest.mock import patch

from shorts_generator.local.llm import list_xai_models
from shorts_generator.ollama_machines import parse_provider_choice


class XaiProviderTests(unittest.TestCase):
    def test_grok_is_a_provider_without_an_ollama_machine(self):
        self.assertEqual(parse_provider_choice("xai"), ("xai", None))

    def test_model_list_keeps_text_models(self):
        payload = {"data": [
            {"id": "grok-4"},
            {"id": "grok-2-image"},
            {"id": "grok-3-mini"},
            {"id": "whisper-test"},
        ]}
        response = mock.Mock()
        response.json.return_value = payload
        response.raise_for_status.return_value = None
        with patch("shorts_generator.local.llm.require_xai_key", return_value="xai-test-key-value"), \
             patch("shorts_generator.local.llm.requests.get", return_value=response) as get:
            names = list_xai_models()
        self.assertEqual(names, ["grok-3-mini", "grok-4"])
        self.assertIn("Authorization", get.call_args.kwargs["headers"])

    def test_missing_key_is_rejected(self):
        with patch("shorts_generator.config.XAI_API_KEY", ""):
            from shorts_generator.config import require_xai_key
            with self.assertRaises(RuntimeError):
                require_xai_key()


if __name__ == "__main__":
    unittest.main()
