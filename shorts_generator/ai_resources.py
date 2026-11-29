"""Centralized paths and settings for project-owned AI resources."""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _configured_path(name: str, default: Path) -> Path:
    value = os.getenv(name, "").strip()
    path = Path(value).expanduser() if value else default
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


AI_ROOT = _configured_path("CLIPPER_AI_ROOT", PROJECT_ROOT / "AI")
MODELS_ROOT = AI_ROOT / "Models"
OLLAMA_MODELS_DIR = _configured_path("OLLAMA_MODELS_DIR", MODELS_ROOT / "Ollama")
PERSISTENT_CONFIG_DIR = Path("/workspace/risoca-ai/clipper-state/Config")


def resolve_ai_config_dir() -> Path:
    """Dashboard and AI settings.

    Windows keeps project AI/Config. On RunPod, settings stay under the
    persistent clipper-state Config directory instead of container-local /opt.
    """
    override = os.getenv("CLIPPER_CONFIG_DIR", "").strip()
    if override:
        path = Path(os.path.expandvars(os.path.expanduser(override)))
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path.resolve()
    if os.name != "nt":
        try:
            if PERSISTENT_CONFIG_DIR.parent.is_dir():
                PERSISTENT_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
                return PERSISTENT_CONFIG_DIR.resolve()
        except OSError:
            pass
    return (AI_ROOT / "Config").resolve()


def _find_ollama_executable() -> Path:
    configured = os.getenv("OLLAMA_EXE", "").strip()
    candidates = [Path(configured).expanduser()] if configured else []
    import shutil
    from_path = shutil.which("ollama")
    if from_path:
        candidates.append(Path(from_path))
    local_app_data = os.getenv("LOCALAPPDATA", "")
    program_files = os.getenv("ProgramFiles", r"C:\Program Files")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs" / "Ollama" / "ollama.exe")
    candidates.append(Path(program_files) / "Ollama" / "ollama.exe")
    if PROJECT_ROOT.anchor:
        candidates.append(Path(PROJECT_ROOT.anchor) / "Ollama" / "ollama.exe")
    candidates.append(PROJECT_ROOT / "Ollama" / "ollama.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return candidates[0].resolve() if candidates else Path("ollama.exe")


OLLAMA_EXECUTABLE = _find_ollama_executable()
CACHE_ROOT = AI_ROOT / "Cache"
CACHE_WHISPER = CACHE_ROOT / "Whisper"
CACHE_VISION = CACHE_ROOT / "Vision"
CACHE_TRANSCRIPTION = CACHE_ROOT / "Transcription"
CACHE_PROCESSING = CACHE_ROOT / "Processing"
AI_LOGS_DIR = AI_ROOT / "Logs"
AI_TEMP_DIR = AI_ROOT / "Temp"
AI_CONFIG_DIR = resolve_ai_config_dir()
OLLAMA_CONFIG_PATH = AI_CONFIG_DIR / "ollama.json"
MODELS_CONFIG_PATH = AI_CONFIG_DIR / "models.json"
AI_SETTINGS_PATH = AI_CONFIG_DIR / "ai-settings.json"
AI_LOG_PATH = AI_LOGS_DIR / "clipper.log"

_LOCK = threading.RLock()


def _write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def ensure_ai_layout(*, base_url: str, text_model: str, vision_model: str) -> None:
    """Create the documented AI folders and seed non-secret config files once."""
    for path in (
        OLLAMA_MODELS_DIR / "blobs",
        OLLAMA_MODELS_DIR / "manifests",
        OLLAMA_MODELS_DIR / "manifests-v2",
        OLLAMA_MODELS_DIR / "metadata",
        MODELS_ROOT / "Vision",
        MODELS_ROOT / "Embeddings",
        MODELS_ROOT / "Other",
        CACHE_WHISPER,
        CACHE_VISION,
        CACHE_TRANSCRIPTION,
        CACHE_PROCESSING,
        AI_CONFIG_DIR,
        AI_LOGS_DIR,
        AI_TEMP_DIR,
    ):
        path.mkdir(parents=True, exist_ok=True)

    with _LOCK:
        if not OLLAMA_CONFIG_PATH.exists():
            try:
                models_directory = OLLAMA_MODELS_DIR.relative_to(PROJECT_ROOT).as_posix()
            except ValueError:
                models_directory = str(OLLAMA_MODELS_DIR).replace("\\", "/")
            _write_json_atomic(OLLAMA_CONFIG_PATH, {
                "executable": "auto",
                "server_url": base_url,
                "models_directory": models_directory,
            })
        if not AI_SETTINGS_PATH.exists():
            _write_json_atomic(AI_SETTINGS_PATH, {
                "default_provider": "ollama",
                "selected_text_model": text_model,
                "selected_vision_model": vision_model,
                "analysis_cache_directory": str(CACHE_PROCESSING).replace("\\", "/"),
                "vision_cache_directory": str(CACHE_VISION).replace("\\", "/"),
            })
        if not MODELS_CONFIG_PATH.exists():
            _write_json_atomic(MODELS_CONFIG_PATH, {"installed_models": [], "loaded_models": [], "refreshed_at": None})

    # Faster-Whisper/Hugging Face uses HF_HOME for model snapshots. Keep this
    # process-local so other apps and their caches are unaffected.
    os.environ.setdefault("HF_HOME", str(CACHE_WHISPER))
    os.environ.setdefault("HUGGINGFACE_HUB_CACHE", str(CACHE_WHISPER / "hub"))
    os.environ.setdefault("TRANSFORMERS_CACHE", str(CACHE_WHISPER / "transformers"))
    os.environ.setdefault("OLLAMA_MODELS", str(OLLAMA_MODELS_DIR))


def read_ai_settings() -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "default_provider": "ollama",
        "selected_text_model": os.getenv("OLLAMA_MODEL", "qwen3:32b-q8_0"),
        "selected_vision_model": os.getenv("OLLAMA_VISION_MODEL", ""),
    }
    try:
        stored = json.loads(AI_SETTINGS_PATH.read_text(encoding="utf-8"))
        if isinstance(stored, dict):
            defaults.update(stored)
    except (OSError, ValueError, TypeError):
        pass
    return defaults


