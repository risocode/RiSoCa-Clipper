"""One-button machine setup for RiSoCa Clipper.

This file uses only the Python standard library, so a start button can run it
before any package is installed. Run it as a script, not with ``-m``, because
importing the ``shorts_generator`` package would load the whole pipeline:

    python shorts_generator/machine_setup.py prepare   # checks, folders, .env
    python shorts_generator/machine_setup.py model     # download the chosen model
    python shorts_generator/machine_setup.py status    # read-only report

It never overwrites an existing ``.env``, never deletes anything, and only
downloads a model that is not already installed.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CLIP_FOLDER_NAME = "Youtube-Clip"
# The RunPod server keeps its clips on the persistent volume.
PERSISTENT_ROOT = Path("/workspace/risoca-ai")
LOCAL_OLLAMA_URL = "http://127.0.0.1:11434"
MIN_PYTHON = (3, 10)
DISK_HEADROOM_GB = 2.0

# (ollama tag, download size in GB, minimum GPU memory in GB)
GPU_MODELS: Tuple[Tuple[str, float, float], ...] = (
    ("qwen3:32b-q8_0", 35.1, 42.0),
    ("qwen3:32b", 20.2, 23.0),
    ("qwen3:14b", 9.3, 12.0),
    ("qwen3:8b", 5.2, 7.5),
)
# (ollama tag, download size in GB, minimum system RAM in GB)
CPU_MODELS: Tuple[Tuple[str, float, float], ...] = (
    ("qwen2.5:7b", 4.7, 15.0),
    ("qwen2.5:3b", 1.9, 6.0),
    ("qwen2.5:1.5b", 1.0, 0.0),
)


# ---------------------------------------------------------------------------
# Hardware
# ---------------------------------------------------------------------------

def _ram_gb(system: str) -> float:
    try:
        if system == "Windows":
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MemoryStatus()
            status.dwLength = ctypes.sizeof(MemoryStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return round(status.ullTotalPhys / 1024 ** 3, 1)
        elif system == "Darwin":
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=10)
            return round(int(out.stdout.strip()) / 1024 ** 3, 1)
        else:
            with open("/proc/meminfo", encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("MemTotal:"):
                        return round(int(line.split()[1]) / 1024 ** 2, 1)
    except (OSError, ValueError, subprocess.SubprocessError, AttributeError, IndexError):
        pass
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3, 1)
    except (ValueError, OSError, AttributeError):
        return 0.0


def _nvidia_gpu() -> Tuple[str, float]:
    """Largest NVIDIA GPU as (name, memory in GB), or ("", 0.0) when there is none."""
    exe = shutil.which("nvidia-smi")
    if not exe and os.name == "nt":
        candidate = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe"
        exe = str(candidate) if candidate.is_file() else None
    if not exe:
        return "", 0.0
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return "", 0.0
    best_name, best_gb = "", 0.0
    for line in out.stdout.splitlines():
        name, _, memory = line.rpartition(",")
        try:
            gigabytes = float(memory.strip()) / 1024
        except ValueError:
            continue
        if gigabytes > best_gb:
            best_name, best_gb = name.strip(), gigabytes
    return best_name, round(best_gb, 1)


def detect_hardware() -> Dict:
    system = platform.system()
    ram = _ram_gb(system)
    name, gpu_gb = _nvidia_gpu()
    accelerator = "nvidia" if gpu_gb > 0 else "cpu"
    if system == "Darwin" and platform.machine().lower() in {"arm64", "aarch64"}:
        # Apple Silicon shares memory between the CPU and GPU.
        accelerator, name, gpu_gb = "apple", "Apple Silicon", round(ram * 0.65, 1)
    return {
        "system": system, "ram_gb": ram, "gpu_name": name, "gpu_gb": gpu_gb,
        "accelerator": accelerator,
    }


# ---------------------------------------------------------------------------
# Model choice
# ---------------------------------------------------------------------------

def model_size_gb(name: str) -> Optional[float]:
    for tag, size, _ in GPU_MODELS + CPU_MODELS:
        if tag == name:
            return size
    return None


def fitting_models(hardware: Dict) -> List[Tuple[str, float]]:
    """Every ladder model this computer can run, largest first."""
    found: List[Tuple[str, float]] = []
    if hardware.get("accelerator") in {"nvidia", "apple"}:
        found += [(tag, size) for tag, size, need in GPU_MODELS if hardware["gpu_gb"] >= need]
    found += [(tag, size) for tag, size, need in CPU_MODELS if hardware["ram_gb"] >= need]
    return found


def choose_text_model(
    hardware: Dict,
    installed: Iterable[str] = (),
    disk_free_gb: Optional[float] = None,
) -> Dict:
    """Largest model that fits the memory and, if it must be downloaded, the free disk."""
    installed_set = set(installed)
    for tag, size in fitting_models(hardware):
        if tag in installed_set:
            return {"model": tag, "size_gb": size, "installed": True, "reason": "already installed"}
        if disk_free_gb is None or disk_free_gb >= size + DISK_HEADROOM_GB:
            return {"model": tag, "size_gb": size, "installed": False, "reason": "largest that fits"}
    raise RuntimeError(
        "There is not enough free disk space for even the smallest model. "
        f"Free about {CPU_MODELS[-1][1] + DISK_HEADROOM_GB:.0f} GB and start again."
    )


def choose_whisper(hardware: Dict) -> str:
    if hardware.get("accelerator") == "nvidia":
        if hardware["gpu_gb"] >= 40:
            return "large-v3"
        if hardware["gpu_gb"] >= 12:
            return "medium"
        if hardware["gpu_gb"] >= 8:
            return "small"
    return "base" if hardware.get("ram_gb", 0) >= 8 else "tiny"


# ---------------------------------------------------------------------------
# Folders and .env
# ---------------------------------------------------------------------------

def default_clip_dir(project_root: Optional[Path] = None) -> Path:
    """Finished clips live outside the project, on the project's own drive."""
    root = Path(project_root or PROJECT_ROOT)
    if os.name == "nt":
        anchor = root.anchor
        return Path(anchor) / CLIP_FOLDER_NAME if anchor else root.parent / CLIP_FOLDER_NAME
    if PERSISTENT_ROOT.is_dir():
        return PERSISTENT_ROOT / "output"
    return root.parent / CLIP_FOLDER_NAME


