import json
import os
import unittest
from unittest.mock import Mock, patch

import requests

from shorts_generator.branding import public_branding_meta
from shorts_generator.local import llm
from shorts_generator.ollama_machines import (
    LOCAL_OLLAMA_URL,
    cloud_fallback_machine,
    local_standalone_mode,
    parse_provider_choice,
    provider_choice_state,
    resolve_machine,
    resolve_vision_model,
    select_vision_model,
)
from shorts_generator.pipeline import _canonical_research_signature, _research_cache_signature


TRANSCRIPT = {"duration": 100.0, "segments": [{"start": 0, "end": 100, "text": "sample"}]}
ANALYSIS = {"available": True, "scene_count": 1}


def _response(payload):
    response = Mock()
    response.json.return_value = payload
    response.raise_for_status.return_value = None
    return response


class OllamaMachineTests(unittest.TestCase):
    def setUp(self):
        self._previous_mode = os.environ.get("CLIPPER_LOCAL_STANDALONE")
        os.environ["CLIPPER_LOCAL_STANDALONE"] = "0"

    def tearDown(self):
        if self._previous_mode is None:
            os.environ.pop("CLIPPER_LOCAL_STANDALONE", None)
        else:
            os.environ["CLIPPER_LOCAL_STANDALONE"] = self._previous_mode

    def test_registry_keeps_each_machine_on_its_loopback_port(self):
        self.assertEqual(resolve_machine(None)["base_url"], llm.OLLAMA_BASE_URL)
        self.assertEqual(resolve_machine("runpod")["port"], 11435)
        self.assertEqual(resolve_machine("desktop")["base_url"], "http://127.0.0.1:11436")
        self.assertEqual(resolve_machine("laptop")["base_url"], "http://127.0.0.1:11437")
        self.assertEqual(resolve_machine("desktop")["endpoint"], "desktop-ollama")
        self.assertEqual(resolve_machine("laptop")["endpoint"], "laptop-ollama")
        self.assertEqual(cloud_fallback_machine()["id"], "runpod")
        self.assertEqual(cloud_fallback_machine()["base_url"], llm.OLLAMA_BASE_URL)

    def test_windows_standalone_uses_local_ollama_and_leaves_remote_machines_unused(self):
        with patch.dict(os.environ, {"CLIPPER_LOCAL_STANDALONE": "1"}):
            self.assertTrue(local_standalone_mode())
            desktop = resolve_machine("desktop")
            runpod = resolve_machine("runpod")
            laptop = resolve_machine("laptop")
            fallback = cloud_fallback_machine()
            self.assertEqual(desktop["base_url"], LOCAL_OLLAMA_URL)
            self.assertEqual(desktop["base_url"], "http://127.0.0.1:11434")
            self.assertNotIn("11436", desktop["base_url"])
            self.assertTrue(desktop["available"])
            self.assertFalse(runpod["available"])
            self.assertFalse(laptop["available"])
            self.assertEqual(runpod["base_url"], "")
            self.assertEqual(laptop["base_url"], "")
            self.assertEqual(fallback["id"], "runpod")
            self.assertFalse(fallback["available"])
            self.assertNotEqual(fallback["base_url"], desktop["base_url"])
            self.assertIn("stopped", runpod["unavailable_reason"].lower())
            self.assertIn("laptop", laptop["unavailable_reason"].lower())

    @patch("shorts_generator.dashboard.save_model_inventory")
    @patch("shorts_generator.local.llm.probe_ollama")
    def test_standalone_status_does_not_contact_runpod_or_the_tunnel(self, probe, _saved):
        with patch.dict(os.environ, {"CLIPPER_LOCAL_STANDALONE": "1"}):
            from shorts_generator.dashboard import _ollama_status, _provider_status
            runpod = _ollama_status("runpod")
            laptop = _ollama_status("laptop")
            self.assertFalse(runpod["reachable"])
            self.assertFalse(laptop["reachable"])
            self.assertEqual(runpod["models"], [])
            self.assertEqual(runpod["server_url"], "")
            self.assertIn("RunPod is stopped", runpod["message"])
            probe.assert_not_called()
            probe.return_value = {
                "reachable": True,
                "models": ["qwen3-vl:8b", "qwen2.5:7b", "qwen2.5:3b"],
                "model_inventory": [
                    {"name": "qwen3-vl:8b", "vision": True, "capabilities": ["completion", "vision", "tools", "thinking"], "size": 1},
                    {"name": "qwen2.5:7b", "vision": False, "capabilities": ["completion", "tools"], "size": 1},
                    {"name": "qwen2.5:3b", "vision": False, "capabilities": ["completion", "tools"], "size": 1},
                ],
                "loaded_models": [],
                "version": "0.40.18",
                "message": "Ollama is ready.",
            }
            desktop = _ollama_status("desktop")
            self.assertEqual(probe.call_args.args[0], "http://127.0.0.1:11434")
            self.assertTrue(desktop["reachable"])
            self.assertEqual(desktop["models"], ["qwen3-vl:8b", "qwen2.5:7b", "qwen2.5:3b"])
            self.assertTrue(desktop["model_inventory"][0]["vision"])
            self.assertFalse(desktop["model_inventory"][1]["vision"])
            with patch("shorts_generator.dashboard.LLM_PROVIDER", "ollama"):
                providers = _provider_status()
            self.assertEqual(providers["default"], "ollama:desktop")
            self.assertEqual(providers["ollama"]["machine"], "desktop")
            self.assertFalse(providers["ollama:runpod"]["reachable"])
            self.assertIn("gemini", providers)
            self.assertIn("openai", providers)

    def test_old_provider_value_without_a_machine_stays_on_runpod(self):
        self.assertEqual(parse_provider_choice("ollama"), ("ollama", "runpod"))
        self.assertEqual(parse_provider_choice("ollama:desktop"), ("ollama", "desktop"))
        self.assertEqual(parse_provider_choice("gemini"), ("gemini", None))
        self.assertEqual(parse_provider_choice("xai"), ("xai", None))

    def test_same_model_name_on_different_machines_has_a_different_research_signature(self):
        desktop = _research_cache_signature(
            TRANSCRIPT, ANALYSIS, "ollama", "qwen3:32b-q8_0", "deep", machine="desktop",
        )
        laptop = _research_cache_signature(
            TRANSCRIPT, ANALYSIS, "ollama", "qwen3:32b-q8_0", "deep", machine="laptop",
        )
        runpod = _research_cache_signature(
            TRANSCRIPT, ANALYSIS, "ollama", "qwen3:32b-q8_0", "deep",
        )
        self.assertNotEqual(desktop["machine"], laptop["machine"])
        self.assertNotEqual(desktop, laptop)
        self.assertEqual(runpod["machine"], "runpod")
        self.assertEqual(runpod["endpoint"], "runpod-ollama")
        old_runpod = {key: value for key, value in runpod.items() if key not in {"machine", "endpoint"}}
        self.assertEqual(_canonical_research_signature(old_runpod), _canonical_research_signature(runpod))
        self.assertNotEqual(_canonical_research_signature(old_runpod), _canonical_research_signature(desktop))

    def test_gemini_signature_does_not_gain_an_ollama_machine(self):
        signature = _research_cache_signature(
            TRANSCRIPT, ANALYSIS, "gemini", "gemini-3.5-flash-lite", "deep",
        )
        self.assertNotIn("machine", signature)
        self.assertNotIn("endpoint", signature)

    @patch("shorts_generator.local.llm.requests.get")
    def test_preflight_uses_the_selected_machine_port(self, get):
        get.return_value = _response({"models": [{"name": "qwen2.5:7b"}]})
        llm.check_ollama(model="qwen2.5:7b", base_url="http://127.0.0.1:11435")
        llm.check_ollama(model="qwen2.5:7b", base_url="http://127.0.0.1:11437")
        self.assertEqual(get.call_args_list[0].args[0], "http://127.0.0.1:11435/api/tags")
        self.assertEqual(get.call_args_list[1].args[0], "http://127.0.0.1:11437/api/tags")

    @patch("shorts_generator.local.llm.requests.post")
    def test_chat_and_vision_use_the_selected_machine_port(self, post):
        chat = Mock()
        chat.iter_lines.return_value = [json.dumps({"message": {"content": "{\"ok\":true}"}, "done": True})]
        chat.raise_for_status.return_value = None
        vision = _response({"message": {"content": "{\"observations\":[]}"}})
        post.side_effect = [chat, vision]
        self.assertEqual(
            llm.call_ollama_llm("return json", model="qwen2.5:7b", base_url="http://127.0.0.1:11436"),
            "{\"ok\":true}",
        )
        self.assertEqual(
            llm.call_ollama_vision("look", [b"frame"], model="qwen3-vl:8b", base_url="http://127.0.0.1:11437"),
            "{\"observations\":[]}",
        )
        self.assertEqual(post.call_args_list[0].args[0], "http://127.0.0.1:11436/api/chat")
        self.assertEqual(post.call_args_list[1].args[0], "http://127.0.0.1:11437/api/chat")

    @patch("shorts_generator.local.llm.requests.get")
    def test_offline_machine_does_not_report_another_machines_models(self, get):
        def fake_get(url, timeout=None, **kwargs):
            if "11437" in url:
                raise requests.ConnectionError("laptop offline")
            if url.endswith("/api/tags") and "11435" in url:
                return _response({"models": [{
                    "name": "qwen3:32b-q8_0", "size": 35,
                    "details": {"family": "qwen3", "parameter_size": "32.8B", "quantization_level": "Q8_0"},
                    "capabilities": ["completion", "tools"],
                }]})
            if url.endswith("/api/tags") and "11436" in url:
                return _response({"models": [{
                    "name": "qwen3:32b-q8_0", "size": 20,
                    "details": {"family": "qwen3", "parameter_size": "32.8B", "quantization_level": "Q4_K_M"},
                    "capabilities": ["completion"],
                }]})
            if url.endswith("/api/version"):
                return _response({"version": "0.0.test"})
            if url.endswith("/api/ps"):
                return _response({"models": []})
            raise AssertionError(url)

        get.side_effect = fake_get
        runpod = llm.probe_ollama("http://127.0.0.1:11435")
        desktop = llm.probe_ollama("http://127.0.0.1:11436")
        laptop = llm.probe_ollama("http://127.0.0.1:11437")
        self.assertEqual(runpod["models"], ["qwen3:32b-q8_0"])
        self.assertEqual(desktop["model_inventory"][0]["quantization"], "Q4_K_M")
        self.assertNotEqual(runpod["model_inventory"][0]["quantization"], desktop["model_inventory"][0]["quantization"])
        self.assertFalse(laptop["reachable"])
        self.assertEqual(laptop["models"], [])
        self.assertIn("11437", laptop["message"])
        self.assertNotIn("qwen3:32b-q8_0", laptop["message"])

    def test_vision_stays_on_the_selected_machine(self):
        desktop_models = [{"name": "llama3:8b", "vision": False}]
        model, message = select_vision_model("desktop", "qwen3-vl:8b", desktop_models)
        self.assertEqual(model, "")
        self.assertIn("not installed on", message)
        self.assertIn("another machine", message)
        text_only = [{"name": "qwen3:32b-q8_0", "vision": False}]
        model, message = select_vision_model("runpod", "qwen3:32b-q8_0", text_only)
        self.assertEqual(model, "")
        self.assertIn("does not support vision", message)
        ready, message = select_vision_model("laptop", "llava:7b", [{"name": "llava:7b", "vision": True}])
        self.assertEqual(ready, "llava:7b")
        self.assertIn("Laptop", message)

    def test_text_capabilities_do_not_mark_a_model_as_vision(self):
        record = llm._model_record({
            "name": "qwen3:32b-q8_0",
            "details": {"family": "qwen3"},
            "capabilities": ["completion", "tools", "thinking"],
        })
        self.assertFalse(record["vision"])

    @patch("shorts_generator.local.llm.requests.get")
    def test_desktop_tags_keep_vision_and_text_models_selectable(self, get):
        def fake_get(url, timeout=None, **kwargs):
            if url.endswith("/api/tags"):
                return _response({"models": [
                    {"name": "qwen3-vl:8b", "size": 30, "details": {"family": "qwen3vl", "parameter_size": "8.8B"}, "capabilities": ["completion", "vision", "tools", "thinking"]},
                    {"name": "qwen2.5:7b", "size": 20, "details": {"family": "qwen2", "parameter_size": "7.6B"}, "capabilities": ["completion", "tools"]},
                    {"name": "qwen2.5:3b", "size": 10, "details": {"family": "qwen2", "parameter_size": "3.1B"}, "capabilities": ["completion", "tools"]},
                ]})
            if url.endswith("/api/version"):
                return _response({"version": "0.40.18"})
            if url.endswith("/api/ps"):
                return _response({"models": []})
            raise AssertionError(url)

        get.side_effect = fake_get
        desktop = llm.probe_ollama("http://127.0.0.1:11436")
        self.assertTrue(desktop["reachable"])
        self.assertEqual(desktop["models"], ["qwen3-vl:8b", "qwen2.5:7b", "qwen2.5:3b"])
        by_name = {item["name"]: item for item in desktop["model_inventory"]}
        self.assertTrue(by_name["qwen3-vl:8b"]["vision"])
        self.assertEqual(by_name["qwen3-vl:8b"]["capability_label"], "Vision + Text")
        self.assertFalse(by_name["qwen2.5:7b"]["vision"])
        self.assertFalse(by_name["qwen2.5:3b"]["vision"])
        self.assertEqual(by_name["qwen2.5:7b"]["capability_label"], "Text")

    def test_choice_state_shows_online_models_and_does_not_mix_machines(self):
        desktop_info = {
            "checked": True, "reachable": True, "short_label": "Windows PC",
            "model_inventory": [
                {"name": "qwen3-vl:8b", "vision": True, "capabilities": ["completion", "vision", "tools", "thinking"]},
                {"name": "qwen2.5:7b", "vision": False, "capabilities": ["completion", "tools"]},
                {"name": "qwen2.5:3b", "vision": False, "capabilities": ["completion", "tools"]},
            ],
        }
        laptop_info = {
            "checked": True, "reachable": True,
            "model_inventory": [{"name": "llama3:8b", "vision": False, "capabilities": ["completion"]}],
        }
        desktop = provider_choice_state(desktop_info)
        laptop = provider_choice_state(laptop_info)
        self.assertEqual(desktop["state"], "online")
        self.assertEqual([item["name"] for item in desktop["models"]], ["qwen3-vl:8b", "qwen2.5:7b", "qwen2.5:3b"])
        self.assertEqual(desktop["models"][0]["label"], "qwen3-vl:8b — Vision + Text")
        self.assertEqual(desktop["models"][1]["label"], "qwen2.5:7b — Text")
        self.assertEqual([item["name"] for item in laptop["models"]], ["llama3:8b"])
        self.assertNotEqual(desktop["models"], laptop["models"])
        self.assertEqual(provider_choice_state(None)["state"], "checking")
        offline = provider_choice_state({"checked": True, "reachable": False, "message": "Offline. The SSH tunnel is not available."})
        self.assertEqual(offline["state"], "offline")
        self.assertEqual(offline["models"], [])
        self.assertIn("tunnel", offline["status_text"])
        refreshed = provider_choice_state(desktop_info)
        self.assertEqual(refreshed["state"], "online")

    def test_selected_vision_model_stays_on_that_machine(self):
        desktop = [
            {"name": "qwen3-vl:8b", "vision": True},
            {"name": "qwen2.5:7b", "vision": False},
            {"name": "qwen2.5:3b", "vision": False},
        ]
        chosen, _message = resolve_vision_model("desktop", "qwen3-vl:8b", "", desktop)
        self.assertEqual(chosen, "qwen3-vl:8b")
        text_only, message = resolve_vision_model("desktop", "qwen2.5:7b", "", desktop)
        self.assertEqual(text_only, "")
        self.assertNotIn("qwen3-vl:8b", message)
        saved, _message = resolve_vision_model("desktop", "qwen2.5:3b", "qwen3-vl:8b", desktop)
        self.assertEqual(saved, "qwen3-vl:8b")
        missing, message = resolve_vision_model("desktop", "qwen2.5:7b", "runpod-only-vl", desktop)
        self.assertEqual(missing, "")
        self.assertIn("not installed", message)

    def test_frontend_choice_function_uses_the_same_online_and_offline_rules(self):
        import subprocess
        from pathlib import Path
        html = Path("shorts_generator/web/dashboard.html").read_text(encoding="utf-8")
        start = html.index("function providerChoiceState")
        end = html.index("function updateAiChoice")
        script = html[start:end] + """
const desktop = providerChoiceState({checked:true, reachable:true, model_inventory:[
  {name:'qwen3-vl:8b', vision:true, capabilities:['completion','vision','tools','thinking']},
  {name:'qwen2.5:7b', vision:false, capabilities:['completion','tools']},
  {name:'qwen2.5:3b', vision:false, capabilities:['completion','tools']}
]});
if(desktop.state!=='online') throw new Error('desktop should be online');
if(desktop.models.map(item=>item.name).join()!=='qwen3-vl:8b,qwen2.5:7b,qwen2.5:3b') throw new Error(desktop.models.map(item=>item.label).join('|'));
if(desktop.models[0].label!=='qwen3-vl:8b — Vision + Text') throw new Error(desktop.models[0].label);
if(desktop.models[1].label!=='qwen2.5:7b — Text') throw new Error(desktop.models[1].label);
const laptop = providerChoiceState({checked:true, reachable:true, model_inventory:[{name:'llama3:8b', vision:false, capabilities:['completion']}]});
if(laptop.models.map(item=>item.name).join()==='qwen3-vl:8b,qwen2.5:7b,qwen2.5:3b') throw new Error('laptop reused desktop models');
if(providerChoiceState(null).state!=='checking') throw new Error('missing status was treated as offline');
const stale = providerChoiceState({checked:true, reachable:false, message:'offline-before-refresh'});
if(stale.state!=='offline') throw new Error('stale offline missing');
const fresh = providerChoiceState({checked:true, reachable:true, model_inventory:[{name:'qwen2.5:7b', vision:false, capabilities:['completion']}]});
if(fresh.state!=='online'||fresh.models[0].name!=='qwen2.5:7b') throw new Error('refresh did not clear offline');
const runpod = providerChoiceState({checked:true, reachable:true, model_inventory:[{name:'qwen3:32b-q8_0', vision:false, capabilities:['completion','tools','thinking']}]});
if(runpod.models[0].name!=='qwen3:32b-q8_0'||runpod.models[0].vision) throw new Error('runpod model changed');
"""
        result = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_branding_metadata_fields_stay_unchanged(self):
        meta = public_branding_meta({
            "top_logo": "risoca-top-logo-v1.png",
            "bottom_follow": "risoca-bottom-follow-for-more-v2.png",
            "randomized": True,
            "top_logo_enabled": True,
            "bottom_follow_enabled": True,
            "top_logo_width": 46,
            "top_logo_opacity": 79,
            "top_logo_margin": 4,
            "bottom_follow_width": 67,
            "bottom_follow_margin": 8,
            "bottom_follow_duration": 0,
        })
        self.assertEqual(set(meta), {
            "top_logo", "bottom_follow", "randomized", "top_logo_enabled", "bottom_follow_enabled",
            "top_logo_width", "top_logo_opacity", "top_logo_margin", "title_margin",
            "title_font_size", "title_font_family", "title_font_style",
            "second_logo", "second_logo_enabled", "second_logo_width", "second_logo_opacity", "second_logo_margin",
            "bottom_follow_width", "bottom_follow_margin", "bottom_follow_duration",
        })
        self.assertNotIn("machine", meta)
        self.assertNotIn("endpoint", meta)


if __name__ == "__main__":
    unittest.main()