def selected_text_model(fallback: str = "qwen3:32b-q8_0") -> str:
    return str(read_ai_settings().get("selected_text_model") or fallback)


def selected_vision_model(fallback: str = "") -> str:
    settings = read_ai_settings()
    value = settings.get("selected_vision_model", fallback)
    return "" if value is None else str(value)


def save_selected_models(text_model: str, vision_model: str) -> dict[str, Any]:
    with _LOCK:
        value = read_ai_settings()
        value["selected_text_model"] = text_model
        value["selected_vision_model"] = vision_model
        value["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        _write_json_atomic(AI_SETTINGS_PATH, value)
        return value


def save_model_inventory(models: list[dict[str, Any]], loaded: list[dict[str, Any]], version: str | None) -> None:
    with _LOCK:
        _write_json_atomic(MODELS_CONFIG_PATH, {
            "installed_models": models,
            "loaded_models": loaded,
            "ollama_version": version,
            "refreshed_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        })


def directory_bytes(path: Path) -> int:
    total = 0
    try:
        for item in path.rglob("*"):
            if item.is_file():
                try:
                    total += item.stat().st_size
                except OSError:
                    continue
    except OSError:
        return total
    return total


def format_bytes(value: int) -> str:
    size = float(max(0, value))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} TB"


def append_ai_log(timestamp: str, stage: str, message: str) -> None:
    line = f"{timestamp} [{stage[:32]}] {message[:500]}\n"
    try:
        AI_LOGS_DIR.mkdir(parents=True, exist_ok=True)
        with _LOCK, AI_LOG_PATH.open("a", encoding="utf-8") as log:
            log.write(line)
    except OSError:
        pass


def read_ai_logs(limit: int = 200) -> list[str]:
    try:
        lines = AI_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return lines[-max(1, min(500, limit)):]