def ensure_clip_dir(project_root: Optional[Path] = None) -> Path:
    """Create the clip folder. Fall back to nearby folders when the drive root is not writable."""
    root = Path(project_root or PROJECT_ROOT)
    choices = [default_clip_dir(root), root.parent / CLIP_FOLDER_NAME, Path.home() / CLIP_FOLDER_NAME]
    seen = set()
    last_error: Optional[OSError] = None
    for path in choices:
        if str(path) in seen:
            continue
        seen.add(str(path))
        try:
            path.mkdir(parents=True, exist_ok=True)
            return path
        except OSError as exc:
            last_error = exc
    raise RuntimeError(f"Could not create a folder for finished clips: {last_error}")


def ai_root(env: Optional[Dict[str, str]] = None) -> Path:
    value = (env or {}).get("CLIPPER_AI_ROOT") or os.environ.get("CLIPPER_AI_ROOT", "")
    path = Path(value).expanduser() if value.strip() else PROJECT_ROOT / "AI"
    return (path if path.is_absolute() else PROJECT_ROOT / path).resolve()


def ensure_ai_folders(env: Optional[Dict[str, str]] = None) -> List[Path]:
    root = ai_root(env)
    folders = [
        root / "Models" / "Ollama", root / "Cache" / "Whisper", root / "Cache" / "Vision",
        root / "Cache" / "Transcription", root / "Cache" / "Processing",
        root / "Config", root / "Logs", root / "Temp",
    ]
    created = []
    for folder in folders:
        if not folder.is_dir():
            folder.mkdir(parents=True, exist_ok=True)
            created.append(folder)
    return created


