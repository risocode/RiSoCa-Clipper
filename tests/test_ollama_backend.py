import json
import base64
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from shorts_generator.local import llm


class OllamaBackendTests(unittest.TestCase):
    @patch("shorts_generator.local.llm.call_gemini_llm")
    def test_dashboard_can_dispatch_to_gemini_model(self, call):
        call.return_value = '{"ok":true}'
        result = llm.call_local_llm(
            "prompt", provider="gemini", model="gemini-3.5-flash-lite",
        )
        self.assertEqual(result, '{"ok":true}')
        call.assert_called_once_with("prompt", model="gemini-3.5-flash-lite")

    @patch("shorts_generator.config.GEMINI_API_KEY", "AQ.test-key-format-is-supported")
    def test_gemini_key_validator_accepts_current_key_format(self):
        from shorts_generator.config import require_gemini_key

        self.assertEqual(require_gemini_key(), "AQ.test-key-format-is-supported")

    @patch("shorts_generator.local.llm.require_gemini_key", return_value="AQ.test-key-format-is-supported")
    @patch("google.genai.Client")
    def test_gemini_request_uses_a_bounded_timeout(self, client_class, _key):
        client = Mock()
        client.models.generate_content.return_value = SimpleNamespace(text='{"ok":true}')
        client_class.return_value = client

        result = llm.call_gemini_llm("prompt", model="gemini-3.5-flash-lite")

        self.assertEqual(result, '{"ok":true}')
        options = client_class.call_args.kwargs["http_options"]
        self.assertEqual(options.timeout, int(llm.GEMINI_TIMEOUT_SECONDS * 1000))
        client.models.generate_content.assert_called_once()

    @patch("shorts_generator.local.llm.requests.get")
    def test_preflight_accepts_configured_model(self, get):
        response = Mock()
        response.json.return_value = {"models": [{"name": llm.OLLAMA_MODEL}]}
        get.return_value = response
        llm.check_ollama()
        get.assert_called_once_with(f"{llm.OLLAMA_BASE_URL}/api/tags", timeout=5)

    @patch("shorts_generator.local.llm.call_ollama_llm")
    @patch("shorts_generator.local.llm.LLM_PROVIDER", "ollama")
    def test_local_dispatch_passes_cancellation_to_ollama(self, call):
        event = threading.Event()
        call.return_value = "{}"
        self.assertEqual(llm.call_local_llm("prompt", model="qwen2.5:3b", cancel_event=event), "{}")
        call.assert_called_once_with("prompt", model="qwen2.5:3b", cancel_event=event)

    @patch("shorts_generator.local.llm.requests.post")
    def test_chat_streams_json_from_configured_local_model(self, post):
        response = Mock()
        response.iter_lines.return_value = [
            json.dumps({"message": {"content": '{"ok":'}, "done": False}),
            json.dumps({"message": {"content": "true}"}, "done": True}),
        ]
        post.return_value = response
        self.assertEqual(llm.call_ollama_llm("return json"), '{"ok":true}')
        args, kwargs = post.call_args
        self.assertEqual(args[0], f"{llm.OLLAMA_BASE_URL}/api/chat")
        self.assertEqual(kwargs["json"]["model"], llm.OLLAMA_MODEL)
        self.assertEqual(kwargs["json"]["format"], "json")
        self.assertTrue(kwargs["json"]["stream"])
        self.assertTrue(kwargs["stream"])
        self.assertEqual(kwargs["json"]["options"]["num_predict"], 2048)

    @patch("shorts_generator.local.llm.requests.post")
    def test_empty_thinking_response_is_retried_for_visible_json(self, post):
        empty = Mock()
        empty.iter_lines.return_value = [json.dumps({
            "message": {"content": "", "thinking": "private reasoning is not the answer"}, "done": True,
        })]
        answer = Mock()
        answer.iter_lines.return_value = [json.dumps({"message": {"content": "{\"ok\":true}"}, "done": True})]
        post.side_effect = [empty, answer]

        self.assertEqual(llm.call_ollama_llm("return json"), "{\"ok\":true}")
        self.assertEqual(post.call_count, 2)
        retry_payload = post.call_args_list[1].kwargs["json"]
        self.assertIn("non-empty JSON answer", retry_payload["messages"][0]["content"])
        self.assertEqual(retry_payload["options"]["num_predict"], 4096)
        self.assertFalse(retry_payload["think"])

    @patch("shorts_generator.local.llm.requests.post")
    def test_json_left_in_thinking_is_used_when_the_answer_channel_is_blank(self, post):
        response = Mock()
        response.iter_lines.return_value = [json.dumps({
            "message": {"content": "", "thinking": "The requested object is {\"ok\": true}."},
            "done": True,
        })]
        post.return_value = response
        self.assertEqual(llm.call_ollama_llm("return json"), "{\"ok\": true}")
        self.assertEqual(post.call_count, 1)

    @patch("shorts_generator.local.llm.requests.post")
    def test_repeat_abort_keeps_a_finished_json_object(self, post):
        response = Mock()
        response.iter_lines.return_value = [
            json.dumps({"message": {"content": "{\"ok\": true}"}, "done": False}),
            json.dumps({"error": "prediction aborted, token repeat limit reached"}),
        ]
        post.return_value = response
        self.assertEqual(llm.call_ollama_llm("return json"), "{\"ok\": true}")
        self.assertEqual(post.call_count, 1)

    @patch("shorts_generator.local.llm.requests.post")
    def test_unfinished_repeat_abort_retries_with_a_stronger_penalty(self, post):
        aborted = Mock()
        aborted.iter_lines.return_value = [
            json.dumps({"message": {"content": "{\"ok\":"}, "done": False}),
            json.dumps({"error": "prediction aborted, token repeat limit reached"}),
        ]
        answer = Mock()
        answer.iter_lines.return_value = [json.dumps({"message": {"content": "{\"ok\":true}"}, "done": True})]
        post.side_effect = [aborted, answer]

        self.assertEqual(llm.call_ollama_llm("return json"), "{\"ok\":true}")
        self.assertEqual(post.call_count, 2)
        retry_payload = post.call_args_list[1].kwargs["json"]
        self.assertIn("repeated itself", retry_payload["messages"][0]["content"])
        self.assertEqual(retry_payload["options"]["repeat_penalty"], 1.35)
        self.assertEqual(retry_payload["options"]["num_predict"], 1536)

    @patch("shorts_generator.local.llm.requests.post")
    def test_thinking_text_is_reported_while_the_model_works(self, post):
        response = Mock()
        response.iter_lines.return_value = [
            json.dumps({"message": {"thinking": "The chase starts here. "}, "done": False}),
            json.dumps({"message": {"content": "{\"ok\":true}"}, "done": True}),
        ]
        post.return_value = response
        seen = []
        llm.call_ollama_llm("return json", activity_callback=lambda phase, text: seen.append((phase, text)))
        self.assertIn(("thinking", "The chase starts here."), seen)
        self.assertIn(("answer", "{\"ok\":true}"), seen)

    @patch("shorts_generator.local.llm.requests.post")
    def test_two_empty_ollama_answers_return_a_clear_error(self, post):
        response = Mock()
        response.iter_lines.return_value = [json.dumps({"message": {"content": "", "thinking": ""}, "done": True})]
        post.return_value = response
        with self.assertRaisesRegex(RuntimeError, "without visible answer text"):
            llm.call_ollama_llm("return json")
        self.assertEqual(post.call_count, 2)

    @patch("shorts_generator.local.llm.requests.post")
    def test_vision_model_receives_frames_only_at_local_ollama_endpoint(self, post):
        response = Mock()
        response.json.return_value = {"message": {"content": '{"observations":[]}'} }
        post.return_value = response
        image = b"local-frame-bytes"
        answer = llm.call_ollama_vision("Describe visible details", [image], model="qwen3-vl:8b")
        self.assertEqual(answer, '{"observations":[]}')
        url = post.call_args.args[0]
        payload = post.call_args.kwargs["json"]
        self.assertIn("127.0.0.1", url)
        self.assertEqual(payload["model"], "qwen3-vl:8b")
        self.assertEqual(payload["messages"][0]["images"], [base64.b64encode(image).decode("ascii")])

    @patch("shorts_generator.local.llm.requests.post")
    def test_cancel_closes_a_live_ollama_stream(self, post):
        started = threading.Event()
        closed = threading.Event()

        class BlockingResponse:
            def raise_for_status(self):
                pass

            def iter_lines(self, decode_unicode=True):
                started.set()
                closed.wait(3)
                if False:
                    yield ""

            def close(self):
                closed.set()

        post.return_value = BlockingResponse()
        cancel_event = threading.Event()
        errors = []

        def call():
            try:
                llm.call_ollama_llm("return json", cancel_event=cancel_event)
            except Exception as exc:  # captured from the worker thread
                errors.append(exc)

        caller = threading.Thread(target=call)
        caller.start()
        self.assertTrue(started.wait(1))
        cancel_event.set()
        caller.join(1)
        self.assertFalse(caller.is_alive())
        self.assertTrue(closed.is_set())
        self.assertEqual(len(errors), 1)
        self.assertIn("cancelled", str(errors[0]).lower())


if __name__ == "__main__":
    unittest.main()
