import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from shorts_generator import machine_setup as setup


def machine(gpu_gb=0.0, ram_gb=16.0, accelerator=None):
    accelerator = accelerator or ("nvidia" if gpu_gb else "cpu")
    return {"system": "Test", "ram_gb": ram_gb, "gpu_name": "gpu" if gpu_gb else "",
            "gpu_gb": gpu_gb, "accelerator": accelerator}


class ModelChoiceTests(unittest.TestCase):
    def pick(self, hardware, installed=(), disk=500.0):
        return setup.choose_text_model(hardware, installed, disk)["model"]

    def test_model_follows_the_gpu_memory(self):
        self.assertEqual(self.pick(machine(gpu_gb=45)), "qwen3:32b-q8_0")
        self.assertEqual(self.pick(machine(gpu_gb=24)), "qwen3:32b")
        self.assertEqual(self.pick(machine(gpu_gb=16)), "qwen3:14b")
        self.assertEqual(self.pick(machine(gpu_gb=8)), "qwen3:8b")

    def test_small_or_missing_gpu_uses_system_memory(self):
        self.assertEqual(self.pick(machine(gpu_gb=3.0, ram_gb=13.9)), "qwen2.5:3b")
        self.assertEqual(self.pick(machine(ram_gb=32)), "qwen2.5:7b")
        self.assertEqual(self.pick(machine(ram_gb=8)), "qwen2.5:3b")
        self.assertEqual(self.pick(machine(ram_gb=4)), "qwen2.5:1.5b")

    def test_apple_silicon_shares_its_memory(self):
        self.assertEqual(self.pick(machine(gpu_gb=10.4, ram_gb=16, accelerator="apple")), "qwen3:8b")

    def test_small_disk_steps_down_and_installed_models_cost_nothing(self):
        big = machine(gpu_gb=45)
        self.assertEqual(self.pick(big, disk=25.0), "qwen3:32b")
        self.assertEqual(self.pick(big, disk=1.0, installed=["qwen3:32b-q8_0"]), "qwen3:32b-q8_0")
        with self.assertRaises(RuntimeError):
            self.pick(machine(ram_gb=4), disk=0.5)

    def test_whisper_size_follows_the_machine(self):
        self.assertEqual(setup.choose_whisper(machine(gpu_gb=45)), "large-v3")
        self.assertEqual(setup.choose_whisper(machine(gpu_gb=16)), "medium")
        self.assertEqual(setup.choose_whisper(machine(gpu_gb=3.0, ram_gb=14)), "base")
        self.assertEqual(setup.choose_whisper(machine(ram_gb=4)), "tiny")

    def test_env_model_is_kept_only_when_this_computer_can_run_it(self):
        small = machine(gpu_gb=3.0, ram_gb=14)
        too_big = setup.target_model(small, "qwen3:32b-q8_0", [], 500.0)
        self.assertEqual(too_big["model"], "qwen2.5:3b")
        self.assertIn("does not fit", too_big["reason"])
        self.assertEqual(setup.target_model(small, "qwen2.5:1.5b", [], 500.0)["model"], "qwen2.5:1.5b")
        self.assertEqual(setup.target_model(small, "my-custom:latest", [], 500.0)["model"], "my-custom:latest")
        self.assertEqual(setup.target_model(machine(gpu_gb=45), "", [], 500.0)["model"], "qwen3:32b-q8_0")


class ClipFolderTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "drive letters exist only on Windows")
    def test_windows_clip_folder_is_on_the_project_drive_outside_the_project(self):
        project = Path(r"D:\RiSoCa Cliper")
        folder = setup.default_clip_dir(project)
        self.assertEqual(folder.drive, "D:")
        self.assertEqual(folder.name, "Youtube-Clip")
        self.assertEqual(folder.parent, Path("D:/"))
        self.assertFalse(folder.is_relative_to(project))

    @unittest.skipIf(os.name == "nt", "PosixPath cannot be built on Windows")
    def test_linux_keeps_the_runpod_volume_and_otherwise_sits_beside_the_project(self):
        with tempfile.TemporaryDirectory() as temp:
            volume = Path(temp) / "risoca-ai"
            project = Path(temp) / "work" / "RiSoCa-Clipper"
            with patch.object(setup, "PERSISTENT_ROOT", volume):
                self.assertEqual(setup.default_clip_dir(project), project.parent / "Youtube-Clip")
                volume.mkdir()
                self.assertEqual(setup.default_clip_dir(project), volume / "output")

    def test_missing_clip_folder_is_created_and_blocked_drives_fall_back(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project = root / "project"
            project.mkdir()
            blocker = root / "not-a-folder"
            blocker.write_text("file", encoding="utf-8")
            with patch.object(setup, "default_clip_dir", return_value=blocker / "Youtube-Clip"):
                created = setup.ensure_clip_dir(project)
            self.assertEqual(created, root / "Youtube-Clip")
            self.assertTrue(created.is_dir())
            wanted = root / "made" / "Youtube-Clip"
            with patch.object(setup, "default_clip_dir", return_value=wanted):
                self.assertEqual(setup.ensure_clip_dir(project), wanted)
            self.assertTrue(wanted.is_dir())


class EnvFileTests(unittest.TestCase):
    def test_env_is_created_once_and_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ".env"
            clip = Path(temp) / "Youtube-Clip"
            self.assertTrue(setup.ensure_env("qwen2.5:3b", "base", clip, path))
            values = setup.read_env(path)
            self.assertEqual(values["LLM_PROVIDER"], "ollama")
            self.assertEqual(values["OLLAMA_MODEL"], "qwen2.5:3b")
            self.assertEqual(values["OLLAMA_BASE_URL"], "http://127.0.0.1:11434")
            self.assertEqual(values["LOCAL_WHISPER_MODEL"], "base")
            self.assertEqual(values["CLIP_OUTPUT_DIR"], clip.as_posix())
            for key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "XAI_API_KEY", "MUAPI_API_KEY"):
                self.assertEqual(values[key], "")
            path.write_text("GEMINI_API_KEY=my-real-key\n", encoding="utf-8")
            self.assertFalse(setup.ensure_env("qwen3:8b", "small", clip, path))
            self.assertEqual(path.read_text(encoding="utf-8"), "GEMINI_API_KEY=my-real-key\n")

    def test_setup_creates_the_ai_folders_it_needs(self):
        with tempfile.TemporaryDirectory() as temp:
            env = {"CLIPPER_AI_ROOT": str(Path(temp) / "AI")}
            created = setup.ensure_ai_folders(env)
            self.assertTrue(created)
            for part in ("Models/Ollama", "Cache/Whisper", "Config", "Logs", "Temp"):
                self.assertTrue((Path(temp) / "AI" / part).is_dir(), part)
            self.assertEqual(setup.ensure_ai_folders(env), [])


class SavedModelChoiceTests(unittest.TestCase):
    def settings(self, temp, saved):
        config = Path(temp) / "Config"
        config.mkdir()
        (config / "ai-settings.json").write_text(json.dumps({"selected_text_model": saved}), encoding="utf-8")
        return {"CLIPPER_CONFIG_DIR": str(config), "CLIPPER_AI_ROOT": str(Path(temp) / "AI")}, config / "ai-settings.json"

    def test_saved_model_that_is_not_installed_here_is_replaced(self):
        with tempfile.TemporaryDirectory() as temp:
            env, path = self.settings(temp, "qwen3:32b-q8_0")
            self.assertTrue(setup.sync_ai_settings("qwen2.5:3b", ["qwen2.5:3b"], env))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["selected_text_model"], "qwen2.5:3b")

    def test_saved_model_that_is_installed_is_left_alone(self):
        with tempfile.TemporaryDirectory() as temp:
            env, path = self.settings(temp, "qwen2.5:7b")
            self.assertFalse(setup.sync_ai_settings("qwen2.5:3b", ["qwen2.5:3b", "qwen2.5:7b"], env))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["selected_text_model"], "qwen2.5:7b")

    def test_missing_settings_file_is_created_with_the_chosen_model(self):
        with tempfile.TemporaryDirectory() as temp:
            env = {"CLIPPER_CONFIG_DIR": str(Path(temp) / "Config"), "CLIPPER_AI_ROOT": str(Path(temp) / "AI")}
            self.assertTrue(setup.sync_ai_settings("qwen3:8b", ["qwen3:8b"], env))
            saved = json.loads((Path(temp) / "Config" / "ai-settings.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["selected_text_model"], "qwen3:8b")
            self.assertEqual(saved["default_provider"], "ollama")


class FakeOllama(BaseHTTPRequestHandler):
    models = []

    def log_message(self, *_args):
        pass

    def do_GET(self):
        body = json.dumps({"models": [{"name": name} for name in FakeOllama.models]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        wanted = json.loads(self.rfile.read(length))["model"]
        self.send_response(200)
        self.end_headers()
        for event in ({"status": "pulling manifest"}, {"status": "downloading", "total": 100, "completed": 100},
                      {"status": "success"}):
            self.wfile.write((json.dumps(event) + "\n").encode())
        FakeOllama.models.append(wanted)


class ModelDownloadTests(unittest.TestCase):
    def test_a_missing_model_is_downloaded_and_then_listed(self):
        FakeOllama.models = []
        server = HTTPServer(("127.0.0.1", 0), FakeOllama)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            self.assertEqual(setup.installed_models(url), [])
            lines = []
            setup.pull_model(url, "qwen2.5:3b", lines.append)
            self.assertEqual(setup.installed_models(url), ["qwen2.5:3b"])
            self.assertTrue(any("pulling manifest" in line for line in lines))
        finally:
            server.shutdown()
            server.server_close()

    def test_unreachable_server_is_reported_as_none(self):
        self.assertIsNone(setup.installed_models("http://127.0.0.1:9"))


if __name__ == "__main__":
    unittest.main()