def read_env(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def render_env(model: str, whisper: str, clip_dir: Path) -> str:
    clip = clip_dir.as_posix()
    return f"""# RiSoCa Clipper settings for this computer.
# The start button created this file because it was missing. It never overwrites it,
# so your keys stay. Edit any value. Delete the file to have it rebuilt for this computer.

# Local AI (Ollama). The model was chosen for this computer's memory.
LLM_PROVIDER=ollama
OLLAMA_BASE_URL={LOCAL_OLLAMA_URL}
OLLAMA_MODEL={model}
OLLAMA_VISION_MODEL=
OLLAMA_TIMEOUT_SECONDS=900
OLLAMA_NUM_CTX=8192
CLIPPER_LOCAL_STANDALONE=1

# Dashboard and clips. Finished clips are saved outside the project folder.
CLIPPER_DASHBOARD_PORT=8765
CLIP_OUTPUT_DIR={clip}
MIN_CLIP_DURATION=60
LOCAL_CACHE_RETENTION_DAYS=0

# Transcription
LOCAL_WHISPER_MODEL={whisper}
LOCAL_WHISPER_DEVICE=auto
LOCAL_WHISPER_VAD_FILTER=false

# Optional cloud AI. Paste a key to turn a provider on. Ollama stays the default.
GEMINI_API_KEY=
GEMINI_MODEL=gemini-3.5-flash-lite
OPENAI_API_KEY=
OPENAI_MODEL=gpt-4o-mini
XAI_API_KEY=
XAI_MODEL=grok-4.7
MUAPI_API_KEY=

# Optional YouTube scheduling (see docs/YOUTUBE.md).
YOUTUBE_CLIENT_ID=
YOUTUBE_CLIENT_SECRET=

# Optional Cloudflare R2 copies. Off unless you fill these in.
R2_AUTO_UPLOAD=false
"""


def ensure_env(model: str, whisper: str, clip_dir: Path, path: Optional[Path] = None) -> bool:
    """Write .env only when it is missing. Returns True when it was created."""
    target = Path(path or PROJECT_ROOT / ".env")
    if target.exists():
        return False
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(render_env(model, whisper, clip_dir), encoding="utf-8", newline="\n")
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    temporary.replace(target)
    return True


# ---------------------------------------------------------------------------
# Tool checks
# ---------------------------------------------------------------------------

def find_ollama() -> Optional[str]:
    configured = os.environ.get("OLLAMA_EXE", "").strip()
    if configured and Path(configured).is_file():
        return configured
    found = shutil.which("ollama")
    if found:
        return found
    for base in (os.environ.get("LOCALAPPDATA"), os.environ.get("ProgramFiles")):
        if not base:
            continue
        for relative in (("Programs", "Ollama", "ollama.exe"), ("Ollama", "ollama.exe")):
            candidate = Path(base).joinpath(*relative)
            if candidate.is_file():
                return str(candidate)
    return None


def check_tools() -> List[Tuple[str, bool, str]]:
    python_ok = sys.version_info >= MIN_PYTHON
    ollama = find_ollama()
    return [
        ("Python 3.10 or newer", python_ok, platform.python_version()),
        ("FFmpeg", bool(shutil.which("ffmpeg")), shutil.which("ffmpeg") or "not found"),
        ("FFprobe", bool(shutil.which("ffprobe")), shutil.which("ffprobe") or "not found"),
        ("Ollama", bool(ollama), ollama or "not found"),
    ]


def free_disk_gb(path: Path) -> float:
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return round(shutil.disk_usage(probe).free / 1024 ** 3, 1)
    except OSError:
        return 0.0


# ---------------------------------------------------------------------------
# Ollama model download
# ---------------------------------------------------------------------------

def installed_models(base_url: str) -> Optional[List[str]]:
    """Model names the server has, or None when the server does not answer."""
    try:
        with urllib.request.urlopen(base_url.rstrip("/") + "/api/tags", timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    names = []
    for item in payload.get("models") or []:
        name = item.get("name") or item.get("model")
        if name:
            names.append(str(name))
    return names


def pull_model(base_url: str, model: str, say: Callable[[str], None] = print) -> None:
    """Download one model through the running Ollama server, with progress."""
    request = urllib.request.Request(
        base_url.rstrip("/") + "/api/pull",
        data=json.dumps({"model": model, "stream": True}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    last_report = 0.0
    last_status = ""
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            for raw in response:
                if not raw.strip():
                    continue
                event = json.loads(raw.decode("utf-8"))
                if event.get("error"):
                    raise RuntimeError(f"Ollama could not download {model}: {event['error']}")
                status = str(event.get("status") or "")
                total, done = event.get("total"), event.get("completed")
                now = time.monotonic()
                if total and done is not None:
                    if now - last_report >= 3:
                        say(f"  {status}: {done / 1024 ** 3:.1f} of {total / 1024 ** 3:.1f} GB ({done * 100 // total}%)")
                        last_report = now
                elif status and status != last_status:
                    say(f"  {status}")
                last_status = status
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach Ollama while downloading {model}: {exc}") from exc
    if model not in (installed_models(base_url) or []):
        raise RuntimeError(f"{model} did not finish downloading. Check the internet connection and start again.")


def config_dir(env: Optional[Dict[str, str]] = None) -> Path:
    override = (env or {}).get("CLIPPER_CONFIG_DIR") or os.environ.get("CLIPPER_CONFIG_DIR", "")
    if override.strip():
        path = Path(override).expanduser()
        return (path if path.is_absolute() else PROJECT_ROOT / path).resolve()
    return ai_root(env) / "Config"


def sync_ai_settings(model: str, installed: Iterable[str], env: Optional[Dict[str, str]] = None) -> bool:
    """Make the dashboard use this computer's model when its saved choice is not installed here."""
    path = config_dir(env) / "ai-settings.json"
    installed_set = set(installed)
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(current, dict):
            current = {}
    except (OSError, ValueError):
        current = {}
    saved = str(current.get("selected_text_model") or "")
    if saved and saved in installed_set:
        return False
    root = ai_root(env)
    current.setdefault("default_provider", "ollama")
    current.setdefault("selected_vision_model", "")
    current.setdefault("analysis_cache_directory", str(root / "Cache" / "Processing").replace("\\", "/"))
    current.setdefault("vision_cache_directory", str(root / "Cache" / "Vision").replace("\\", "/"))
    current["selected_text_model"] = model
    current["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    return True


def target_model(hardware: Dict, configured: str, installed: Iterable[str], disk_free_gb: Optional[float]) -> Dict:
    """Use the .env model when this computer can run it, otherwise the best fit."""
    installed_list = list(installed)
    configured = (configured or "").strip()
    if configured:
        fits = {tag for tag, _ in fitting_models(hardware)}
        known = model_size_gb(configured)
        if known is None or configured in fits or configured in installed_list:
            size = known or 0.0
            if configured in installed_list or disk_free_gb is None or disk_free_gb >= size + DISK_HEADROOM_GB:
                return {"model": configured, "size_gb": known, "installed": configured in installed_list,
                        "reason": "set in .env"}
    choice = choose_text_model(hardware, installed_list, disk_free_gb)
    if configured:
        choice["reason"] = f"{configured} does not fit this computer, so the best fit was chosen"
    return choice


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def _say(message: str = "") -> None:
    print(message, flush=True)


def manual_steps(title: str, steps: List[str]) -> int:
    """Print a numbered list of what to do by hand, then signal failure."""
    _say("")
    _say(f"FAILED: {title}")
    _say("Do these steps by hand, then run SETUP-RISOCA-CLIPPER.bat again:")
    for number, step in enumerate(steps, start=1):
        _say(f"  {number}. {step}")
    return 1


def command_prepare() -> int:
    hardware = detect_hardware()
    _say("This computer")
    gpu = f"{hardware['gpu_name']} ({hardware['gpu_gb']} GB)" if hardware["gpu_gb"] else "no NVIDIA or Apple GPU"
    _say(f"  {hardware['system']}, {hardware['ram_gb']} GB RAM, {gpu}")
    _say("Checks")
    problems = []
    for label, ok, detail in check_tools():
        _say(f"  [{'ok' if ok else 'MISSING'}] {label}: {detail}")
        if not ok:
            problems.append((label, detail))
    if problems:
        steps = []
        for label, detail in problems:
            steps.append(f"{label} is missing ({detail}).")
        steps.extend([
            "Close this window.",
            "Right-click SETUP-RISOCA-CLIPPER.bat and choose Run as administrator.",
            "If that still fails, install the missing program from its website and open a new window.",
            "Python: https://www.python.org/downloads/  (tick Add python.exe to PATH)",
            "FFmpeg: winget install --id Gyan.FFmpeg -e",
            "Ollama: https://ollama.com/download",
        ])
        return manual_steps("A required program is still missing.", steps)

    try:
        clip_dir = ensure_clip_dir()
    except RuntimeError as exc:
        return manual_steps(str(exc), [
            "Create a folder named Youtube-Clip on the same drive as this project.",
            r"Example: if the project is D:\RiSoCa Cliper, create D:\Youtube-Clip",
            "Confirm you can save a file in that folder, then run the setup button again.",
        ])
    created_ai = ensure_ai_folders(read_env(PROJECT_ROOT / ".env"))
    env_path = PROJECT_ROOT / ".env"
    existing = read_env(env_path)
    disk = free_disk_gb(ai_root(existing) / "Models")
    try:
        choice = choose_text_model(hardware, (), disk)
    except RuntimeError as exc:
        return manual_steps(str(exc), [
            "Free disk space on the drive that holds this project. The smallest model needs about 4 GB free.",
            "Empty the Recycle Bin and remove old downloads.",
            "Run SETUP-RISOCA-CLIPPER.bat again.",
        ])
    whisper = choose_whisper(hardware)
    created_env = ensure_env(choice["model"], whisper, clip_dir, env_path)

    _say("Folders")
    _say(f"  Finished clips: {clip_dir}")
    _say(f"  AI folders: {ai_root(existing)} ({'created ' + str(len(created_ai)) if created_ai else 'already there'})")
    _say(f"  .env: {'created with defaults for this computer' if created_env else 'kept as it is'}")
    _say(f"  Free disk space: {disk} GB")
    _say(f"Chosen model: {choice['model']} (about {choice['size_gb']} GB), Whisper {whisper}")
    return 0


def command_model() -> int:
    env = read_env(PROJECT_ROOT / ".env")
    base_url = env.get("OLLAMA_BASE_URL") or LOCAL_OLLAMA_URL
    installed = installed_models(base_url)
    if installed is None:
        return manual_steps(f"Ollama is not answering at {base_url}.", [
            "Open a new PowerShell window.",
            "Run: ollama serve",
            "Leave that window open.",
            "Run SETUP-RISOCA-CLIPPER.bat again.",
            "If port 11434 is already taken, close the other program in Task Manager first.",
        ])
    hardware = detect_hardware()
    disk = free_disk_gb(ai_root(env) / "Models")
    try:
        choice = target_model(hardware, env.get("OLLAMA_MODEL", ""), installed, disk)
    except RuntimeError as exc:
        return manual_steps(str(exc), [
            "Free at least 4 GB on the drive that holds this project.",
            "Run SETUP-RISOCA-CLIPPER.bat again.",
        ])
    model = choice["model"]
    if choice["installed"]:
        _say(f"Model ready: {model} ({choice['reason']}). Nothing to download.")
    else:
        size = f"about {choice['size_gb']} GB" if choice["size_gb"] else "size unknown"
        _say(f"Downloading {model} ({size}). This is only needed once and can take a while.")
        try:
            pull_model(base_url, model)
        except RuntimeError as exc:
            return manual_steps(str(exc), [
                "Check that this computer is online.",
                "Open a new PowerShell window.",
                f"Run: ollama pull {model}",
                "Wait until that command finishes. It can take a long time.",
                "Run SETUP-RISOCA-CLIPPER.bat again. It will see the model and will not download it twice.",
            ])
        installed = installed_models(base_url) or []
        _say(f"Model ready: {model}")
    if sync_ai_settings(model, installed, env):
        _say(f"Dashboard will use {model} on this computer.")
    return 0


def command_status() -> int:
    hardware = detect_hardware()
    env = read_env(PROJECT_ROOT / ".env")
    _say(json.dumps({
        "hardware": hardware,
        "tools": [{"name": n, "ok": ok, "detail": d} for n, ok, d in check_tools()],
        "env_exists": (PROJECT_ROOT / ".env").exists(),
        "clip_folder": env.get("CLIP_OUTPUT_DIR") or str(default_clip_dir()),
        "planned_model": choose_text_model(hardware, (), None)["model"],
        "whisper": choose_whisper(hardware),
    }, indent=2))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="RiSoCa Clipper one-button machine setup")
    parser.add_argument("command", choices=("prepare", "model", "status"))
    args = parser.parse_args(argv)
    return {"prepare": command_prepare, "model": command_model, "status": command_status}[args.command]()


if __name__ == "__main__":
    sys.exit(main())
