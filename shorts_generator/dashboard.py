"""Loopback-only browser dashboard for the local clipping pipeline."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
import mimetypes
import os
import re
import shutil
import threading
import time
import uuid
import webbrowser
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from .config import (
    CLIP_OUTPUT_DIR, GEMINI_MODEL, LLM_PROVIDER, LOCAL_OUTPUT_DIR,
    OLLAMA_MODEL, OLLAMA_VISION_MODEL, OPENAI_MODEL, XAI_MODEL,
    require_gemini_key, require_openai_key, require_xai_key, resolve_clip_output_dir,
)
from .ai_resources import (
    AI_CONFIG_DIR, AI_LOGS_DIR, AI_ROOT, AI_TEMP_DIR, PROJECT_ROOT, CACHE_PROCESSING,
    CACHE_TRANSCRIPTION, CACHE_VISION, CACHE_WHISPER, OLLAMA_EXECUTABLE,
    OLLAMA_MODELS_DIR, append_ai_log, directory_bytes, format_bytes,
    read_ai_logs, read_ai_settings, save_model_inventory, save_selected_models,
    selected_text_model, selected_vision_model,
)
from .clipped_ranges import remember_clipped_ranges
from .uploaded_clips import match_upload, remember_upload, seed_uploaded_clips
from .model_router import route_grok_models, route_models
from .pipeline import _safe_folder_part, generate_shorts
from .highlights import (
    MIN_CLIP_SECONDS, _format_hook_title, ask_title_model, classify_title_highlights,
    ensure_minimum_clip_duration, join_title_highlights, normalize_min_clip_seconds, validate_clip_count,
)
from .branding import (
    DEFAULT_BRANDING_SETTINGS, branding_combinations, branding_title_fonts,
    discover_branding_assets, normalize_branding_settings, public_branding_meta,
    resolve_asset_file, resolve_branding_font, select_clip_branding,
)
from .local.clipper import (
    CAPTION_FONT_CHOICES, CAPTION_FONT_STYLES, available_caption_fonts,
    available_title_fonts, crop_clip_local, find_caption_font_file, measure_loudness, probe_video,
)
from .upload_metadata import build_upload_metadata
from .youtube_schedule import (
    align_lineup_to_now, assign_hourly_schedule, authorization_url, connection_status, consume_oauth_state, upload_lineup,
    repair_stale_publish_times,
    exchange_authorization_code, parse_youtube_copy, upload_scheduled_video, youtube_copy_prompt,
)
from .r2_storage import presigned_download_url, upload_clip, upload_enabled
from .url_validation import validate_youtube_url
from .ollama_machines import (
    local_standalone_mode, machine_catalog, parse_provider_choice, resolve_machine,
    resolve_vision_model, select_vision_model,
)


class _BestEffortTextStream:
    """Keep a failed optional console log from aborting a clip job."""

    def __init__(self, stream):
        self._stream = stream

    def write(self, value):
        try:
            return self._stream.write(value)
        except OSError:
            return len(value)

    def flush(self):
        try:
            return self._stream.flush()
        except OSError:
            return None

    def __getattr__(self, name):
        return getattr(self._stream, name)


HOST = "127.0.0.1"
PORT = int(os.getenv("CLIPPER_DASHBOARD_PORT", "8765"))
MODEL_CHOICES = ("qwen3:32b-q8_0", "qwen2.5:3b", "qwen2.5:7b")
GEMINI_MODEL_CHOICES = tuple(dict.fromkeys(("gemini-3.5-flash-lite", "gemini-3.8-flash", GEMINI_MODEL)))
OPENAI_MODEL_CHOICES = (OPENAI_MODEL,)
PROVIDER_MODEL_CHOICES = {
    "ollama": MODEL_CHOICES,
    "gemini": GEMINI_MODEL_CHOICES,
    "openai": OPENAI_MODEL_CHOICES,
}
LEGACY_OUTPUT_ROOT = (PROJECT_ROOT / "Output" / "Clips").resolve()
RENDER_SETTINGS_PATH = AI_CONFIG_DIR / "dashboard-settings.json"
CAPTION_PRESET_IDS = {"", "clean", "cinematic", "viral", "creator", "podcast", "contrast"}
DEFAULT_RENDER_SETTINGS = {
    "output_dir": str(Path(CLIP_OUTPUT_DIR).resolve()),
    "framing": "full_blur", "caption_position": "bottom", "caption_highlight_color": "yellow",
    "caption_font_size": 50, "caption_font_family": "DejaVu Sans", "caption_font_style": "bold",
    "caption_outline": 1, "caption_shadow": 2, "caption_margin": 23, "caption_preset": "",
    "captions": True,
    **DEFAULT_BRANDING_SETTINGS,
}
BRANDING_SETTING_KEYS = tuple(DEFAULT_BRANDING_SETTINGS.keys())


def _absolute_output_path(value) -> Path:
    try:
        return resolve_clip_output_dir(value)
    except (OSError, ValueError) as exc:
        raise ValueError(
            "Output folder must be an absolute path, such as D:\\Youtube Clips on Windows "
            "or /workspace/risoca-ai/output on the RunPod server."
        ) from exc


def _title_font_choices() -> list:
    urls = {item["family"]: item["url"] for item in branding_title_fonts()}
    return [{"family": family, "url": urls.get(family, "")} for family in available_title_fonts()]


def _require_title_font(branding: dict) -> None:
    family = str(branding.get("branding_title_font_family") or "")
    if family not in available_title_fonts() or not find_caption_font_file(family):
        raise ValueError(f"The title font '{family}' is not installed. Choose a font shown under On-video title.")
    if branding.get("branding_title_font_style") not in CAPTION_FONT_STYLES:
        raise ValueError("Choose Regular, Bold, Italic, or Bold Italic for the on-video title.")


def _caption_preset(value) -> str:
    preset = str(value or "").strip().lower()
    return preset if preset in CAPTION_PRESET_IDS else ""


def _fallback_title_font() -> str:
    available = available_title_fonts()
    if "Pricedown" in available:
        return "Pricedown"
    return _fallback_caption_font()


def _fallback_caption_font() -> str:
    available = available_caption_fonts()
    for family in ("DejaVu Sans", "Arial", "Roboto", "Lato", "Noto Sans", "Liberation Sans", "Ubuntu"):
        if family in available:
            return family
    return available[0] if available else "Arial"


def _load_render_settings() -> dict:
    settings = dict(DEFAULT_RENDER_SETTINGS)
    try:
        saved = json.loads(RENDER_SETTINGS_PATH.read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            settings.update({key: value for key, value in saved.items() if key in settings})
    except (OSError, ValueError, TypeError):
        pass
    try:
        settings["output_dir"] = str(_absolute_output_path(settings["output_dir"]))
    except (OSError, ValueError):
        settings["output_dir"] = DEFAULT_RENDER_SETTINGS["output_dir"]
    if settings.get("caption_position") not in {"bottom", "center"}:
        settings["caption_position"] = "bottom"
    if settings.get("framing") not in {"auto", "left", "center", "right", "full_blur"}:
        settings["framing"] = "full_blur"
    if settings.get("caption_font_style") not in CAPTION_FONT_STYLES:
        settings["caption_font_style"] = "bold"
    try:
        settings["caption_font_size"] = max(28, min(84, int(settings["caption_font_size"])))
        settings["caption_outline"] = max(1, min(8, int(settings["caption_outline"])))
        settings["caption_shadow"] = max(0, min(6, int(settings["caption_shadow"])))
        settings["caption_margin"] = max(8, min(48, int(settings.get("caption_margin", 23))))
    except (TypeError, ValueError):
        settings.update(DEFAULT_RENDER_SETTINGS)
    settings["caption_preset"] = _caption_preset(settings.get("caption_preset"))
    if settings.get("caption_font_family") not in available_caption_fonts():
        settings["caption_font_family"] = _fallback_caption_font()
    title_font = str(settings.get("branding_title_font_family") or "")
    if title_font not in available_title_fonts():
        settings["branding_title_font_family"] = _fallback_title_font()
    settings["captions"] = bool(settings.get("captions", True))
    branding = normalize_branding_settings(settings)
    settings.update(branding)
    return settings


RENDER_SETTINGS = _load_render_settings()
OUTPUT_ROOT = Path(RENDER_SETTINGS["output_dir"]).resolve()
RENDER_SETTING_KEYS = (
    "framing", "caption_position", "caption_highlight_color", "caption_font_size",
    "caption_font_family", "caption_font_style", "caption_outline", "caption_shadow", "caption_margin",
    "caption_preset", "captions",
    *BRANDING_SETTING_KEYS,
)


def _branding_settings_from(options: Optional[dict] = None) -> dict:
    source = options if isinstance(options, dict) else RENDER_SETTINGS
    return normalize_branding_settings({key: source.get(key) for key in BRANDING_SETTING_KEYS})


def _options_with_current_render_settings(job_options: dict) -> dict:
    options = dict(job_options or {})
    options.update({key: RENDER_SETTINGS[key] for key in RENDER_SETTING_KEYS})
    return options
STATE_ROOT = Path(AI_TEMP_DIR).resolve()
HISTORY_DIR = AI_ROOT / "History"
HISTORY_INDEX_PATH = HISTORY_DIR / "index.json"
ACTIVE_JOB_PATH = AI_CONFIG_DIR / "active-job.json"
JOBS: dict[str, dict] = {}
ACTIVE_JOB: str | None = None
LOCK = threading.RLock()
SERVER: ThreadingHTTPServer | None = None
PROGRESS_RANGES = {
    "queued": (0.0, 0.0),
    "downloading": (0.0, 15.0),
    "transcribing": (15.0, 35.0),
    "analyzing_video": (35.0, 55.0),
    "finding_highlights": (55.0, 80.0),
    "rendering": (80.0, 99.0),
    "uploading": (99.0, 99.8),
    "complete": (100.0, 100.0),
}


def _recovery_record(job: dict) -> dict:
    options = dict(job.get("options") or {})
    return {
        "id": str(job.get("id") or ""),
        "options": options,
        "status": job.get("status"),
        "stage": job.get("stage"),
        "progress": job.get("progress"),
        "overall_progress": job.get("overall_progress", 0),
        "message": job.get("message", ""),
        "started_at": job.get("started_at"),
        "updated_at": job.get("updated_at"),
        "finished_at": job.get("finished_at"),
        "error": job.get("error"),
        "logs": list(job.get("logs") or [])[-20:],
        "output_folder": job.get("output_folder"),
        "analysis": dict(job.get("analysis") or {}),
    }


def _write_job_recovery(job: dict, path: Path | None = None) -> None:
    """Remember an unfinished job so a restart can show that it stopped."""
    target = path or ACTIVE_JOB_PATH
    status = str(job.get("status") or "")
    try:
        if status in {"complete", "failed", "cancelled"}:
            target.unlink(missing_ok=True)
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(_recovery_record(job), ensure_ascii=False), encoding="utf-8")
        temporary.replace(target)
    except OSError:
        pass


def recover_unfinished_job(path: Path | None = None) -> dict | None:
    """Load a job that was still running when the dashboard last stopped."""
    target = path or ACTIVE_JOB_PATH
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict) or not re.fullmatch(r"[0-9a-fA-F]{32}", str(data.get("id") or "")):
        return None
    status = str(data.get("status") or "")
    if status in {"complete", "failed", "cancelled"}:
        return None
    if status != "interrupted":
        data["status"] = "interrupted"
        data["stage"] = "interrupted"
        data["error"] = "The dashboard stopped before this job finished. Source files were kept. Start the clip again."
        data["message"] = data["error"]
        _write_job_recovery(data, target)
    data["cancel_event"] = threading.Event()
    data.setdefault("logs", [])
    data.setdefault("analysis", {})
    data.setdefault("result", None)
    data.setdefault("started_at", time.time())
    JOBS[str(data["id"])] = data
    _write_job_recovery(data, target)
    return data


def prepare_resume(job: dict) -> str:
    """Queue the same job again. Cached source, transcript, and highlights are reused."""
    if str(job.get("status") or "") not in {"interrupted", "failed"}:
        raise ValueError("Resume is available after a job stops before it finishes.")
    stopped = str(job.get("stage") or "").replace("_", " ").strip()
    job["status"] = "queued"
    job["stage"] = "queued"
    job["error"] = None
    job["progress"] = None
    job["finished_at"] = None
    where = f"after {stopped}" if stopped and stopped not in {"interrupted", "failed", "queued"} else "from the last saved stage"
    job["message"] = (
        f"Resuming {where}. Saved source, transcript, and highlight research are reused, "
        "and a clip that already finished is not rendered again."
    )
    return job["message"]


def _record_ai_trace(job: dict, phase: str, text: str) -> None:
    """Keep the newest model activity for the dashboard's live window."""
    safe_phase = str(phase or "working")
    if safe_phase not in {"working", "thinking", "answer"}:
        safe_phase = "working"
    with LOCK:
        job["ai_trace"] = {
            "phase": safe_phase,
            "model": str((job.get("options") or {}).get("model") or ""),
            "text": _redact_secrets(str(text or ""))[-4000:],
            "updated_at": time.time(),
        }


def _event(job: dict, stage: str, percent, message: str, analysis: dict | None = None) -> None:
    safe_message = _redact_secrets(str(message))[:240]
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with LOCK:
        previous_stage = job.get("stage")
        previous_progress = job.get("progress")
        if percent is None:
            stage_progress = previous_progress if previous_stage == stage else None
        else:
            stage_progress = max(0, min(100, round(percent, 1)))
        if stage in PROGRESS_RANGES:
            start, end = PROGRESS_RANGES[stage]
            local_progress = 0.0 if stage_progress is None else stage_progress / 100
            reported_overall = start + (end - start) * local_progress
            job["overall_progress"] = max(float(job.get("overall_progress", 0)), reported_overall)
        job["stage"] = stage
        job["status"] = stage
        job["progress"] = stage_progress
        job["message"] = safe_message
        if analysis:
            current = job.setdefault("analysis", {})
            current.update({key: value for key, value in analysis.items() if key != "message"})
        job["updated_at"] = time.time()
        job["logs"].append({"time": time.time(), "stage": stage, "message": safe_message})
        job["logs"] = job["logs"][-60:]
    append_ai_log(timestamp, stage, safe_message)
    _write_job_recovery(job)


def _format_inventory(items: list[dict]) -> list[dict]:
    formatted = []
    for item in items:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        record = dict(item)
        record["size_display"] = format_bytes(int(item.get("size") or 0))
        formatted.append(record)
    return formatted


def _ollama_status(machine: str = "runpod") -> dict:
    """Probe one Ollama machine. An offline machine does not change the others."""
    spec = resolve_machine(machine)
    if spec.get("available") is False:
        reason = spec.get("unavailable_reason") or f"Offline · {spec['label']} is not available."
        return {
            "reachable": False,
            "provider": "ollama",
            "machine": spec["id"],
            "endpoint": spec["endpoint"],
            "label": spec["label"],
            "short_label": spec["short_label"],
            "configured_model": "",
            "models": [],
            "checked": True,
            "model_inventory": [],
            "loaded_models": [],
            "message": reason,
            "vision_model": "",
            "vision_configured": False,
            "vision_available": False,
            "vision_message": reason,
            "server_url": "",
            "version": "",
            "model_count": 0,
            "executable": "",
            "models_directory": "",
        }
    text_model = selected_text_model(OLLAMA_MODEL) if spec["id"] in {"runpod", "desktop"} else ""
    vision_model = selected_vision_model(OLLAMA_VISION_MODEL)
    from .local.llm import probe_ollama
    probed = probe_ollama(spec["base_url"])
    inventory = _format_inventory(probed.get("model_inventory") or [])
    loaded = _format_inventory(probed.get("loaded_models") or [])
    chosen_vision, vision_message = select_vision_model(spec["id"], vision_model, inventory)
    result = {
        "reachable": bool(probed.get("reachable")),
        "provider": "ollama",
        "machine": spec["id"],
        "endpoint": spec["endpoint"],
        "label": spec["label"],
        "short_label": spec["short_label"],
        "configured_model": text_model if text_model in (probed.get("models") or []) else ((probed.get("models") or [""])[0]),
        "models": list(probed.get("models") or []),
        "checked": True,
        "model_inventory": inventory,
        "loaded_models": loaded,
        "message": probed.get("message") or "",
        "vision_model": chosen_vision,
        "vision_configured": bool(vision_model),
        "vision_available": bool(chosen_vision),
        "vision_message": vision_message,
        "server_url": spec["base_url"],
        "version": probed.get("version") or "",
        "model_count": len(inventory),
        "executable": str(OLLAMA_EXECUTABLE) if spec["id"] == "runpod" or (local_standalone_mode() and spec["id"] == "desktop") else "",
        "models_directory": str(OLLAMA_MODELS_DIR) if spec["id"] == "runpod" or (local_standalone_mode() and spec["id"] == "desktop") else "",
    }
    if not result["reachable"]:
        result["configured_model"] = text_model
        if local_standalone_mode() and spec["id"] == "desktop":
            result["message"] = (
                f"Offline · {spec['label']} · {spec['endpoint']}. "
                "Local Ollama is not responding at http://127.0.0.1:11434. "
                "Start Ollama on this PC. This session does not use the reverse tunnel."
            )
        elif spec["id"] == "runpod":
            result["message"] = (
                f"Offline · {spec['label']} · {spec['endpoint']}. "
                f"RunPod Ollama is not responding at {spec['base_url']}."
            )
        else:
            result["message"] = (
                f"Offline · {spec['label']} · {spec['endpoint']}. "
                f"The SSH tunnel to {spec['base_url']} is not available. "
                "Start Ollama on that computer and keep its private tunnel open."
            )
    elif spec["id"] == "runpod" or (local_standalone_mode() and spec["id"] == "desktop"):
        save_model_inventory(inventory, loaded, result["version"])
    return result


def _ollama_machine_status() -> list[dict]:
    catalog = machine_catalog()
    with ThreadPoolExecutor(max_workers=len(catalog)) as pool:
        return list(pool.map(lambda spec: _ollama_status(spec["id"]), catalog))


def _ai_overview() -> dict:
    providers = _provider_status()
    ollama = providers["ollama"]
    cache_items = {
        "whisper": {"path": str(CACHE_WHISPER), "bytes": directory_bytes(CACHE_WHISPER)},
        "vision": {"path": str(CACHE_VISION), "bytes": directory_bytes(CACHE_VISION)},
        "transcription": {"path": str(CACHE_TRANSCRIPTION), "bytes": directory_bytes(CACHE_TRANSCRIPTION)},
        "processing": {"path": str(CACHE_PROCESSING), "bytes": directory_bytes(CACHE_PROCESSING)},
    }
    model_bytes = directory_bytes(OLLAMA_MODELS_DIR)
    cache_total = sum(item["bytes"] for item in cache_items.values())
    ai_total = directory_bytes(AI_ROOT)
    settings = read_ai_settings()
    return {
        "ollama": ollama,
        "ai_root": str(AI_ROOT),
        "config_directory": str(AI_CONFIG_DIR),
        "temp_directory": str(AI_TEMP_DIR),
        "model_storage_bytes": model_bytes,
        "model_storage_display": format_bytes(model_bytes),
        "cache_usage_bytes": cache_total,
        "cache_usage_display": format_bytes(cache_total),
        "ai_storage_bytes": ai_total,
        "ai_storage_display": format_bytes(ai_total),
        "cache": cache_items,
        "selected_text_model": selected_text_model(OLLAMA_MODEL),
        "selected_vision_model": selected_vision_model(OLLAMA_VISION_MODEL),
        "settings": settings,
        "providers": providers,
        "machines": providers["machines"],
    }


def _clear_safe_ai_caches() -> int:
    """Clear only regenerable work/analysis caches; model weights are excluded."""
    removed_bytes = sum(directory_bytes(path) for path in (AI_TEMP_DIR, CACHE_VISION, CACHE_TRANSCRIPTION, CACHE_PROCESSING))
    root = AI_ROOT.resolve()
    for folder in (AI_TEMP_DIR, CACHE_VISION, CACHE_TRANSCRIPTION, CACHE_PROCESSING):
        resolved = folder.resolve()
        if not resolved.is_relative_to(root) or folder.is_symlink():
            raise RuntimeError(f"Refusing to clear a cache outside the AI folder: {folder}")
        folder.mkdir(parents=True, exist_ok=True)
        for child in folder.iterdir():
            if child.is_symlink() or child.is_file():
                child.unlink(missing_ok=True)
            elif child.is_dir() and child.resolve().is_relative_to(root):
                shutil.rmtree(child)
    return removed_bytes


def _key_problem(check) -> str:
    try:
        check()
    except RuntimeError as exc:
        return str(exc)
    return ""


def _key_configured(check) -> bool:
    return not _key_problem(check)


_XAI_MODEL_CACHE = {"at": 0.0, "models": [], "error": ""}
_XAI_LOCK = threading.Lock()


def _xai_catalog(force: bool = False) -> tuple[list, str]:
    """Live Grok model ids, reused for ten minutes so status polls stay local."""
    now = time.time()
    with _XAI_LOCK:
        cached = _XAI_MODEL_CACHE
        if not force and cached["at"] and now - cached["at"] < 600:
            return list(cached["models"]), cached["error"]
    error = ""
    names = []
    try:
        from .local.llm import list_xai_models
        names = list_xai_models()
    except Exception as exc:
        error = _redact_secrets(str(exc))[:240]
        with _XAI_LOCK:
            names = list(_XAI_MODEL_CACHE["models"])
    with _XAI_LOCK:
        _XAI_MODEL_CACHE["at"] = time.time()
        _XAI_MODEL_CACHE["error"] = error
        if names:
            _XAI_MODEL_CACHE["models"] = list(names)
        return list(names), error


def _xai_work_plan(mode: str, manual_model: str = "") -> dict:
    names, error = _xai_catalog(force=False)
    if error or not names:
        raise ValueError(error or "Grok did not return a model list.")
    return route_grok_models(names, mode, manual_model)


def _provider_status() -> dict:
    machines = _ollama_machine_status()
    by_id = {item["machine"]: item for item in machines}
    primary_machine = "desktop" if local_standalone_mode() else "runpod"
    ollama = by_id.get(primary_machine) or _ollama_status(primary_machine)
    gemini_ready = _key_configured(require_gemini_key)
    openai_ready = _key_configured(require_openai_key)
    xai_problem = _key_problem(require_xai_key)
    xai_ready = not xai_problem
    xai_models, xai_error = _xai_catalog(force=False) if xai_ready else ([], "")
    xai_model = XAI_MODEL if XAI_MODEL in xai_models else (xai_models[0] if xai_models else XAI_MODEL)
    if xai_error:
        xai_message = xai_error
    elif xai_ready and xai_models:
        xai_message = f"Grok key is ready. {len(xai_models)} models."
    elif xai_ready:
        xai_message = "Grok key is ready."
    else:
        xai_message = xai_problem or "Add XAI_API_KEY to the project .env file. xAI keys start with xai-."
    if LLM_PROVIDER == "gemini":
        default = "gemini"
    elif LLM_PROVIDER == "openai":
        default = "openai"
    elif LLM_PROVIDER == "xai":
        default = "xai"
    elif local_standalone_mode():
        default = "ollama:desktop"
    else:
        default = "ollama:runpod"
    return {
        "default": default if default != "ollama:runpod" or "ollama" in PROVIDER_MODEL_CHOICES else "ollama:runpod",
        "ollama": ollama,
        "ollama:runpod": by_id.get("runpod", ollama),
        "ollama:desktop": by_id.get("desktop") or _ollama_status("desktop"),
        "ollama:laptop": by_id.get("laptop") or _ollama_status("laptop"),
        "machines": machines,
        "gemini": {
            "reachable": None,
            "configured": gemini_ready,
            "label": "Gemini API",
            "models": list(GEMINI_MODEL_CHOICES),
            "configured_model": GEMINI_MODEL,
            "message": "Gemini key is ready." if gemini_ready else "Add GEMINI_API_KEY to the project .env file.",
        },
        "openai": {
            "reachable": None,
            "configured": openai_ready,
            "label": "OpenAI API",
            "models": list(OPENAI_MODEL_CHOICES),
            "configured_model": OPENAI_MODEL,
            "message": "OpenAI key is ready." if openai_ready else "Add OPENAI_API_KEY to the project .env file.",
        },
        "xai": {
            "reachable": None,
            "configured": xai_ready and bool(xai_models) and not xai_error,
            "label": "Grok",
            "models": xai_models,
            "configured_model": xai_model,
            "message": xai_message,
        },
    }


def _job_vision_function(options: dict):
    """Frame description stays on the job's machine, or Grok when that provider is selected."""
    provider = str((options or {}).get("provider") or "ollama").strip().lower()
    if provider == "xai":
        chosen = str((options or {}).get("vision_model") or (options or {}).get("model") or "").strip()
        if not chosen:
            return None
        from .local.llm import call_xai_vision
        def inspect(prompt, images, _model=chosen):
            return call_xai_vision(prompt, images, model=_model)
        inspect.cache_key = f"xai:{chosen}"
        inspect.model_label = chosen
        return inspect
    configured = selected_vision_model(OLLAMA_VISION_MODEL)
    machine = "runpod" if provider != "ollama" else str((options or {}).get("machine") or "runpod")
    selected_model = str((options or {}).get("model") or "") if provider == "ollama" else ""
    if not configured and not selected_model:
        return None
    try:
        spec = resolve_machine(machine)
    except ValueError:
        return None
    status = _ollama_status(spec["id"])
    chosen, _message = resolve_vision_model(
        spec["id"], selected_model, configured, status.get("model_inventory") or [],
    )
    if not chosen:
        return None
    from .local.llm import call_ollama_vision
    base_url = spec["base_url"]
    def inspect(prompt, images, _model=chosen, _url=base_url):
        return call_ollama_vision(prompt, images, model=_model, base_url=_url)
    inspect.cache_key = f"{spec['id']}:{chosen}"
    return inspect


def _redact_secrets(message: str) -> str:
    for name in (
        "MUAPI_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "XAI_API_KEY",
        "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "CLIPPER_WORKER_TOKEN",
        "CLIPPER_API_TOKEN", "CLIPPER_LOCAL_COMPANION_TOKEN",
    ):
        secret = os.getenv(name, "").strip()
        if secret:
            message = message.replace(secret, "[redacted]")
    return message


def _copy_clip_to_r2(job: dict, clip: dict, clip_number: int) -> bool:
    """Best-effort private upload; never make the local clip depend on R2."""
    try:
        clip["r2_object_key"] = upload_clip(clip["clip_url"], job["id"], clip_number)
        return True
    except Exception as exc:
        clip.pop("r2_object_key", None)
        append_ai_log(
            time.strftime("%Y-%m-%d %H:%M:%S"), "r2-upload",
            f"Clip {clip_number} upload failed ({type(exc).__name__}); local clip was kept.",
        )
        return False


def _clip_download_name(title: str, suffix: str) -> str:
    """Turn a clip title into a Windows file name, keeping both hook lines."""
    text = str(title or "").replace(" / ", " - ").replace("/", " - ").replace("|", " - ")
    return f"{_safe_folder_part(text, 'Clip', limit=80)}{suffix}"


def _content_disposition(filename: str) -> str:
    """Name a played file without forcing the browser to download it."""
    ascii_name = filename.encode("ascii", "ignore").decode("ascii")
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]", "", ascii_name).strip(" .") or "clip"
    if "." not in ascii_name and "." in filename:
        ascii_name += Path(filename).suffix
    return f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


def _clip_records(job: dict) -> list[dict]:
    records = []
    for source_index, clip in enumerate((job.get("result") or {}).get("shorts", [])):
        path = clip.get("clip_url")
        if not path or not os.path.isfile(path):
            continue
        info = clip.get("video_info") or {}
        upload = clip.get("upload_metadata") or {}
        records.append({
            "clip_number": len(records) + 1,
            "title": str(upload.get("title") or clip.get("title") or "Clip"),
            "start": float(clip.get("start_time") or 0),
            "end": float(clip.get("end_time") or 0),
            "duration": round(float(info.get("duration") or ((clip.get("end_time") or 0) - (clip.get("start_time") or 0))), 2),
            "natural_duration": clip.get("natural_duration"),
            "duration_expanded": bool(clip.get("duration_expanded", False)),
            "duration_note": clip.get("duration_note", ""),
            "width": info.get("width"), "height": info.get("height"),
            "fps": info.get("fps"), "video_codec": info.get("video_codec"),
            "audio_codec": info.get("audio_codec"), "size": info.get("size"),
            "category": clip.get("category", "other"), "score": clip.get("score", 0),
            "confidence": clip.get("confidence", 0),
            "description": clip.get("description", ""),
            "reason_selected": clip.get("reason_selected", ""),
            "viewer_engagement": clip.get("viewer_engagement", ""),
            "hook": clip.get("hook", clip.get("hook_sentence", "")),
            "main_event": clip.get("main_event", ""), "payoff": clip.get("payoff", ""),
            "loudness_lufs": clip.get("loudness_lufs"),
            "framing_info": clip.get("framing_info", {}),
            "branding": public_branding_meta(clip.get("branding")),
            "evidence": clip.get("source_evidence", clip.get("evidence", [])),
            "accepted": bool(upload.get("accepted", True)),
            "source_index": source_index,
            "url": f"/api/jobs/{job['id']}/clips/{source_index}/video?v={int(os.path.getmtime(path))}",
            "r2_download_url": f"/api/jobs/{job['id']}/clips/{source_index}/r2-download" if clip.get("r2_object_key") else None,
            "srt_url": f"/api/jobs/{job['id']}/clips/{source_index}/srt" if clip.get("captions_path") else None,
            "ass_url": f"/api/jobs/{job['id']}/clips/{source_index}/ass" if clip.get("styled_captions_path") else None,
            "upload": upload,
        })
    return records


def _upload_package(job: dict) -> dict:
    clips = []
    for index, clip in enumerate((job.get("result") or {}).get("shorts", []), start=1):
        metadata = clip.get("upload_metadata") or {}
        clips.append({
            "clip_number": index,
            "file": Path(clip.get("clip_url") or "").name,
            "start_seconds": float(clip.get("start_time") or 0),
            "end_seconds": float(clip.get("end_time") or 0),
            "title": metadata.get("title") or clip.get("title") or "Clip",
            "description": metadata.get("description", ""),
            "hashtags": metadata.get("hashtags", []),
            "tags": metadata.get("tags", []),
            "category_id": metadata.get("category_id", "20"),
            "publish_at": metadata.get("publish_at", ""),
            "youtube_status": metadata.get("youtube_status", ""),
            "youtube_video_id": metadata.get("youtube_video_id", ""),
            "thumbnail_hooks": metadata.get("thumbnail_hooks", []),
            "selected_thumbnail_hook": metadata.get("selected_thumbnail_hook", 0),
            "accepted": bool(metadata.get("accepted", True)),
            "category": clip.get("category", "other"),
            "engagement_score": clip.get("score", 0),
            "reason_selected": clip.get("reason_selected", ""),
            "evidence": clip.get("source_evidence", clip.get("evidence", [])),
        })
    return {
        "source_url": job.get("options", {}).get("url", ""),
        "clips": clips,
        "note": "Review titles, hashtags, and hook text before publishing. Views are not guaranteed.",
    }


def _output_root_for_job(job: dict) -> Path:
    options = job.get("options") or {}
    configured = options.get("output_dir")
    if configured:
        try:
            return _absolute_output_path(configured)
        except (OSError, ValueError):
            pass
    folder = Path(job.get("output_folder") or "")
    for root in (OUTPUT_ROOT, LEGACY_OUTPUT_ROOT):
        if folder.is_absolute() and folder.resolve().is_relative_to(root):
            return root
    return OUTPUT_ROOT


def _known_output_root(folder: Path, preferred=None) -> Optional[Path]:
    folder = folder.resolve()
    roots = []
    if preferred:
        try:
            roots.append(_absolute_output_path(preferred))
        except (OSError, ValueError):
            pass
    roots.extend((OUTPUT_ROOT, LEGACY_OUTPUT_ROOT))
    for root in dict.fromkeys(roots):
        if folder.is_relative_to(root):
            return root
    return None


def _save_render_settings(settings: dict) -> None:
    AI_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    temporary = RENDER_SETTINGS_PATH.with_name(RENDER_SETTINGS_PATH.name + ".tmp")
    temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(RENDER_SETTINGS_PATH)


def _persist_upload_package(job: dict) -> Path:
    folder = Path(job.get("output_folder") or "").resolve()
    if not folder.is_relative_to(_output_root_for_job(job)) or not folder.is_dir():
        raise ValueError("The clip output folder is outside the configured clips folder.")
    path = folder / "upload_metadata.json"
    temp_path = folder / "upload_metadata.json.tmp"
    try:
        temp_path.write_text(json.dumps(_upload_package(job), ensure_ascii=False, indent=2), encoding="utf-8")
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)
    return path


def _read_history_index() -> list[dict]:
    try:
        payload = json.loads(HISTORY_INDEX_PATH.read_text(encoding="utf-8"))
        entries = payload.get("jobs", []) if isinstance(payload, dict) else []
        return [item for item in entries if isinstance(item, dict) and re.fullmatch(r"[0-9a-f]{32}", str(item.get("id", "")))]
    except (OSError, ValueError, TypeError):
        return []


def _import_legacy_output_history() -> None:
    """Add earlier output folders with upload packages to the new history view."""
    known_folders = {str(item.get("output_folder") or "").casefold() for item in _read_history_index()}
    folders = []
    for root in dict.fromkeys((OUTPUT_ROOT, LEGACY_OUTPUT_ROOT)):
        try:
            folders.extend((folder, root) for folder in root.iterdir())
        except OSError:
            continue
    for folder, output_root in folders:
        try:
            resolved_folder = folder.resolve()
            if (not folder.is_dir() or folder.is_symlink()
                    or not resolved_folder.is_relative_to(output_root)
                    or str(resolved_folder).casefold() in known_folders):
                continue
            package = json.loads((resolved_folder / "upload_metadata.json").read_text(encoding="utf-8"))
            package_clips = package.get("clips", []) if isinstance(package, dict) else []
            shorts = []
            timestamps = []
            for item in package_clips if isinstance(package_clips, list) else []:
                if not isinstance(item, dict):
                    continue
                name = Path(str(item.get("file") or "")).name
                clip_path = resolved_folder / name
                if not name.lower().endswith(".mp4") or not clip_path.is_file():
                    continue
                info = probe_video(str(clip_path))
                try:
                    start, end = float(item.get("start_seconds") or 0), float(item.get("end_seconds") or 0)
                except (TypeError, ValueError):
                    start, end = 0.0, 0.0
                shorts.append({
                    "title": str(item.get("title") or clip_path.stem),
                    "start_time": start, "end_time": end,
                    "duration": float(info.get("duration") or max(0, end - start)),
                    "category": str(item.get("category") or "other"),
                    "score": int(item.get("engagement_score") or 0),
                    "reason_selected": str(item.get("reason_selected") or ""),
                    "evidence": item.get("evidence") or [],
                    "source_evidence": item.get("evidence") or [],
                    "clip_url": str(clip_path), "video_info": info,
                    "upload_metadata": {
                        "title": str(item.get("title") or clip_path.stem),
                        "description": str(item.get("description") or ""),
                        "hashtags": item.get("hashtags") or [],
                        "thumbnail_hooks": item.get("thumbnail_hooks") or [],
                        "selected_thumbnail_hook": item.get("selected_thumbnail_hook", 0),
                        "accepted": bool(item.get("accepted", True)),
                    },
                })
                timestamps.append(clip_path.stat().st_mtime)
            if not shorts:
                continue
            job_id = uuid.uuid5(uuid.NAMESPACE_URL, str(resolved_folder).casefold()).hex
            finished = max(timestamps)
            started = min(timestamps)
            options = {"url": str(package.get("source_url") or ""), "num_clips": len(shorts),
                       "aspect_ratio": "9:16", "quality": "2160", "captions": True,
                        "provider": "ollama", "machine": "runpod", "endpoint": "runpod-ollama",
                        "model": selected_text_model(OLLAMA_MODEL),
                        "output_dir": str(output_root), "framing": "full_blur", "caption_position": "bottom",
                        "caption_font_size": 50, "caption_font_family": "DejaVu Sans", "caption_font_style": "bold",
                        "caption_outline": 1, "caption_shadow": 2,
                       "caption_highlight_color": "yellow", "analysis_depth": "deep"}
            legacy_job = {
                "id": job_id, "options": options, "status": "complete", "stage": "complete",
                "progress": 100, "overall_progress": 100, "message": "Imported from saved clip folder",
                "started_at": started, "finished_at": finished, "updated_at": finished,
                "logs": [{"time": finished, "stage": "complete", "message": "Imported from saved clip folder"}],
                "result": {"source_path": None, "transcript": {"duration": 0, "segments": []},
                           "shorts": shorts, "candidates": [], "analysis_summary": {}},
                "output_folder": str(resolved_folder), "analysis": {},
            }
            _persist_history_job(legacy_job)
            known_folders.add(str(resolved_folder).casefold())
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, json.JSONDecodeError):
            continue


def _remember_job_ranges(job: dict, clips: list) -> None:
    """Save rendered timestamps so a later job on this video skips them."""
    source = str((job.get("options") or {}).get("url") or "").strip()
    if not source:
        return
    try:
        remember_clipped_ranges(source, clips)
    except OSError:
        pass


def _persist_history_job(job: dict) -> None:
    """Save completed job details outside the temporary caches for later review."""
    if job.get("status") != "complete" or not job.get("id"):
        return
    folder = Path(job.get("output_folder") or "").resolve()
    if not folder.is_relative_to(_output_root_for_job(job)) or not folder.is_dir():
        raise ValueError("The completed clip folder is outside the configured output folder.")
    job_id = str(job["id"])
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise ValueError("Invalid job identifier.")
    result = job.get("result") or {}
    transcript = result.get("transcript") or {}
    source_path = Path(result.get("source_path") or "").resolve()
    if not source_path.is_file() or not source_path.is_relative_to(AI_ROOT.resolve()):
        source_path = None
    kept_clips = []
    for clip in result.get("shorts", []):
        item = dict(clip)
        clip_path = Path(item.get("clip_url") or "").resolve()
        if not clip_path.is_file() or not clip_path.is_relative_to(folder):
            continue
        item["clip_url"] = str(clip_path)
        for key in ("captions_path", "styled_captions_path"):
            value = item.get(key)
            if value:
                sidecar = Path(value).resolve()
                item[key] = str(sidecar) if sidecar.is_file() and sidecar.is_relative_to(folder) else None
        kept_clips.append(item)
    if not kept_clips:
        raise ValueError("No saved clip files were found for this completed job.")
    stored_job = {
        "id": job_id, "options": dict(job.get("options") or {}),
        "status": "complete", "stage": "complete", "progress": 100,
        "overall_progress": 100, "message": str(job.get("message") or "Clips are ready"),
        "started_at": float(job.get("started_at") or time.time()),
        "finished_at": float(job.get("finished_at") or time.time()),
        "updated_at": float(job.get("updated_at") or time.time()),
        "logs": list(job.get("logs") or []), "error": None,
        "metadata_error": job.get("metadata_error"),
        "analysis": dict(job.get("analysis") or {}),
        "output_folder": str(folder),
        "output_dir": str(_output_root_for_job(job)),
        "result": {
            "source_path": str(source_path) if source_path else None,
            "transcript": {"duration": transcript.get("duration", 0),
                            "language": transcript.get("language"),
                            "segments": transcript.get("segments", [])},
            "shorts": kept_clips,
            "candidates": list(result.get("candidates") or []),
            "analysis_summary": dict(result.get("analysis_summary") or {}),
        },
    }
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    record_path = HISTORY_DIR / f"{job_id}.json"
    temporary = record_path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"version": 1, "job": stored_job}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(record_path)
    entries = [entry for entry in _read_history_index() if entry.get("id") != job_id]
    entries.append({
        "id": job_id, "title": folder.name,
        "source_url": str((job.get("options") or {}).get("url") or ""),
        "output_folder": str(folder), "clip_count": len(kept_clips),
        "output_dir": str(_output_root_for_job(job)),
        "started_at": stored_job["started_at"], "finished_at": stored_job["finished_at"],
    })
    entries.sort(key=lambda item: float(item.get("finished_at") or 0), reverse=True)
    index_temp = HISTORY_INDEX_PATH.with_suffix(".json.tmp")
    index_temp.write_text(json.dumps({"version": 1, "jobs": entries}, ensure_ascii=False, indent=2), encoding="utf-8")
    index_temp.replace(HISTORY_INDEX_PATH)


def _restore_history_job(job_id: str) -> dict | None:
    if not re.fullmatch(r"[0-9a-f]{32}", str(job_id)):
        return None
    with LOCK:
        existing = JOBS.get(job_id)
    if existing:
        return existing
    path = HISTORY_DIR / f"{job_id}.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        stored = payload.get("job") if isinstance(payload, dict) else None
        if not isinstance(stored, dict) or stored.get("id") != job_id:
            return None
        folder = Path(stored.get("output_folder") or "").resolve()
        output_root = _known_output_root(folder, (stored.get("options") or {}).get("output_dir"))
        if not folder.is_dir() or output_root is None:
            return None
        stored_options = stored.get("options")
        if not isinstance(stored_options, dict):
            stored_options = {}
            stored["options"] = stored_options
        stored_options["output_dir"] = str(output_root)
        result = stored.get("result") if isinstance(stored.get("result"), dict) else {}
        source_path = Path(result.get("source_path") or "").resolve()
        if not source_path.is_file() or not source_path.is_relative_to(AI_ROOT.resolve()):
            result["source_path"] = None
        clips = []
        for clip in result.get("shorts", []):
            if not isinstance(clip, dict):
                continue
            clip_path = Path(clip.get("clip_url") or "").resolve()
            if not clip_path.is_file() or not clip_path.is_relative_to(folder):
                continue
            for key in ("captions_path", "styled_captions_path"):
                value = clip.get(key)
                if value:
                    sidecar = Path(value).resolve()
                    clip[key] = str(sidecar) if sidecar.is_file() and sidecar.is_relative_to(folder) else None
            clips.append(clip)
        if not clips:
            return None
        result["shorts"] = clips
        restored = {
            **stored, "output_folder": str(folder), "result": result,
            "cancel_event": threading.Event(),
        }
        with LOCK:
            return JOBS.setdefault(job_id, restored)
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _set_caption_repair(job: dict, *, running: bool, progress: float, message: str, error: str = "") -> None:
    with LOCK:
        job["caption_repair"] = {
            "running": running,
            "progress": max(0, min(100, round(progress, 1))),
            "message": _redact_secrets(message)[:240],
            "error": _redact_secrets(error)[:300],
        }
        job["updated_at"] = time.time()


def _clip_filename(path: Path) -> Path:
    """The clip's own filename, with no spoken-caption or edit suffix after the title."""
    source = Path(path)
    stem = source.stem
    cut = len(stem)
    for marker in ("_spoken_", "_edit_"):
        index = stem.find(marker)
        if 0 < index < cut:
            cut = index
    return source.with_name(f"{stem[:cut]}.mp4")


def _publish_rendered_clip(rendered: Path, final: Path) -> Path:
    """Move a finished render onto the clip's own filename."""
    rendered = Path(rendered)
    final = Path(final)
    if rendered.resolve() == final.resolve():
        return final
    for suffix in (".mp4", ".srt", ".ass"):
        source = rendered.with_suffix(suffix)
        if not source.is_file():
            continue
        target = final.with_suffix(suffix)
        if source.resolve() != target.resolve():
            source.replace(target)
    return final


def _remove_replaced_clip_files(previous: Path, current: Path) -> None:
    """Delete the clip this render replaced, including its caption files."""
    try:
        previous = Path(previous).resolve()
        current = Path(current).resolve()
    except OSError:
        return
    if previous == current or previous.parent != current.parent or not previous.is_file():
        return
    for path in (previous, previous.with_suffix(".srt"), previous.with_suffix(".ass")):
        try:
            if path.is_file() and path.resolve() != current:
                path.unlink()
        except OSError:
            pass


def _finished_spoken_file(clip: dict, folder: Path) -> Optional[Path]:
    """A chapter video that already has a caption file beside it."""
    video = Path(str(clip.get("clip_url") or ""))
    captions = Path(str(clip.get("captions_path") or ""))
    if captions.is_file() and captions.stat().st_size > 0 and video.is_file() and video.is_relative_to(folder):
        return video
    if not video.name:
        return None
    prefix = f"{video.stem.split('_spoken_')[0]}_spoken_"
    candidates = []
    for path in folder.glob("*_spoken_*.mp4"):
        sidecar = path.with_suffix(".srt")
        if path.stem.startswith(prefix) and path.is_file() and path.stat().st_size > 0 and sidecar.is_file() and sidecar.stat().st_size > 0:
            candidates.append(path)
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


def rerender_chapter_spoken_captions(job: dict, *, transcribe=None, crop=None, progress=None) -> dict:
    """Transcribe the cached source once and redraw each chapter short with those words.

    Chapter start, end, title, and saved upload details stay as they are.
    """
    from .youtube_chapters import CAPTION_MISSING_NOTE

    if job.get("status") != "complete":
        raise ValueError("Spoken captions can be added after the chapter shorts finish.")
    options = job.get("options") or {}
    if options.get("clip_source") != "youtube_chapters":
        raise ValueError("Spoken captions are added for YouTube chapter shorts.")
    if not options.get("captions", True):
        raise ValueError("Turn captions on before adding spoken captions.")
    result = job.get("result") or {}
    shorts = result.get("shorts") or []
    if not shorts:
        raise ValueError("This job has no chapter shorts to update.")
    source_path = Path(result.get("source_path") or "").resolve()
    folder = Path(job.get("output_folder") or "").resolve()
    output_root = _output_root_for_job(job)
    if not source_path.is_file() or not folder.is_relative_to(output_root) or not folder.is_dir():
        raise ValueError("The cached source or this clip's output folder is unavailable.")
    report = progress or (lambda _percent, _message: None)
    saved_segments = list(((result.get("transcript") or {}).get("segments") or []))
    if saved_segments:
        segments = saved_segments
        duration = float((result.get("transcript") or {}).get("duration") or 0)
    else:
        report(0, "Transcribing the spoken words")
        if transcribe is None:
            from .local.transcriber import transcribe_local

            def _transcribe_progress(percent, message):
                report((percent or 0) * 0.4, message or "Transcribing the spoken words")

            transcript = transcribe_local(
                str(source_path), cache_dir=str(source_path.parent),
                progress_callback=_transcribe_progress,
            )
        else:
            transcript = transcribe(str(source_path), cache_dir=str(source_path.parent))
        segments = list((transcript or {}).get("segments") or [])
        duration = float((transcript or {}).get("duration") or 0)
        result["transcript"] = {"segments": segments, "duration": duration}
    if not segments:
        return {"added": False, "message": CAPTION_MISSING_NOTE, "count": 0}
    source_duration = float(probe_video(str(source_path)).get("duration") or 0)
    render_options = _options_with_current_render_settings(options)
    crop_fn = crop or crop_clip_local
    updated = 0
    total = len(shorts)
    for index, clip in enumerate(shorts, start=1):
        if _clip_is_on_youtube(clip):
            continue
        start = float(clip.get("start_time") or 0)
        end = float(clip.get("end_time") or 0)
        if end <= start or (source_duration and end > source_duration + 0.05):
            raise ValueError("A chapter cut no longer fits inside the source video.")
        previous_path = Path(clip.get("clip_url") or "").resolve()
        if not previous_path.is_file() or not previous_path.is_relative_to(folder):
            raise ValueError("A chapter short is no longer in its output folder.")
        report(index / total * 100, f"Chapter {index} of {total}")
        existing = _finished_spoken_file(clip, folder)
        if existing is not None:
            reusable = existing
            if not (clip.get("captions_path") and Path(str(clip.get("captions_path"))).is_file()):
                try:
                    probed = probe_video(str(existing))
                except Exception:
                    probed = {}
                if float(probed.get("duration") or 0) <= 0.5:
                    reusable = None
                    leftover = existing.with_name(existing.name + ".incomplete")
                    try:
                        existing.replace(leftover)
                    except OSError:
                        pass
            if reusable is not None:
                if reusable != previous_path:
                    metadata = dict(clip.get("upload_metadata") or {})
                    description = str(clip.get("description") or "")
                    hook_title = " ".join(str(clip.get("hook_title") or clip.get("title") or "").split())
                    adopted = {
                        **clip,
                        "clip_url": str(reusable),
                        "video_info": probe_video(str(reusable)),
                        "loudness_lufs": measure_loudness(str(reusable)),
                        "title": hook_title,
                        "hook_title": hook_title,
                        "description": "YouTube chapter" if description == CAPTION_MISSING_NOTE else description,
                        "upload_metadata": metadata,
                        "captions_path": str(reusable.with_suffix(".srt")),
                        "styled_captions_path": str(reusable.with_suffix(".ass")) if reusable.with_suffix(".ass").is_file() else None,
                    }
                    if upload_enabled() and not _copy_clip_to_r2(job, adopted, index):
                        job["metadata_error"] = "The captioned clip is saved locally, but its Cloudflare copy could not be updated."
                    shorts[index - 1] = adopted
                    _persist_history_safely(job)
                    _remove_replaced_clip_files(previous_path, reusable)
                updated += 1
                continue
        hook_title = " ".join(str(clip.get("hook_title") or clip.get("title") or "").split())
        if not hook_title:
            raise ValueError("A chapter short is missing its title.")
        final_path = _clip_filename(previous_path)
        work_path = folder / f".{final_path.stem}.{uuid.uuid4().hex[:6]}.part.mp4"
        branding = select_clip_branding(
            _branding_settings_from(render_options),
            previous=clip.get("branding"),
            mode="retain",
        )
        try:
            crop_fn(
                str(source_path), start, end, render_options.get("aspect_ratio", "9:16"), str(work_path),
                transcript_segments=segments, captions=True,
                framing=render_options.get("framing", "full_blur"),
                caption_position=render_options.get("caption_position", "bottom"),
                caption_highlight_color=render_options.get("caption_highlight_color", "yellow"),
                caption_font_size=render_options.get("caption_font_size", 50),
                caption_font_family=render_options.get("caption_font_family", "DejaVu Sans"),
                caption_font_style=render_options.get("caption_font_style", "bold"),
                caption_outline=render_options.get("caption_outline", 1),
                caption_shadow=render_options.get("caption_shadow", 2),
                caption_margin=render_options.get("caption_margin", 23),
                branding_settings=_branding_settings_from(render_options),
                branding_selection=branding,
                branding_mode="retain",
                hook_title=hook_title,
            )
            if not work_path.with_suffix(".srt").is_file():
                raise RuntimeError("The spoken transcript did not produce captions for a chapter.")
            new_path = _publish_rendered_clip(work_path, final_path)
        except Exception:
            for suffix in (".mp4", ".srt", ".ass"):
                try:
                    work_path.with_suffix(suffix).unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        metadata = dict(clip.get("upload_metadata") or {})
        description = str(clip.get("description") or "")
        refreshed = {
            **clip,
            "start_time": start,
            "end_time": end,
            "duration": round(end - start, 2),
            "clip_url": str(new_path),
            "video_info": probe_video(str(new_path)),
            "loudness_lufs": measure_loudness(str(new_path)),
            "branding": public_branding_meta(branding),
            "title": hook_title,
            "hook_title": hook_title,
            "description": "YouTube chapter" if description == CAPTION_MISSING_NOTE else description,
            "upload_metadata": metadata,
        }
        srt = new_path.with_suffix(".srt")
        ass = new_path.with_suffix(".ass")
        refreshed["captions_path"] = str(srt) if srt.is_file() else None
        refreshed["styled_captions_path"] = str(ass) if ass.is_file() else None
        if not refreshed["captions_path"]:
            raise RuntimeError("The spoken transcript did not produce captions for a chapter.")
        if upload_enabled() and not _copy_clip_to_r2(job, refreshed, index):
            job["metadata_error"] = "The captioned clip is saved locally, but its Cloudflare copy could not be updated."
        shorts[index - 1] = refreshed
        updated += 1
        _persist_history_safely(job)
        _remove_replaced_clip_files(previous_path, new_path)
    report(100, "Spoken captions added")
    return {"added": True, "message": "Spoken captions added", "count": updated}


def _chapter_caption_worker(job: dict) -> None:
    try:
        outcome = rerender_chapter_spoken_captions(
            job, progress=lambda percent, message: _set_caption_repair(job, running=True, progress=percent, message=message),
        )
        with LOCK:
            job["message"] = outcome["message"]
        _set_caption_repair(job, running=False, progress=100 if outcome["added"] else 0, message=outcome["message"])
        _persist_history_safely(job)
    except Exception as exc:
        _set_caption_repair(job, running=False, progress=0, message="Spoken captions were not added", error=str(exc))


def _persist_history_safely(job: dict) -> None:
    try:
        _persist_history_job(job)
        job.pop("history_error", None)
    except (OSError, ValueError, TypeError) as exc:
        job["history_error"] = f"Clips are ready, but history could not be saved: {exc}"
        append_ai_log(time.strftime("%Y-%m-%d %H:%M:%S"), "history", job["history_error"])


def _apply_upload_ledger(job: dict) -> None:
    """Mark clips that already have a YouTube video so Schedule will not send them again."""
    if not job or job.get("status") != "complete":
        return
    try:
        seed_uploaded_clips(HISTORY_DIR, (OUTPUT_ROOT, LEGACY_OUTPUT_ROOT))
    except OSError:
        pass
    source = str((job.get("options") or {}).get("url") or "")
    changed = False
    for clip in (job.get("result") or {}).get("shorts") or []:
        if not isinstance(clip, dict):
            continue
        metadata = clip.setdefault("upload_metadata", {})
        if not isinstance(metadata, dict):
            metadata = {}
            clip["upload_metadata"] = metadata
        video_id = str(metadata.get("youtube_video_id") or "").strip()
        if video_id:
            metadata["youtube_status"] = "scheduled"
            if not match_upload(source=source, start=clip.get("start_time"), end=clip.get("end_time"), file_path=clip.get("clip_url") or ""):
                remember_upload(
                    source=source,
                    start=clip.get("start_time"),
                    end=clip.get("end_time"),
                    file_path=clip.get("clip_url") or "",
                    video_id=video_id,
                    title=metadata.get("title") or clip.get("title") or "",
                    publish_at=metadata.get("publish_at") or "",
                )
            continue
        known = match_upload(
            source=source,
            start=clip.get("start_time"),
            end=clip.get("end_time"),
            file_path=clip.get("clip_url") or "",
        )
        if not known:
            continue
        metadata["youtube_video_id"] = known.get("youtube_video_id") or ""
        metadata["youtube_status"] = "scheduled"
        metadata["youtube_error"] = ""
        if known.get("publish_at") and not metadata.get("publish_at"):
            metadata["publish_at"] = known["publish_at"]
        changed = True
    if changed:
        try:
            _persist_upload_package(job)
            _persist_history_safely(job)
        except (OSError, ValueError, TypeError):
            pass


def _public_job(job: dict) -> dict:
    _apply_upload_ledger(job)
    now = job.get("finished_at") or time.time()
    result = job.get("result") or {}
    candidates = []
    for index, item in enumerate(result.get("candidates", [])):
        candidates.append({key: item.get(key) for key in (
            "title", "category", "description", "reason_selected", "viewer_engagement",
            "start_time", "end_time", "duration", "score", "confidence", "hook",
            "main_event", "payoff", "source_evidence", "evidence",
        )} | {"candidate_index": index})
    return {
        "id": job["id"], "status": job["status"], "stage": job["stage"],
        "progress": job.get("progress"), "overall_progress": job.get("overall_progress", 0),
        "message": job.get("message", ""),
        "elapsed": round(max(0, now - job["started_at"]), 1),
        "logs": list(job.get("logs", [])), "error": job.get("error"),
        "history_error": job.get("history_error"),
        "clips": _clip_records(job), "output_folder": job.get("output_folder"),
        "output_dir": str(_output_root_for_job(job)),
        "source_url": str(job.get("options", {}).get("url") or ""),
        "upload_package_url": f"/api/jobs/{job['id']}/upload-package" if job.get("output_folder") else None,
        "metadata_error": job.get("metadata_error"),
        "analysis": dict(job.get("analysis", {})),
        "analysis_summary": dict(result.get("analysis_summary", {})),
        "candidates": candidates,
        "options": {k: v for k, v in job["options"].items() if k != "url"},
        "ai_trace": dict(job.get("ai_trace") or {}),
        "caption_repair": dict(job.get("caption_repair") or {}),
    }


def _run_job(job: dict) -> None:
    global ACTIVE_JOB
    try:
        opening = str(job["options"].get("ai_plan") or "Checking and preparing the YouTube source")
        _event(job, "downloading", None, opening)
        result = generate_shorts(
            job["options"]["url"], num_clips=job["options"]["num_clips"],
            aspect_ratio=job["options"]["aspect_ratio"],
            download_format=job["options"]["quality"], mode="local",
            captions=job["options"]["captions"],
            ollama_model=job["options"]["model"] if job["options"]["provider"] == "ollama" else None,
            llm_provider=job["options"]["provider"],
            llm_model=job["options"]["model"],
            copy_model=job["options"].get("copy_model") or None,
            ollama_machine=job["options"].get("machine") if job["options"]["provider"] == "ollama" else None,
            ollama_endpoint=job["options"].get("endpoint") if job["options"]["provider"] == "ollama" else None,
            framing=job["options"]["framing"],
            caption_position=job["options"]["caption_position"],
            caption_highlight_color=job["options"]["caption_highlight_color"],
            caption_font_size=job["options"]["caption_font_size"],
            caption_font_family=job["options"]["caption_font_family"],
            caption_font_style=job["options"]["caption_font_style"],
            caption_outline=job["options"]["caption_outline"],
            caption_shadow=job["options"]["caption_shadow"],
            caption_margin=job["options"].get("caption_margin", 23),
            output_root=job["options"]["output_dir"],
            analysis_depth=job["options"].get("analysis_depth", "deep"),
            branding_settings=_branding_settings_from(job["options"]),
            analysis_callback=lambda analysis: _event(
                job, "finding_highlights" if "candidates_discovered" in analysis else "analyzing_video",
                None, analysis.get("message", "Updating analysis results"), analysis,
            ),
            cancel_event=job["cancel_event"],
            progress_callback=lambda stage, percent, message: _event(job, stage, percent, message),
            activity_callback=lambda phase, text: _record_ai_trace(job, phase, text),
            vision_model=job["options"].get("vision_model") or None,
            min_clip_seconds=job["options"].get("min_clip_seconds"),
            clip_source=job["options"].get("clip_source") or "highlights",
        )
        if job["cancel_event"].is_set():
            raise RuntimeError("Job cancelled by user.")
        if job["options"].get("clip_source") == "youtube_chapters" and result.get("chapter_count"):
            job["options"]["num_clips"] = int(result["chapter_count"])
        successful = [clip for clip in result.get("shorts", []) if clip.get("clip_url") and os.path.isfile(clip["clip_url"])]
        if not successful:
            errors = [clip.get("error", "Unknown render error") for clip in result.get("shorts", [])]
            raise RuntimeError("No clips were rendered. " + "; ".join(errors[:3]))
        result["shorts"] = successful
        output_root = Path(job["options"]["output_dir"]).resolve()
        final_folder = Path(result.get("output_folder") or successful[0]["clip_url"]).resolve()
        if not final_folder.is_relative_to(output_root) or not final_folder.is_dir():
            raise RuntimeError(f"Rendered clips were not saved in the configured output folder: {output_root}")
        for clip in successful:
            final_clip = Path(clip["clip_url"]).resolve()
            if (not final_clip.is_file() or final_clip.stat().st_size <= 0
                    or not final_clip.is_relative_to(final_folder)):
                raise RuntimeError(f"A final rendered clip is missing or empty: {final_clip}")
        for clip in successful:
            clip["upload_metadata"] = build_upload_metadata(
                result.get("transcript", {}).get("segments", []),
                clip,
                job["options"]["aspect_ratio"],
            )
        assign_hourly_schedule([clip["upload_metadata"] for clip in successful if clip.get("upload_metadata", {}).get("accepted", True)])
        if upload_enabled():
            _event(job, "uploading", 0, "Copying finished clips to your private Cloudflare R2 bucket")
            uploaded = 0
            failures = 0
            for index, clip in enumerate(successful, start=1):
                if _copy_clip_to_r2(job, clip, index):
                    uploaded += 1
                else:
                    failures += 1
                _event(
                    job, "uploading", round(index * 100 / len(successful)),
                    f"Uploaded {uploaded} of {len(successful)} clips to Cloudflare R2",
                )
            if failures:
                job["metadata_error"] = (
                    f"{uploaded} of {len(successful)} clips were copied to Cloudflare R2. "
                    f"{failures} upload(s) failed; every local clip remains available. Check the R2 settings and dashboard log."
                )
        folder = Path(successful[0]["clip_url"]).parent.resolve()
        with LOCK:
            job["result"] = result
            job["output_folder"] = str(folder)
        try:
            _persist_upload_package(job)
        except (OSError, ValueError) as exc:
            with LOCK:
                job["metadata_error"] = f"Clips are ready, but the upload details file could not be saved: {exc}"
        warning = (result.get("analysis_summary") or {}).get("warning")
        message = warning or f"Finished {len(successful)} playable clip(s) · saved to {final_folder}"
        _event(job, "complete", 100, message[:240], result.get("analysis_summary"))
    except Exception as exc:
        if job["cancel_event"].is_set():
            _event(job, "cancelled", None, "Job stopped. Any finished clips remain in the output folder.")
        else:
            error_message = str(exc)
            denied_path = getattr(exc, "filename", None)
            if denied_path:
                error_message = f"{error_message} (path: {denied_path})"
            safe_error = _redact_secrets(error_message)
            with LOCK:
                job["error"] = safe_error[:600]
            try:
                AI_LOGS_DIR.mkdir(parents=True, exist_ok=True)
                with (AI_LOGS_DIR / "dashboard-job-errors.log").open("a", encoding="utf-8") as error_log:
                    error_log.write(f"\n--- job {job['id']} ({type(exc).__name__}) ---\n")
                    error_log.write(traceback.format_exc())
            except OSError:
                pass
            _event(job, "failed", None, safe_error[:240])
    finally:
        with LOCK:
            job["finished_at"] = time.time()
            if ACTIVE_JOB == job["id"]:
                ACTIVE_JOB = None
            completed = job.get("status") == "complete"
        if completed:
            _persist_history_safely(job)


def _edit_clip_floor(job: dict, clip: dict) -> float:
    """Shortest length Update clip will keep.

    A YouTube chapter, and any clip that is already under the form minimum,
    can stay under one minute. A highlight edit still uses the form minimum.
    """
    options = job.get("options") or {}
    form_floor = float(normalize_min_clip_seconds(options.get("min_clip_seconds", MIN_CLIP_SECONDS)))
    if options.get("clip_source") == "youtube_chapters":
        return 3.0
    try:
        current = float(clip.get("end_time") or 0) - float(clip.get("start_time") or 0)
    except (TypeError, ValueError):
        current = 0.0
    if 0 < current < form_floor:
        return 3.0
    return form_floor


def _edited_hook_title(body: dict, clip: dict) -> str:
    """Use the title from this edit when the page sent one."""
    if "title" in body and body.get("title") is not None:
        title = " ".join(str(body.get("title") or "").split()).strip()
        if not title or len(title) > 100:
            raise ValueError("The clip title must be 1-100 characters.")
        return title
    saved = (clip.get("upload_metadata") or {}).get("title") or clip.get("hook_title") or clip.get("title") or ""
    return " ".join(str(saved).split()).strip()


TITLE_REFRESH = {"running": False, "progress": 0, "message": "", "error": "", "done": 0, "total": 0}


def _title_refresh_state() -> dict:
    with LOCK:
        return dict(TITLE_REFRESH)


def _set_title_refresh(*, running: bool, progress: float, message: str, error: str = "", done: int = 0, total: int = 0) -> None:
    with LOCK:
        TITLE_REFRESH.update({
            "running": running,
            "progress": max(0, min(100, round(progress, 1))),
            "message": _redact_secrets(message)[:240],
            "error": _redact_secrets(error)[:300],
            "done": done,
            "total": total,
        })


def _clip_is_on_youtube(clip: dict) -> bool:
    """A clip already sent, or currently being sent, stays out of later edits."""
    metadata = clip.get("upload_metadata") or {}
    if str(metadata.get("youtube_video_id") or "").strip():
        return True
    return metadata.get("youtube_status") in {"scheduled", "uploading"}


def _clip_needs_title_refresh(clip: dict) -> bool:
    """A finished clip that is not already on YouTube can get the new title."""
    if _clip_is_on_youtube(clip):
        return False
    metadata = clip.get("upload_metadata") or {}
    title = " ".join(str(metadata.get("title") or clip.get("hook_title") or clip.get("title") or "").split())
    return bool(title) and len(title) <= 100


def _saved_clip_title(clip: dict) -> str:
    metadata = clip.get("upload_metadata") or {}
    return " ".join(str(metadata.get("title") or clip.get("hook_title") or clip.get("title") or "").split())


def _clip_title_highlight(title: str, phrase: str = "") -> str:
    chosen = " ".join(str(phrase or "").split())
    if chosen:
        return chosen
    return classify_title_highlights([title], ask_title_model)[0]


def rerender_one_clip(job: dict, index: int, *, start: float, end: float, hook_title: str, branding_mode: str = "retain", title_highlight: str = "") -> None:
    """Draw one clip again with the given title and replace the previous file."""
    if job.get("status") != "complete":
        raise ValueError("Clip timing can be adjusted after rendering finishes.")
    shorts = (job.get("result") or {}).get("shorts", [])
    if not 0 <= index < len(shorts):
        raise ValueError("That clip is no longer available.")
    clip = shorts[index]
    if _clip_is_on_youtube(clip):
        raise ValueError("This clip is already on YouTube and stays as it was sent.")
    source_path = Path(job["result"].get("source_path") or "").resolve()
    folder = Path(job.get("output_folder") or "").resolve()
    output_root = _output_root_for_job(job)
    if not source_path.is_file() or not folder.is_relative_to(output_root) or not folder.is_dir():
        raise ValueError("The cached source or this clip's output folder is unavailable.")
    source_duration = float(probe_video(str(source_path)).get("duration") or 0)
    clip_floor = _edit_clip_floor(job, clip)
    if start < 0 or end <= start or end > source_duration or end - start < clip_floor:
        shown = int(clip_floor) if clip_floor == int(clip_floor) else clip_floor
        raise ValueError(f"The edited clip must be at least {shown} seconds and stay inside the source video. Longer clips are allowed.")
    title = " ".join(str(hook_title or "").split())
    if not title or len(title) > 100:
        raise ValueError("The clip title must be 1-100 characters.")
    previous_path = Path(clip["clip_url"]).resolve()
    if not previous_path.is_relative_to(output_root):
        raise ValueError("The existing clip is outside the configured output folder.")
    created = []
    original_clip = clip
    try:
        final_path = _clip_filename(previous_path)
        work_path = folder / f".{final_path.stem}.{uuid.uuid4().hex[:6]}.part.mp4"
        created.append(work_path)
        mode = branding_mode if branding_mode in {"retain", "reroll", "new"} else "retain"
        options = _options_with_current_render_settings(job.get("options"))
        branding = select_clip_branding(
            _branding_settings_from(options),
            previous=clip.get("branding"),
            mode=mode,
        )
        phrase = _clip_title_highlight(title, title_highlight)
        branding = dict(branding)
        branding["title_highlight"] = join_title_highlights(phrase, branding.get("title_highlight"))
        crop_clip_local(
            str(source_path), start, end, options.get("aspect_ratio", "9:16"), str(work_path),
            transcript_segments=(job["result"].get("transcript") or {}).get("segments", []),
            captions=bool(options.get("captions", True)),
            framing=options.get("framing", "full_blur"),
            caption_position=options.get("caption_position", "bottom"),
            caption_highlight_color=options.get("caption_highlight_color", "yellow"),
            caption_font_size=options.get("caption_font_size", 50),
            caption_font_family=options.get("caption_font_family", "DejaVu Sans"),
            caption_font_style=options.get("caption_font_style", "bold"),
            caption_outline=options.get("caption_outline", 1),
            caption_shadow=options.get("caption_shadow", 2),
            caption_margin=options.get("caption_margin", 23),
            vision_fn=_job_vision_function(options),
            branding_settings=_branding_settings_from(options),
            branding_selection=branding,
            branding_mode=mode,
            hook_title=title,
        )
        for suffix in (".srt", ".ass"):
            sidecar = work_path.with_suffix(suffix)
            if sidecar.exists():
                created.append(sidecar)
        new_path = _publish_rendered_clip(work_path, final_path)
        created.clear()
        metadata = dict(clip.get("upload_metadata") or {})
        metadata["title"] = title
        updated = {**clip, "start_time": start, "end_time": end,
                   "duration": round(end - start, 2), "clip_url": str(new_path),
                   "video_info": probe_video(str(new_path)),
                   "loudness_lufs": measure_loudness(str(new_path)),
                   "branding": public_branding_meta(branding),
                   "title": title, "hook_title": title, "title_highlight": phrase,
                   "upload_metadata": metadata}
        if options.get("captions"):
            srt = new_path.with_suffix(".srt")
            ass = new_path.with_suffix(".ass")
            updated["captions_path"] = str(srt) if srt.is_file() else None
            updated["styled_captions_path"] = str(ass) if ass.is_file() else None
        if upload_enabled() and not _copy_clip_to_r2(job, updated, index + 1):
            job["metadata_error"] = "The edited clip is saved locally, but its Cloudflare copy could not be updated. Check the dashboard log."
        shorts[index] = updated
        _remember_job_ranges(job, [
            {"start_time": clip.get("start_time"), "end_time": clip.get("end_time")},
            {"start_time": start, "end_time": end, "title": title},
        ])
        _persist_upload_package(job)
        _persist_history_safely(job)
        _remove_replaced_clip_files(previous_path, new_path)
    except Exception:
        try:
            shorts[index] = original_clip
        except (IndexError, TypeError):
            pass
        for path in created:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def _title_refresh_targets(overrides: Optional[list] = None) -> list[tuple]:
    """Clips on the open screen, using each title field. Uploaded clips stay as they are."""
    if overrides:
        targets = []
        seen = set()
        for item in overrides:
            if not isinstance(item, dict):
                continue
            job_id = str(item.get("job_id") or "")
            try:
                index = int(item.get("index", -1))
            except (TypeError, ValueError):
                continue
            if (job_id, index) in seen:
                continue
            seen.add((job_id, index))
            job = _complete_job_by_id(job_id)
            shorts = (job.get("result") or {}).get("shorts", []) if job else []
            if job is None or not 0 <= index < len(shorts):
                continue
            clip = shorts[index]
            if not _clip_needs_title_refresh(clip):
                continue
            title = " ".join(str(item.get("title") or "").split()) or _saved_clip_title(clip)
            if not title or len(title) > 100:
                continue
            try:
                start = float(item["start"]) if item.get("start") is not None else float(clip.get("start_time") or 0)
                end = float(item["end"]) if item.get("end") is not None else float(clip.get("end_time") or 0)
            except (TypeError, ValueError, KeyError):
                start = float(clip.get("start_time") or 0)
                end = float(clip.get("end_time") or 0)
            mode = str(item.get("branding_mode") or "retain").strip().lower()
            if mode not in {"retain", "reroll", "new"}:
                mode = "retain"
            targets.append((job, index, title, start, end, mode))
        return targets
    targets = []
    for job, clip, index in _youtube_lineup_rows():
        if not _clip_needs_title_refresh(clip):
            continue
        targets.append((
            job, index, _saved_clip_title(clip),
            float(clip.get("start_time") or 0), float(clip.get("end_time") or 0), "retain",
        ))
    return targets


def _title_refresh_worker(targets: list[tuple]) -> None:
    failed = 0
    total = len(targets)
    error = ""
    try:
        saved = _load_render_settings()
        with LOCK:
            RENDER_SETTINGS.clear()
            RENDER_SETTINGS.update(saved)
        _set_title_refresh(running=True, progress=0, message="Choosing yellow words", done=0, total=total)
        phrases = classify_title_highlights([title for _job, _index, title, _start, _end, _mode in targets], ask_title_model)
        for position, ((job, index, title, start, end, mode), phrase) in enumerate(zip(targets, phrases), 1):
            _set_title_refresh(
                running=True, progress=(position - 1) / total * 100,
                message=f"Clip {position} of {total}", done=position - 1, total=total,
            )
            try:
                rerender_one_clip(
                    job, index,
                    start=start,
                    end=end,
                    hook_title=title,
                    branding_mode=mode,
                    title_highlight=phrase,
                )
            except Exception as exc:
                failed += 1
                error = str(exc)
        updated = total - failed
        message = "Clips updated" if not failed else f"Updated {updated} clips. {failed} could not be rendered."
        _set_title_refresh(running=False, progress=100, message=message, error=error, done=updated, total=total)
    except Exception as exc:
        _set_title_refresh(running=False, progress=0, message="Clips were not updated", error=str(exc), total=total)


def _youtube_tags_from_title(title: str, youtube_format: str) -> list[str]:
    tags = ["Gaming"]
    if youtube_format == "short":
        tags.append("Shorts")
    for word in re.findall(r"[A-Za-z][A-Za-z0-9']{2,24}", title):
        clean = re.sub(r"[^A-Za-z0-9]", "", word)
        if len(clean) < 4 or clean.casefold() in {"this", "that", "with", "from", "your", "they", "them", "have", "what", "when"}:
            continue
        label = clean if clean.isupper() else clean[:1].upper() + clean[1:]
        if label.casefold() not in {item.casefold() for item in tags}:
            tags.append(label)
        if len(tags) >= 8:
            break
    return tags


def _latest_complete_job() -> Optional[dict]:
    _import_legacy_output_history()
    if not JOBS:
        history = _read_history_index()
        if history:
            _restore_history_job(str(history[0].get("id", "")))
    with LOCK:
        finished = [job for job in JOBS.values() if job.get("status") == "complete" and (job.get("result") or {}).get("shorts")]
    if not finished:
        return None
    return max(finished, key=lambda item: item.get("finished_at") or item.get("started_at") or 0)


def _complete_job_by_id(job_id: str) -> Optional[dict]:
    job_id = str(job_id or "").strip()
    if not job_id:
        return None
    with LOCK:
        job = JOBS.get(job_id)
    if job is None:
        job = _restore_history_job(job_id)
    if job and job.get("status") == "complete" and (job.get("result") or {}).get("shorts"):
        return job
    return None


def _jobs_for_upload_lineup() -> list[dict]:
    ids = []
    for item in _read_history_index():
        job_id = str(item.get("id") or "")
        if job_id and job_id not in ids:
            ids.append(job_id)
    with LOCK:
        for job_id in list(JOBS):
            if job_id not in ids:
                ids.append(job_id)
    jobs = []
    for job_id in ids:
        job = _complete_job_by_id(job_id)
        if job and job not in jobs:
            jobs.append(job)
    return jobs


def _youtube_lineup_rows() -> list[tuple[dict, dict, int]]:
    """Waiting clips from the last YouTube job, then the newest finished job."""
    jobs = _jobs_for_upload_lineup()
    by_id = {str(job.get("id") or ""): job for job in jobs}
    rows = []
    for job_id, index in upload_lineup(jobs):
        job = by_id.get(job_id)
        shorts = (job.get("result") or {}).get("shorts", []) if job else []
        if job is None or index < 0 or index >= len(shorts):
            continue
        rows.append((job, shorts[index], index))
    return rows


def _uploaded_youtube_clips() -> list[dict]:
    """Every clip already sent to YouTube, with only enough information to play the file."""
    clips = []
    for job in _jobs_for_upload_lineup():
        _apply_upload_ledger(job)
        for index, clip in enumerate((job.get("result") or {}).get("shorts") or []):
            if not isinstance(clip, dict) or not _clip_is_on_youtube(clip):
                continue
            path = clip.get("clip_url")
            if not path or not os.path.isfile(path):
                continue
            info = clip.get("video_info") or {}
            clips.append({
                "job_id": job.get("id") or "",
                "index": index,
                "duration": round(float(info.get("duration") or ((clip.get("end_time") or 0) - (clip.get("start_time") or 0))), 2),
                "url": f"/api/jobs/{job['id']}/clips/{index}/video?v={int(os.path.getmtime(path))}",
            })
    return clips


def _youtube_queue() -> dict:
    status = connection_status()
    status["redirect_uri"] = f"http://127.0.0.1:{PORT}/api/youtube/oauth/callback"
    rows = _youtube_lineup_rows()
    seen = []
    for job, _clip, _index in rows:
        if job not in seen:
            _apply_upload_ledger(job)
            seen.append(job)
    pending = [
        clip.setdefault("upload_metadata", {})
        for _job, clip, _index in rows
        if not (clip.get("upload_metadata") or {}).get("publish_at")
    ]
    if pending:
        assign_hourly_schedule(pending)
    metadata_rows = [_clip.setdefault("upload_metadata", {}) for _job, _clip, _index in rows]
    repaired, _youtube_updates = align_lineup_to_now(metadata_rows)
    for metadata in metadata_rows:
        if metadata.get("youtube_video_id") and "insufficient authentication scopes" in str(metadata.get("youtube_error") or "").lower():
            metadata["youtube_error"] = ""
            repaired = True
    shortened = False
    for _job, clip, _index in rows:
        metadata = clip.setdefault("upload_metadata", {})
        current = str(metadata.get("title") or clip.get("hook_title") or clip.get("title") or "")
        short = _format_hook_title(current)
        if short and short != current:
            metadata["title"] = short
            clip["title"] = short
            clip["hook_title"] = short
            shortened = True
    if pending or shortened or repaired:
        for job in seen:
            try:
                _persist_upload_package(job)
                _persist_history_safely(job)
            except (OSError, ValueError):
                pass
    latest = rows[-1][0] if rows else _latest_complete_job()
    clips = []
    for job, clip, source_index in rows:
        path = clip.get("clip_url")
        if not path or not os.path.isfile(path):
            continue
        info = clip.get("video_info") or {}
        upload = clip.get("upload_metadata") or {}
        clips.append({
            "job_id": job.get("id") or "",
            "source_title": Path(str(job.get("output_folder") or "")).name,
            "index": source_index,
            "title": upload.get("title") or clip.get("title") or "Clip",
            "description": upload.get("description") or "",
            "hashtags": upload.get("hashtags") or [],
            "tags": upload.get("tags") or _youtube_tags_from_title(upload.get("title") or clip.get("title") or "", upload.get("youtube_format") or "short"),
            "category_label": upload.get("category_label") or "Gaming",
            "category_id": upload.get("category_id") or "20",
            "privacy_status": "private",
            "made_for_kids": False,
            "youtube_format": upload.get("youtube_format") or "short",
            "publish_at": upload.get("publish_at") or "",
            "publish_at_utc": upload.get("publish_at_utc") or "",
            "youtube_status": upload.get("youtube_status") or "ready",
            "youtube_video_id": upload.get("youtube_video_id") or "",
            "youtube_account_id": upload.get("youtube_account_id") or "",
            "youtube_error": upload.get("youtube_error") or "",
            "accepted": bool(upload.get("accepted", True)),
            "duration": round(float(info.get("duration") or ((clip.get("end_time") or 0) - (clip.get("start_time") or 0))), 2),
            "url": f"/api/jobs/{job['id']}/clips/{source_index}/video?v={int(os.path.getmtime(path))}",
            "width": info.get("width"),
            "height": info.get("height"),
        })
    return {"job_id": latest.get("id") if latest else "", "source_url": (latest or {}).get("options", {}).get("url", ""), "clips": clips, **status}


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "RiSoCaClipper/1.0"

    def log_message(self, _format, *args):
        # Avoid logging URLs or request data, which could contain user content.
        return

    def _allowed_local_request(self) -> bool:
        peer = self.client_address[0]
        if peer not in {"127.0.0.1", "::1", "::ffff:127.0.0.1"}:
            self.send_error(403, "Local access only")
            return False
        host = self.headers.get("Host", "").lower()
        if host not in {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}:
            self.send_error(403, "Unexpected host")
            return False
        origin = self.headers.get("Origin")
        if self.command == "POST" and origin and origin.lower() not in {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}:
            self.send_error(403, "Unexpected request origin")
            return False
        return True

    def _send(self, status: int, body: bytes, content_type: str = "application/json; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; media-src 'self' blob:; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str, download_name: str | None = None):
        size = path.stat().st_size
        requested = self.headers.get("Range", "")
        start, end, status = 0, size - 1, 200
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", requested)
        if match:
            left, right = match.groups()
            if left:
                start = int(left)
                end = min(size - 1, int(right)) if right else size - 1
            elif right:
                start = max(0, size - int(right))
            if start >= size or end < start:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        if download_name:
            self.send_header("Content-Disposition", _content_disposition(download_name))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with path.open("rb") as file:
            file.seek(start)
            remaining = length
            while remaining:
                block = file.read(min(1024 * 1024, remaining))
                if not block:
                    break
                self.wfile.write(block)
                remaining -= len(block)

    def _json(self, status: int, value):
        self._send(status, json.dumps(value, ensure_ascii=False).encode("utf-8"))

    def _read_json(self, limit: int = 64 * 1024):
        length = int(self.headers.get("Content-Length", "0"))
        if length < 1 or length > limit:
            raise ValueError("Request is empty or too large.")
        value = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("Expected a JSON object.")
        return value

    def do_GET(self):
        if not self._allowed_local_request():
            return
        route = urlparse(self.path).path
        if route == "/":
            page = Path(__file__).with_name("web").joinpath("dashboard.html")
            self._send(200, page.read_bytes(), "text/html; charset=utf-8")
            return
        if route == "/api/youtube/uploads":
            self._json(200, {"clips": _uploaded_youtube_clips()})
            return
        if route == "/api/youtube":
            self._json(200, _youtube_queue())
            return
        if route == "/api/youtube/connect":
            self._youtube_connect()
            return
        if route == "/api/youtube/oauth/callback":
            self._youtube_oauth_callback()
            return
        if route == "/api/status":
            _import_legacy_output_history()
            if not JOBS:
                history = _read_history_index()
                if history:
                    _restore_history_job(str(history[0].get("id", "")))
            with LOCK:
                jobs = list(JOBS.values())
                active = JOBS.get(ACTIVE_JOB) if ACTIVE_JOB else None
                latest = max(jobs, key=lambda item: item["started_at"]) if jobs else None
                response = {"app": "risoca-clipper-dashboard", "active_job": _public_job(active) if active else None,
                            "latest_job": _public_job(latest) if latest else None,
                            "title_refresh": dict(TITLE_REFRESH)}
            response["providers"] = _provider_status()
            response["ollama"] = response["providers"]["ollama"]
            youtube = connection_status()
            youtube["redirect_uri"] = f"http://127.0.0.1:{PORT}/api/youtube/oauth/callback"
            response["youtube"] = youtube
            self._json(200, response)
            return
        if route == "/api/settings":
            output_available = OUTPUT_ROOT.is_dir()
            assets = discover_branding_assets()
            self._json(200, {
                "settings": dict(RENDER_SETTINGS), "output_dir": str(OUTPUT_ROOT),
                "output_available": output_available,
                "output_message": "Ready" if output_available else f"Output folder is unavailable: {OUTPUT_ROOT}. Choose an available folder and save Settings.",
                "available_fonts": available_caption_fonts(),
                "title_fonts": _title_font_choices(),
                "branding_assets": assets,
                "branding_combinations": branding_combinations(),
            })
            return
        branding_font = re.fullmatch(r"/api/branding/fonts/([^/]+)", route)
        if branding_font:
            path = resolve_branding_font(unquote(branding_font.group(1)))
            if path is None:
                self._json(404, {"error": "Title font not found."})
                return
            content_type = {".otf": "font/otf", ".ttf": "font/ttf", ".ttc": "font/collection"}.get(path.suffix.casefold(), "application/octet-stream")
            self._send(200, path.read_bytes(), content_type)
            return
        branding_asset = re.fullmatch(r"/api/branding/assets/(top_logo|bottom_follow)/([^/]+)", route)
        if branding_asset:
            kind, filename = branding_asset.group(1), unquote(branding_asset.group(2))
            path = resolve_asset_file(kind, filename)
            if path is None:
                self._json(404, {"error": "Branding asset not found."})
                return
            content_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
            self._send(200, path.read_bytes(), content_type)
            return
        if route == "/api/history":
            _import_legacy_output_history()
            entries = []
            for item in _read_history_index():
                folder = Path(item.get("output_folder") or "").resolve()
                record = HISTORY_DIR / f"{item['id']}.json"
                if _known_output_root(folder, item.get("output_dir")) and folder.is_dir() and record.is_file():
                    entries.append(item)
            self._json(200, {"jobs": entries})
            return
        if route == "/api/ai":
            self._json(200, _ai_overview())
            return
        if route == "/api/ai/logs":
            self._json(200, {"lines": read_ai_logs()})
            return
        match = re.fullmatch(r"/api/jobs/([0-9a-f]{32})", route)
        if match:
            _restore_history_job(match.group(1))
            with LOCK:
                job = JOBS.get(match.group(1))
                view = _public_job(job) if job else None
            self._json(200 if view else 404, view or {"error": "Job not found."})
            return
        match = re.fullmatch(r"/api/jobs/([0-9a-f]{32})/upload-package", route)
        if match:
            self._serve_upload_package(match.group(1))
            return
        match = re.fullmatch(r"/api/jobs/([0-9a-f]{32})/clips/(\d+)/r2-download", route)
        if match:
            self._redirect_r2_download(match.group(1), int(match.group(2)))
            return
        match = re.fullmatch(r"/api/jobs/([0-9a-f]{32})/clips/(\d+)/(video|srt|ass)", route)
        if match:
            self._serve_clip(match.group(1), int(match.group(2)), match.group(3))
            return
        self._json(404, {"error": "Not found."})

    def _serve_clip(self, job_id: str, index: int, kind: str):
        _restore_history_job(job_id)
        with LOCK:
            job = JOBS.get(job_id)
            clips = job.get("result", {}).get("shorts", []) if job else []
            clip = clips[index] if 0 <= index < len(clips) else None
            raw_path = (
                clip.get("clip_url") if clip and kind == "video"
                else clip.get("captions_path") if clip and kind == "srt"
                else clip.get("styled_captions_path") if clip else None
            )
        if not raw_path:
            self._json(404, {"error": "File not found."})
            return
        path = Path(raw_path).resolve()
        if not job or not path.is_relative_to(_output_root_for_job(job)) or not path.is_file():
            self._json(404, {"error": "File not found."})
            return
        media = (
            "video/mp4" if kind == "video"
            else "application/x-subrip; charset=utf-8" if kind == "srt"
            else "text/x-ssa; charset=utf-8"
        )
        upload = (clip or {}).get("upload_metadata") or {}
        title = upload.get("title") or (clip or {}).get("hook_title") or (clip or {}).get("title") or ""
        suffix = ".mp4" if kind == "video" else ".srt" if kind == "srt" else ".ass"
        self._send_file(path, media, _clip_download_name(title, suffix))

    def _serve_upload_package(self, job_id: str):
        _restore_history_job(job_id)
        with LOCK:
            job = JOBS.get(job_id)
            folder = Path(job.get("output_folder") or "").resolve() if job else None
        if not folder or not job or not folder.is_relative_to(_output_root_for_job(job)):
            self._json(404, {"error": "Upload package not found."})
            return
        path = folder / "upload_metadata.json"
        if not path.is_file():
            self._json(404, {"error": "Upload package has not been saved yet."})
            return
        self._send(200, path.read_bytes(), "application/json; charset=utf-8")

    def _redirect_r2_download(self, job_id: str, index: int) -> None:
        _restore_history_job(job_id)
        with LOCK:
            job = JOBS.get(job_id)
            clips = job.get("result", {}).get("shorts", []) if job else []
            clip = clips[index] if 0 <= index < len(clips) else None
            object_key = clip.get("r2_object_key") if clip else None
        if not job or not object_key:
            self._json(404, {"error": "This clip has no Cloudflare copy."})
            return
        try:
            download_url = presigned_download_url(object_key)
        except Exception:
            self._json(503, {"error": "Could not create a Cloudflare download link. Check R2 settings and try again."})
            return
        self.send_response(302)
        self.send_header("Location", download_url)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        if not self._allowed_local_request():
            return
        match = re.fullmatch(r"/api/jobs/([0-9a-f]{32})/clips/(\d+)/(video|srt|ass)", urlparse(self.path).path)
        if not match:
            self.send_error(404, "Not found")
            return
        job_id, index, kind = match.group(1), int(match.group(2)), match.group(3)
        _restore_history_job(job_id)
        with LOCK:
            job = JOBS.get(job_id)
            clips = job.get("result", {}).get("shorts", []) if job else []
            clip = clips[index] if 0 <= index < len(clips) else None
            raw_path = (
                clip.get("clip_url") if clip and kind == "video"
                else clip.get("captions_path") if clip and kind == "srt"
                else clip.get("styled_captions_path") if clip else None
            )
        if not raw_path:
            self.send_error(404, "File not found")
            return
        path = Path(raw_path).resolve()
        if not job or not path.is_relative_to(_output_root_for_job(job)) or not path.is_file():
            self.send_error(404, "File not found")
            return
        media = (
            "video/mp4" if kind == "video"
            else "application/x-subrip; charset=utf-8" if kind == "srt"
            else "text/x-ssa; charset=utf-8"
        )
        upload = (clip or {}).get("upload_metadata") or {}
        title = upload.get("title") or (clip or {}).get("hook_title") or (clip or {}).get("title") or ""
        suffix = ".mp4" if kind == "video" else ".srt" if kind == "srt" else ".ass"
        self._send_file(path, media, _clip_download_name(title, suffix))

    def do_POST(self):
        if not self._allowed_local_request():
            return
        route = urlparse(self.path).path
        if route == "/api/ai/clear-cache":
            with LOCK:
                active = bool(ACTIVE_JOB)
            if active:
                self._json(409, {"error": "Wait for the running job to finish before clearing caches."})
                return
            try:
                cleared = _clear_safe_ai_caches()
            except (OSError, RuntimeError) as exc:
                self._json(500, {"error": str(exc)})
                return
            append_ai_log(time.strftime("%Y-%m-%d %H:%M:%S"), "ai-cache", f"Cleared {format_bytes(cleared)} of regenerable cache files")
            self._json(200, {"ok": True, "cleared_bytes": cleared, "cleared_display": format_bytes(cleared)})
            return
        if route == "/api/settings":
            self._render_settings_action()
            return
        if route == "/api/settings/open-folder":
            if not OUTPUT_ROOT.is_dir():
                self._json(400, {"error": f"Output folder is unavailable: {OUTPUT_ROOT}. Choose an available path in Settings."})
                return
            try:
                os.startfile(str(OUTPUT_ROOT))
                self._json(200, {"ok": True, "output_dir": str(OUTPUT_ROOT)})
            except (AttributeError, OSError) as exc:
                self._json(500, {"error": f"Could not open output folder {OUTPUT_ROOT}: {exc}"})
            return
        if route == "/api/ai/test":
            self._test_ai_connection()
            return
        if route == "/api/ai/plan":
            self._ai_plan()
            return
        if route in {"/api/ai/settings", "/api/ai/open-folder", "/api/ai/clear-cache"}:
            self._ai_action(route)
            return
        if route == "/api/shutdown":
            self._json(200, {"ok": True})
            if SERVER:
                threading.Thread(target=SERVER.shutdown, daemon=True).start()
            return
        if route == "/api/youtube/improve":
            self._improve_youtube_copy()
            return
        if route == "/api/youtube/schedule":
            self._schedule_youtube()
            return
        if route == "/api/youtube/refresh-titles":
            self._start_title_refresh()
            return
        if route == "/api/jobs":
            self._start_job()
            return
        match = re.fullmatch(
            r"/api/jobs/([0-9a-f]{32})/(cancel|retry|resume|continue-local|open-folder|upload-metadata|edit-clip|render-candidate|chapter-captions)", route
        )
        if not match:
            self._json(404, {"error": "Not found."})
            return
        job_id, action = match.groups()
        _restore_history_job(job_id)
        with LOCK:
            job = JOBS.get(job_id)
        if not job:
            self._json(404, {"error": "Job not found."})
            return
        if action == "cancel":
            if job["status"] in {"complete", "failed", "cancelled"}:
                self._json(409, {"error": "This job has already finished."})
                return
            job["cancel_event"].set()
            job["status"] = "cancel_requested"
            self._json(202, {"ok": True})
        elif action == "upload-metadata":
            self._save_upload_metadata(job)
        elif action == "edit-clip":
            self._edit_clip_timing(job)
        elif action == "chapter-captions":
            self._start_chapter_captions(job)
        elif action == "render-candidate":
            self._render_candidate(job)
        elif action == "retry":
            self._create_job(job["options"])
        elif action == "resume":
            self._resume_job(job)
        elif action == "continue-local":
            options = dict(job["options"])
            options["provider"] = "ollama"
            options["machine"] = "runpod"
            options["endpoint"] = "runpod-ollama"
            options["model"] = selected_text_model(OLLAMA_MODEL)
            self._create_job(options)
        else:
            folder = job.get("output_folder")
            if not folder or not Path(folder).resolve().is_relative_to(_output_root_for_job(job)):
                self._json(404, {"error": "This job has no output folder yet."})
                return
            try:
                os.startfile(folder)
                self._json(200, {"ok": True})
            except (AttributeError, OSError):
                self._json(500, {"error": "Could not open the output folder."})

    def _ai_action(self, route: str) -> None:
        try:
            body = self._read_json()
        except (ValueError, json.JSONDecodeError) as exc:
            self._json(400, {"error": str(exc)})
            return

        if route == "/api/ai/settings":
            status = _ollama_status()
            if not status["reachable"]:
                self._json(503, {"error": status["message"]})
                return
            text_model = str(body.get("text_model", "")).strip()
            vision_model = str(body.get("vision_model", "")).strip()
            if text_model not in status["models"]:
                self._json(400, {"error": "Choose an installed Ollama text model."})
                return
            vision_models = {item["name"] for item in status["model_inventory"] if item.get("vision")}
            if vision_model and vision_model not in vision_models:
                self._json(400, {"error": "Choose an installed vision-language model, or select None."})
                return
            save_selected_models(text_model, vision_model)
            append_ai_log(time.strftime("%Y-%m-%d %H:%M:%S"), "ai-settings", "Updated selected Ollama text and vision models")
            self._json(200, {"ok": True, "ai": _ai_overview()})
            return

        if route == "/api/ai/open-folder":
            section = str(body.get("section", "root"))
            directories = {
                "root": AI_ROOT,
                "models": OLLAMA_MODELS_DIR,
                "cache": AI_ROOT / "Cache",
                "config": AI_CONFIG_DIR,
                "logs": AI_LOGS_DIR,
                "temp": AI_TEMP_DIR,
            }
            target = directories.get(section)
            if target is None or not target.resolve().is_relative_to(AI_ROOT.resolve()):
                self._json(400, {"error": "Choose a Clipper AI folder."})
                return
            try:
                os.startfile(str(target))
                self._json(200, {"ok": True})
            except (AttributeError, OSError) as exc:
                self._json(500, {"error": f"Could not open the AI folder: {exc}"})

    def _render_settings_action(self) -> None:
        global OUTPUT_ROOT, RENDER_SETTINGS
        try:
            body = self._read_json()
            output_root = _absolute_output_path(body.get("output_dir", OUTPUT_ROOT))
            if output_root.exists() and not output_root.is_dir():
                raise ValueError("The output path points to a file. Choose a folder instead.")
            try:
                output_root.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ValueError(f"Output folder is unavailable: {output_root}. Choose an available folder. {exc}") from exc

            position = str(body.get("caption_position", RENDER_SETTINGS["caption_position"]))
            if position not in {"bottom", "center"}:
                raise ValueError("Caption placement must be Bottom Center or Center.")
            framing = str(body.get("framing", RENDER_SETTINGS["framing"]))
            if framing not in {"auto", "left", "center", "right", "full_blur"}:
                raise ValueError("Choose Automatic subject tracking, Left, Center, Right, or Full frame with blurred background.")
            family = str(body.get("caption_font_family", RENDER_SETTINGS["caption_font_family"]))
            if family not in CAPTION_FONT_CHOICES or not find_caption_font_file(family):
                raise ValueError(f"{family} is not installed on the rendering server. Choose an available font.")
            style = str(body.get("caption_font_style", RENDER_SETTINGS["caption_font_style"]))
            if style not in CAPTION_FONT_STYLES:
                raise ValueError("Choose Regular, Bold, Italic, or Bold Italic caption text.")
            highlight_color = str(body.get("caption_highlight_color", RENDER_SETTINGS["caption_highlight_color"]))
            if highlight_color not in {"yellow", "red"}:
                raise ValueError("Choose yellow or red for the spoken-word highlight.")
            def bounded_int(name, default, low, high):
                value = int(body.get(name, RENDER_SETTINGS[name]))
                if not low <= value <= high:
                    raise ValueError(f"{name.replace('_', ' ').capitalize()} must be between {low} and {high}.")
                return value

            branding_body = {key: body.get(key, RENDER_SETTINGS.get(key)) for key in BRANDING_SETTING_KEYS}
            branding = normalize_branding_settings(branding_body)
            _require_title_font(branding)
            assets = discover_branding_assets()
            for kind, version_key in (
                ("top_logo", "branding_top_logo_version"),
                ("bottom_follow", "branding_bottom_follow_version"),
            ):
                choice = str(branding[version_key]).strip().casefold()
                if choice in {"", "random", "auto"}:
                    continue
                labels = {f"v{item['version']}" for item in assets[kind]}
                names = {item["filename"].casefold() for item in assets[kind]}
                if choice not in labels and choice not in names:
                    raise ValueError(f"Choose Random or an available {kind.replace('_', ' ')} version.")

            updated = {
                "output_dir": str(output_root), "framing": framing,
                "caption_position": position, "caption_highlight_color": highlight_color,
                "caption_font_size": bounded_int("caption_font_size", 50, 28, 84),
                "caption_font_family": family, "caption_font_style": style,
                "caption_outline": bounded_int("caption_outline", 1, 1, 8),
                "caption_shadow": bounded_int("caption_shadow", 2, 0, 6),
                "caption_margin": bounded_int("caption_margin", 23, 8, 48),
                "caption_preset": _caption_preset(body.get("caption_preset", RENDER_SETTINGS.get("caption_preset"))),
                "captions": bool(body.get("captions", RENDER_SETTINGS["captions"])),
                **branding,
            }
            _save_render_settings(updated)
            RENDER_SETTINGS = updated
            OUTPUT_ROOT = output_root
            self._json(200, {
                "ok": True, "settings": dict(RENDER_SETTINGS), "output_dir": str(OUTPUT_ROOT),
                "output_available": True, "available_fonts": available_caption_fonts(),
                "title_fonts": _title_font_choices(),
                "branding_assets": assets, "branding_combinations": branding_combinations(),
            })
            return
        except (ValueError, TypeError, OSError, json.JSONDecodeError) as exc:
            self._json(400, {"error": str(exc)[:500]})
            return

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _youtube_connect(self) -> None:
        redirect_uri = f"http://127.0.0.1:{PORT}/api/youtube/oauth/callback"
        account_id = (parse_qs(urlparse(self.path).query).get("account") or [""])[0]
        try:
            target = authorization_url(redirect_uri, account_id)
        except RuntimeError as exc:
            self._json(400, {"error": str(exc)})
            return
        self._redirect(target)

    def _youtube_oauth_callback(self) -> None:
        query = parse_qs(urlparse(self.path).query)
        state = (query.get("state") or [""])[0]
        code = (query.get("code") or [""])[0]
        if (query.get("error") or [""])[0] or not consume_oauth_state(state) or not code:
            self._redirect("/?youtube=denied")
            return
        try:
            exchange_authorization_code(code, f"http://127.0.0.1:{PORT}/api/youtube/oauth/callback")
        except RuntimeError:
            self._redirect("/?youtube=denied")
            return
        self._redirect("/?youtube=connected")

    def _youtube_copy_model(self, models: list[str]) -> str:
        inventory = [{"name": name, "vision": "vl" in name.casefold() or "vision" in name.casefold()} for name in models]
        return route_models(inventory, "automatic")["copy_model"]

    def _youtube_transcript(self, clip: dict, segments=None) -> str:
        from .youtube_chapters import CAPTION_MISSING_NOTE, chapter_spoken_lines

        parts = []
        for line in chapter_spoken_lines(segments or [], clip.get("start_time") or 0, clip.get("end_time") or 0):
            if line not in parts:
                parts.append(line)
        for item in clip.get("source_evidence") or clip.get("evidence") or []:
            if isinstance(item, dict):
                text = str(item.get("text") or item.get("quote") or "").strip()
            else:
                text = str(item or "").strip()
            if text and text not in parts:
                parts.append(text)
        for key in ("hook", "hook_sentence", "description", "main_event", "payoff"):
            text = " ".join(str(clip.get(key) or "").split())
            if not text or text == CAPTION_MISSING_NOTE or text in parts:
                continue
            parts.append(text)
        return "\n".join(parts)[:2500]

    def _improve_youtube_copy(self) -> None:
        if not _latest_complete_job():
            self._json(404, {"error": "Finish a clip job before improving YouTube details."})
            return
        try:
            body = self._read_json()
            job_id = str(body.get("job_id") or "").strip()
            job = _complete_job_by_id(job_id) if job_id else _latest_complete_job()
            if not job:
                raise ValueError("That clip is no longer in a finished job.")
            index = int(body.get("index", -1))
            shorts = (job.get("result") or {}).get("shorts", [])
            if index < 0 or index >= len(shorts):
                raise ValueError("That clip is no longer in this job.")
            clip = shorts[index]
            metadata = dict(clip.get("upload_metadata") or {})
            if _clip_is_on_youtube(clip):
                raise ValueError("This clip is already on YouTube and stays as it was sent.")
            current_title = " ".join(str(body.get("title") or metadata.get("title") or clip.get("title") or "").split())
            current_description = str(body.get("description") or metadata.get("description") or "").strip()
        except (ValueError, TypeError) as exc:
            self._json(400, {"error": str(exc)[:300]})
            return
        machine_id = "desktop" if local_standalone_mode() else "runpod"
        spec = resolve_machine(machine_id)
        copy_prompt = youtube_copy_prompt({
            "title": current_title,
            "description": current_description,
            "youtube_format": metadata.get("youtube_format") or "short",
            "duration": clip.get("video_info", {}).get("duration") or "",
            "transcript": self._youtube_transcript(clip, (job.get("result") or {}).get("transcript", {}).get("segments", [])),
        })
        job_options = job.get("options") or {}
        grok_copy = str(job_options.get("copy_model") or "").strip() if job_options.get("provider") == "xai" else ""
        try:
            from .local.llm import call_local_llm

            if grok_copy:
                raw = call_local_llm(copy_prompt, model=grok_copy, provider="xai")
            else:
                if spec.get("available") is False:
                    self._json(400, {"error": spec.get("unavailable_reason") or "The AI machine is offline."})
                    return
                status = _ollama_status(machine_id)
                if not status.get("reachable") or not status.get("models"):
                    self._json(400, {"error": status.get("message") or "Local AI is not available."})
                    return
                model = self._youtube_copy_model(list(status.get("models") or []))
                raw = call_local_llm(
                    copy_prompt,
                    model=model,
                    provider="ollama",
                    base_url=spec["base_url"],
                )
            improved = parse_youtube_copy(raw, (metadata.get("youtube_format") or "short") == "short")
        except (RuntimeError, ValueError, TypeError) as exc:
            self._json(500, {"error": _redact_secrets(str(exc))[:300]})
            return
        tags = improved["tags"]
        metadata.update({
            "title": improved["title"],
            "description": improved["description"],
            "tags": tags,
            "hashtags": [f"#{word.replace(' ', '')}" for word in tags[:8]],
        })
        clip["upload_metadata"] = metadata
        clip["title"] = improved["title"]
        clip["hook_title"] = improved["title"]
        try:
            _persist_upload_package(job)
        except (OSError, ValueError):
            pass
        self._json(200, {"index": index, "model": model, **improved})

    def _schedule_youtube(self) -> None:
        job = _latest_complete_job()
        if not job:
            self._json(404, {"error": "Finish a clip job before scheduling YouTube uploads."})
            return
        status = connection_status()
        if not status["connected"]:
            self._json(400, {"error": "Add the missing YouTube values to .env: " + ", ".join(status["missing"])})
            return
        try:
            body = self._read_json(256 * 1024)
            updates = body.get("clips")
            if not isinstance(updates, list) or not updates:
                raise ValueError("Choose at least one clip to schedule.")
            now = datetime.now().astimezone()
            scheduled = []
            touched = []
            for update in updates:
                if not isinstance(update, dict):
                    raise ValueError("Clip details are missing.")
                job_id = str(update.get("job_id") or "").strip()
                job = _complete_job_by_id(job_id) if job_id else _latest_complete_job()
                if job is None:
                    raise ValueError("One of the clips is no longer in a finished job.")
                if job not in touched:
                    touched.append(job)
                shorts = (job.get("result") or {}).get("shorts", [])
                index = int(update.get("index", -1))
                if index < 0 or index >= len(shorts):
                    raise ValueError("One of the clips is no longer in this job.")
                clip = shorts[index]
                metadata = dict(clip.get("upload_metadata") or {})
                known = match_upload(
                    source=(job.get("options") or {}).get("url") or "",
                    start=clip.get("start_time"),
                    end=clip.get("end_time"),
                    file_path=clip.get("clip_url") or "",
                )
                if _clip_is_on_youtube(clip) or known:
                    if known and not metadata.get("youtube_video_id"):
                        metadata["youtube_video_id"] = known.get("youtube_video_id") or ""
                        if known.get("publish_at") and not metadata.get("publish_at"):
                            metadata["publish_at"] = known["publish_at"]
                    metadata["youtube_status"] = "scheduled"
                    metadata["youtube_error"] = ""
                    clip["upload_metadata"] = metadata
                    continue
                title = _format_hook_title(update.get("title") or "") or " ".join(str(update.get("title") or "").split())
                description = str(update.get("description") or "").strip()
                raw_tags = update.get("tags")
                if isinstance(raw_tags, str):
                    raw_tags = [part for part in re.split(r"[,#]+", raw_tags) if part.strip()]
                tags = []
                for tag in raw_tags or []:
                    word = " ".join(str(tag).lstrip("#").split())[:30]
                    if word and word.casefold() not in {item.casefold() for item in tags}:
                        tags.append(word)
                when = datetime.fromisoformat(str(update.get("publish_at") or ""))
                if when.tzinfo is None:
                    when = when.replace(tzinfo=now.tzinfo)
                if not title or len(title) > 100:
                    raise ValueError(f"Clip {index + 1} title must be 1-100 characters.")
                if not description or len(description) > 5000:
                    raise ValueError(f"Clip {index + 1} description must be 1-5000 characters.")
                if when <= now + timedelta(minutes=2):
                    saved = metadata.get("publish_at") or ""
                    saved_when = None
                    try:
                        saved_when = datetime.fromisoformat(str(saved))
                        if saved_when.tzinfo is None:
                            saved_when = saved_when.replace(tzinfo=now.tzinfo)
                    except ValueError:
                        saved_when = None
                    if not (saved_when and saved_when > now + timedelta(minutes=2)):
                        repair_stale_publish_times([
                            clip_item.setdefault("upload_metadata", {})
                            for clip_item in shorts
                        ], now)
                        saved_when = None
                        try:
                            saved_when = datetime.fromisoformat(str(metadata.get("publish_at") or ""))
                            if saved_when and saved_when.tzinfo is None:
                                saved_when = saved_when.replace(tzinfo=now.tzinfo)
                        except ValueError:
                            saved_when = None
                    if not saved_when or saved_when <= now + timedelta(minutes=2):
                        raise ValueError(f"Clip {index + 1} must publish at least a few minutes from now.")
                    when = saved_when
                account_id = str(update.get("account_id") or "").strip()
                metadata.update({
                    "title": title,
                    "description": description,
                    "youtube_account_id": account_id,
                    "tags": tags[:15],
                    "hashtags": [f"#{word.replace(' ', '')}" for word in tags[:8]],
                    "publish_at": when.isoformat(timespec="seconds"),
                    "publish_at_utc": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "category_id": "20",
                    "category_label": "Gaming",
                    "privacy_status": "private",
                    "made_for_kids": False,
                    "youtube_status": "uploading",
                    "youtube_error": "",
                })
                clip["upload_metadata"] = metadata
                clip["title"] = title
                clip["hook_title"] = title
                scheduled.append((job, clip, metadata))
        except (ValueError, TypeError) as exc:
            self._json(400, {"error": str(exc)[:300]})
            return
        def persist_touched() -> None:
            for item in touched:
                try:
                    _persist_upload_package(item)
                    _persist_history_safely(item)
                except (OSError, ValueError, TypeError):
                    pass
        if not scheduled:
            persist_touched()
            self._json(200, _youtube_queue())
            return
        for job, clip, metadata in scheduled:
            source = (job.get("options") or {}).get("url") or ""
            try:
                video_id = upload_scheduled_video(Path(clip["clip_url"]), metadata, str(metadata.get("youtube_account_id") or ""))
                metadata["youtube_video_id"] = video_id
                metadata["youtube_status"] = "scheduled"
                metadata["youtube_error"] = ""
                remember_upload(
                    source=source,
                    start=clip.get("start_time"),
                    end=clip.get("end_time"),
                    file_path=clip.get("clip_url") or "",
                    video_id=video_id,
                    title=metadata.get("title") or "",
                    publish_at=metadata.get("publish_at") or "",
                )
            except Exception as exc:
                metadata["youtube_status"] = "error"
                metadata["youtube_error"] = _redact_secrets(str(exc))[:300]
            clip["upload_metadata"] = metadata
        persist_touched()
        self._json(200, _youtube_queue())

    def _save_upload_metadata(self, job: dict):
        if job.get("status") != "complete":
            self._json(409, {"error": "Upload details can be edited after the clips finish."})
            return
        try:
            body = self._read_json()
            updates = body.get("clips")
            shorts = (job.get("result") or {}).get("shorts", [])
            if not isinstance(updates, list) or len(updates) != len(shorts):
                raise ValueError("Save all clip details together so the upload package stays complete.")
            cleaned = []
            for index, update in enumerate(updates):
                if not isinstance(update, dict) or int(update.get("index", -1)) != index:
                    raise ValueError("Clip details are missing or out of order.")
                previous = shorts[index].get("upload_metadata") or {}
                if _clip_is_on_youtube(shorts[index]):
                    cleaned.append(dict(previous))
                    continue
                title = str(update.get("title") or "").strip()
                description = str(update.get("description") or "").strip()
                hashtags = update.get("hashtags")
                if not title or len(title) > 100:
                    raise ValueError(f"Clip {index + 1} title must be 1-100 characters.")
                if len(description) > 5000:
                    raise ValueError(f"Clip {index + 1} description must be under 5,000 characters.")
                if not isinstance(hashtags, list) or len(hashtags) > 10:
                    raise ValueError(f"Clip {index + 1} can have up to 10 hashtags.")
                tag_pattern = re.compile(r"^#[A-Za-z0-9_]{2,32}$")
                hashtags = ["#" + tag.lstrip("#") for tag in hashtags if isinstance(tag, str)]
                if any(not tag_pattern.fullmatch(tag) for tag in hashtags):
                    raise ValueError(f"Clip {index + 1} has an invalid hashtag.")
                if "thumbnail_hooks" in update:
                    hooks = update.get("thumbnail_hooks")
                    selected = int(update.get("selected_thumbnail_hook", 0))
                    if not isinstance(hooks, list) or len(hooks) != 3:
                        raise ValueError(f"Clip {index + 1} needs exactly three thumbnail hook options.")
                    hooks = [" ".join(str(hook or "").split()).strip() for hook in hooks]
                    if any(not hook or len(hook) > 60 for hook in hooks):
                        raise ValueError(f"Each thumbnail hook for clip {index + 1} must be 1-60 characters.")
                    if not 0 <= selected < 3:
                        raise ValueError(f"Choose one of the three thumbnail hooks for clip {index + 1}.")
                else:
                    hooks = list(previous.get("thumbnail_hooks") or [])
                    selected = int(previous.get("selected_thumbnail_hook") or 0)
                cleaned.append({
                    "title": title,
                    "description": description,
                    "hashtags": list(dict.fromkeys(hashtags)),
                    "thumbnail_hooks": hooks,
                    "selected_thumbnail_hook": selected,
                    "accepted": bool(update.get("accepted", True)),
                })
            with LOCK:
                for clip, metadata in zip(shorts, cleaned):
                    clip["upload_metadata"] = metadata
            package_path = _persist_upload_package(job)
            job.pop("metadata_error", None)
            _persist_history_safely(job)
            self._json(200, {"ok": True, "upload_package": str(package_path)})
        except (ValueError, TypeError, OSError, json.JSONDecodeError) as exc:
            self._json(400, {"error": str(exc)[:500]})

    def _start_chapter_captions(self, job: dict):
        if job.get("status") != "complete":
            self._json(409, {"error": "Spoken captions can be added after the chapter shorts finish."})
            return
        if (job.get("options") or {}).get("clip_source") != "youtube_chapters":
            self._json(400, {"error": "Spoken captions are added for YouTube chapter shorts."})
            return
        with LOCK:
            if ACTIVE_JOB:
                self._json(409, {"error": "Wait for the running job to finish before adding spoken captions."})
                return
            if (job.get("caption_repair") or {}).get("running"):
                self._json(409, {"error": "Spoken captions are already being added."})
                return
            if TITLE_REFRESH["running"]:
                self._json(409, {"error": "Wait for the title update to finish before adding spoken captions."})
                return
            job["caption_repair"] = {
                "running": True, "progress": 0, "message": "Reading the spoken words", "error": "",
            }
        threading.Thread(target=_chapter_caption_worker, args=(job,), daemon=True).start()
        self._json(202, {"job": _public_job(job)})

    def _edit_clip_timing(self, job: dict):
        if TITLE_REFRESH["running"]:
            self._json(409, {"error": "Wait for the title update to finish before updating one clip."})
            return
        try:
            body = self._read_json()
            index = int(body.get("index", -1))
            shorts = (job.get("result") or {}).get("shorts", [])
            if not 0 <= index < len(shorts):
                raise ValueError("That clip is no longer available.")
            start, end = float(body.get("start")), float(body.get("end"))
            hook_title = _edited_hook_title(body, shorts[index])
            branding_mode = str(body.get("branding_mode", "retain")).strip().lower()
            rerender_one_clip(job, index, start=start, end=end, hook_title=hook_title, branding_mode=branding_mode)
            self._json(200, {"job": _public_job(job)})
        except (ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
            self._json(400, {"error": str(exc)[:500]})

    def _start_title_refresh(self) -> None:
        with LOCK:
            if TITLE_REFRESH["running"]:
                self._json(409, {"error": "Titles are already being updated."})
                return
            if ACTIVE_JOB:
                self._json(409, {"error": "Wait for the running job to finish before updating titles."})
                return
            if any((item.get("caption_repair") or {}).get("running") for item in JOBS.values()):
                self._json(409, {"error": "Wait for spoken captions to finish before updating titles."})
                return
            TITLE_REFRESH["running"] = True
            TITLE_REFRESH["message"] = "Preparing titles"
        try:
            body = self._read_json()
        except Exception:
            body = {}
        overrides = body.get("clips") if isinstance(body, dict) else None
        targets = _title_refresh_targets(overrides if isinstance(overrides, list) else None)
        if not targets:
            _set_title_refresh(running=False, progress=0, message="", total=0)
            self._json(400, {"error": "Every remaining clip is already on YouTube."})
            return
        _set_title_refresh(running=True, progress=0, message=f"Title 1 of {len(targets)}", done=0, total=len(targets))
        threading.Thread(target=_title_refresh_worker, args=(targets,), name="clipper-title-refresh", daemon=True).start()
        self._json(202, {"title_refresh": _title_refresh_state()})

    def _render_candidate(self, job: dict):
        created = []
        appended_clip = None
        try:
            if job.get("status") != "complete":
                raise ValueError("Alternative moments can be rendered after the current job finishes.")
            body = self._read_json()
            candidate_index = int(body.get("candidate_index", -1))
            result = job.get("result") or {}
            candidates = result.get("candidates", [])
            if not 0 <= candidate_index < len(candidates):
                raise ValueError("That alternative moment is no longer available.")
            candidate = candidates[candidate_index]
            source_path = Path(result.get("source_path") or "").resolve()
            folder = Path(job.get("output_folder") or "").resolve()
            output_root = _output_root_for_job(job)
            if not source_path.is_file() or not folder.is_relative_to(output_root) or not folder.is_dir():
                raise ValueError("The cached source or this clip's output folder is unavailable.")
            source_duration = float(probe_video(str(source_path)).get("duration") or 0)
            candidate = ensure_minimum_clip_duration(candidate, source_duration)
            if candidate is None:
                raise ValueError("This alternative cannot be rendered as a full 1-minute clip.")
            out_path = folder / f"alternative_{len(result.get('shorts', [])) + 1:02d}_{uuid.uuid4().hex[:6]}.mp4"
            created.append(out_path)
            options = _options_with_current_render_settings(job.get("options"))
            branding = select_clip_branding(_branding_settings_from(options), mode="new")
            crop_clip_local(
                str(source_path), float(candidate["start_time"]), float(candidate["end_time"]),
                options.get("aspect_ratio", "9:16"), str(out_path),
                transcript_segments=(result.get("transcript") or {}).get("segments", []),
                captions=bool(options.get("captions", True)), framing=options.get("framing", "full_blur"),
                caption_position=options.get("caption_position", "bottom"),
                caption_highlight_color=options.get("caption_highlight_color", "yellow"),
                caption_font_size=options.get("caption_font_size", 50),
                caption_font_family=options.get("caption_font_family", "DejaVu Sans"),
                caption_font_style=options.get("caption_font_style", "bold"),
                caption_outline=options.get("caption_outline", 1),
                caption_shadow=options.get("caption_shadow", 2),
                caption_margin=options.get("caption_margin", 23),
                vision_fn=_job_vision_function(options),
                branding_settings=_branding_settings_from(options),
                branding_selection=branding,
                branding_mode="new",
                hook_title=str(candidate.get("hook_title") or candidate.get("title") or ""),
            )
            for suffix in (".srt", ".ass"):
                sidecar = out_path.with_suffix(suffix)
                if sidecar.exists():
                    created.append(sidecar)
            clip = {
                **candidate, "clip_url": str(out_path), "video_info": probe_video(str(out_path)),
                "branding": public_branding_meta(branding),
            }
            if options.get("captions"):
                srt, ass = out_path.with_suffix(".srt"), out_path.with_suffix(".ass")
                clip["captions_path"] = str(srt) if srt.is_file() else None
                clip["styled_captions_path"] = str(ass) if ass.is_file() else None
            clip["upload_metadata"] = build_upload_metadata(
                (result.get("transcript") or {}).get("segments", []), clip, options.get("aspect_ratio", "9:16")
            )
            if upload_enabled() and not _copy_clip_to_r2(job, clip, len(result.get("shorts", [])) + 1):
                job["metadata_error"] = "The alternative clip is saved locally, but its Cloudflare copy could not be uploaded. Check the dashboard log."
            result.setdefault("shorts", []).append(clip)
            appended_clip = clip
            _remember_job_ranges(job, [clip])
            _persist_upload_package(job)
            _persist_history_safely(job)
            self._json(200, {"job": _public_job(job)})
        except (ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
            if appended_clip is not None:
                try:
                    (job.get("result") or {}).get("shorts", []).remove(appended_clip)
                except (ValueError, AttributeError):
                    pass
            for path in created:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            self._json(400, {"error": str(exc)[:500]})

    def _ai_plan(self) -> None:
        try:
            body = self._read_json()
            provider, machine = parse_provider_choice(body.get("provider") or "ollama", body.get("machine"))
            mode = str(body.get("mode") or body.get("ai_mode") or "automatic")
            model = str(body.get("model") or "")
        except (ValueError, json.JSONDecodeError, TypeError) as exc:
            self._json(400, {"error": str(exc)})
            return
        if provider == "xai":
            try:
                plan = _xai_work_plan(mode, model)
            except ValueError as exc:
                self._json(200, {"ok": False, "summary": str(exc)})
                return
            self._json(200, {"ok": True, **plan})
            return
        if provider != "ollama":
            self._json(200, {
                "ok": True,
                "mode": "manual",
                "summary": "This provider uses the model selected above. Local routing stays on this computer.",
            })
            return
        status = _ollama_status(machine)
        if not status["reachable"]:
            self._json(200, {"ok": False, "summary": status["message"], "reachable": False})
            return
        try:
            plan = route_models(status.get("model_inventory") or status.get("models") or [], mode, model)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return
        self._json(200, {"ok": True, "reachable": True, **plan})

    def _test_ai_connection(self):
        try:
            body = self._read_json()
            provider, machine = parse_provider_choice(body.get("provider"), body.get("machine"))
        except (ValueError, json.JSONDecodeError) as exc:
            self._json(400, {"error": str(exc)})
            return
        if provider == "ollama":
            status = _ollama_status(machine)
            self._json(200, {
                "ok": bool(status["reachable"]),
                "message": status["message"],
                "status": status,
            })
            return
        if provider == "xai":
            problem = _key_problem(require_xai_key)
            ready = not problem
            models, error = _xai_catalog(force=True) if ready else ([], "")
            configured_model = XAI_MODEL if XAI_MODEL in models else (models[0] if models else "")
            if problem:
                message = problem
            elif error:
                message = error
            else:
                message = f"Grok key is ready. {len(models)} models."
            self._json(200, {
                "ok": ready and bool(models) and not error,
                "message": message,
                "configured": ready and bool(models) and not error,
                "models": models,
                "configured_model": configured_model,
            })
            return
        ready = _key_configured(require_gemini_key if provider == "gemini" else require_openai_key)
        if provider == "gemini":
            message = "Gemini key is ready." if ready else "Add GEMINI_API_KEY to the project .env file."
        else:
            message = "OpenAI key is ready." if ready else "Add OPENAI_API_KEY to the project .env file."
        self._json(200, {"ok": ready, "message": message, "configured": ready})

    def _start_job(self):
        try:
            body = self._read_json()
            url = validate_youtube_url(str(body.get("url", "")).strip())
            clips = validate_clip_count(body.get("num_clips", 3))
            aspect = body.get("aspect_ratio", "9:16")
            if aspect not in {"9:16", "1:1"}:
                raise ValueError("Choose portrait or square format.")
            quality = str(body.get("quality", "2160"))
            if quality not in {"480", "720", "1080", "1440", "2160"}:
                raise ValueError("Choose 480p, 720p, 1080p, 1440p, or up to 4K source quality.")
            from .youtube_chapters import normalize_clip_source
            clip_source = normalize_clip_source(body.get("clip_source"))
            provider, machine = parse_provider_choice(
                body.get("provider", LLM_PROVIDER or "ollama"), body.get("machine"),
            )
            xai_names = []
            xai_error = ""
            if provider == "ollama":
                spec = resolve_machine(machine)
                default_model = selected_text_model(OLLAMA_MODEL) if spec["id"] == "runpod" else ""
            elif provider == "xai" and clip_source != "youtube_chapters":
                spec = None
                xai_names, xai_error = _xai_catalog(force=False)
                default_model = XAI_MODEL if XAI_MODEL in xai_names else (xai_names[0] if xai_names else "")
            else:
                spec = None
                default_model = "gemini-3.5-flash-lite" if provider == "gemini" else OPENAI_MODEL
            model = str(body.get("model") or default_model).strip()
            if clip_source != "youtube_chapters":
                if provider == "xai" and (xai_error or model not in xai_names):
                    raise ValueError(xai_error or "Choose a Grok model from the list.")
                if provider not in {"ollama", "xai"} and model not in PROVIDER_MODEL_CHOICES[provider]:
                    raise ValueError(f"Choose a supported model for {provider}.")
                if provider == "ollama" and not model:
                    raise ValueError(f"Choose a text model installed on {spec['label']}.")
            ai_mode = str(body.get("ai_mode") or "manual").strip().lower()
            min_clip_seconds = normalize_min_clip_seconds(body.get("min_clip_seconds", MIN_CLIP_SECONDS))
            analysis_depth = str(body.get("analysis_depth", "deep")).lower()
            if analysis_depth not in {"fast", "balanced", "deep"}:
                raise ValueError("Choose Fast, Balanced, or Deep analysis.")
            framing = body.get("framing", RENDER_SETTINGS["framing"])
            if framing not in {"auto", "left", "center", "right", "full_blur"}:
                raise ValueError("Choose automatic tracking, left, center, right, or full frame with blurred background.")
            caption_position = body.get("caption_position", RENDER_SETTINGS["caption_position"])
            if caption_position not in {"bottom", "center"}:
                raise ValueError("Choose Bottom Center or Center caption placement.")
            caption_highlight_color = body.get("caption_highlight_color", "yellow")
            if caption_highlight_color not in {"yellow", "red"}:
                raise ValueError("Choose yellow or red for the spoken-word highlight.")
            font_family = str(body.get("caption_font_family", RENDER_SETTINGS["caption_font_family"]))
            if font_family not in CAPTION_FONT_CHOICES or not find_caption_font_file(font_family):
                raise ValueError(f"The caption font '{font_family}' is unavailable on the rendering server. Choose a font shown in Settings.")
            font_style = str(body.get("caption_font_style", RENDER_SETTINGS["caption_font_style"]))
            if font_style not in CAPTION_FONT_STYLES:
                raise ValueError("Choose a supported caption font style.")
            font_size = int(body.get("caption_font_size", RENDER_SETTINGS["caption_font_size"]))
            outline = int(body.get("caption_outline", RENDER_SETTINGS["caption_outline"]))
            shadow = int(body.get("caption_shadow", RENDER_SETTINGS["caption_shadow"]))
            if not 28 <= font_size <= 84 or not 1 <= outline <= 8 or not 0 <= shadow <= 6:
                raise ValueError("Caption size, outline, or shadow is outside the available range.")
            branding = normalize_branding_settings({
                key: body.get(key, RENDER_SETTINGS.get(key)) for key in BRANDING_SETTING_KEYS
            })
            _require_title_font(branding)
            options = {"url": url, "num_clips": clips, "aspect_ratio": aspect,
                       "quality": quality, "captions": bool(body.get("captions", RENDER_SETTINGS["captions"])),
                       "provider": provider, "model": model, "framing": framing, "caption_position": caption_position,
                       "caption_highlight_color": caption_highlight_color, "analysis_depth": analysis_depth,
                       "ai_mode": ai_mode, "clip_source": clip_source, "min_clip_seconds": min_clip_seconds,
                       "caption_font_size": font_size, "caption_font_family": font_family,
                       "caption_font_style": font_style, "caption_outline": outline, "caption_shadow": shadow,
                       "caption_margin": int(body.get("caption_margin", RENDER_SETTINGS.get("caption_margin", 23))),
                       "caption_preset": _caption_preset(body.get("caption_preset", RENDER_SETTINGS.get("caption_preset"))),
                       "output_dir": str(_absolute_output_path(body.get("output_dir", OUTPUT_ROOT))),
                       **branding}
            if spec is not None:
                options["machine"] = spec["id"]
                options["endpoint"] = spec["endpoint"]
            self._create_job(options)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:
            self._json(400, {"error": str(exc)[:600]})

    def _resume_job(self, job: dict) -> None:
        global ACTIVE_JOB
        try:
            message = prepare_resume(job)
        except ValueError as exc:
            self._json(409, {"error": str(exc)})
            return
        with LOCK:
            if ACTIVE_JOB and ACTIVE_JOB != job.get("id"):
                self._json(409, {"error": "A job is already running. Wait for it to finish or stop it first."})
                return
            if any((item.get("caption_repair") or {}).get("running") for item in JOBS.values()):
                self._json(409, {"error": "Wait for spoken captions to finish before starting another job."})
                return
            if TITLE_REFRESH["running"]:
                self._json(409, {"error": "Wait for the title update to finish before starting another job."})
                return
            job["cancel_event"] = threading.Event()
            job["message"] = message
            job["updated_at"] = time.time()
            ACTIVE_JOB = job["id"]
            threading.Thread(target=_run_job, args=(job,), name=f"clipper-resume-{str(job['id'])[:8]}", daemon=True).start()
        _write_job_recovery(job)
        self._json(202, {"job": _public_job(job)})

    def _create_job(self, options: dict):
        global ACTIVE_JOB
        try:
            options = dict(options)
            output_root = _absolute_output_path(options.get("output_dir", OUTPUT_ROOT))
            output_root.mkdir(parents=True, exist_ok=True)
            options["output_dir"] = str(output_root)
        except (OSError, ValueError) as exc:
            self._json(400, {"error": f"Output folder is unavailable: {options.get('output_dir', OUTPUT_ROOT)}. Change it in Settings. {exc}"})
            return
        provider, machine = parse_provider_choice(options.get("provider", "ollama"), options.get("machine"))
        options["provider"] = provider
        if options.get("clip_source") == "youtube_chapters":
            options["ai_plan"] = "Each YouTube chapter becomes one short. The clip count on this form is not used."
        elif provider == "ollama":
            spec = resolve_machine(machine)
            options["machine"] = spec["id"]
            options["endpoint"] = spec["endpoint"]
            status = _ollama_status(spec["id"])
            if not status["reachable"]:
                self._json(503, {"error": status["message"]})
                return
            try:
                plan = route_models(status.get("model_inventory") or status.get("models") or [], options.get("ai_mode") or "manual", options.get("model") or "")
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
                return
            options["model"] = plan["highlight_model"]
            options["copy_model"] = plan["copy_model"]
            options["vision_model"] = plan["vision_model"]
            options["ai_mode"] = plan["mode"]
            options["ai_plan"] = plan["summary"]
            if options.get("model") not in status["models"]:
                self._json(503, {"error": f"{options.get('model')} is not installed on {status['label']}."})
                return
        elif provider == "gemini" and not _key_configured(require_gemini_key):
            self._json(503, {"error": "Add GEMINI_API_KEY to the project .env file."})
            return
        elif provider == "openai" and not _key_configured(require_openai_key):
            self._json(503, {"error": "Add OPENAI_API_KEY to the project .env file."})
            return
        elif provider == "xai":
            problem = _key_problem(require_xai_key)
            if problem:
                self._json(503, {"error": problem})
                return
            try:
                plan = _xai_work_plan(options.get("ai_mode") or "automatic", options.get("model") or "")
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
                return
            options["model"] = plan["highlight_model"]
            options["copy_model"] = plan["copy_model"]
            options["vision_model"] = plan.get("vision_model") or ""
            options["ai_mode"] = plan["mode"]
            options["ai_plan"] = plan["summary"]
        with LOCK:
            if ACTIVE_JOB:
                self._json(409, {"error": "A job is already running. Wait for it to finish or stop it first."})
                return
            if any((item.get("caption_repair") or {}).get("running") for item in JOBS.values()):
                self._json(409, {"error": "Wait for spoken captions to finish before starting another job."})
                return
            if TITLE_REFRESH["running"]:
                self._json(409, {"error": "Wait for the title update to finish before starting another job."})
                return
            job_id = uuid.uuid4().hex
            job = {"id": job_id, "options": options, "status": "queued", "stage": "queued",
                   "progress": None, "overall_progress": 0, "message": "Waiting to start", "started_at": time.time(),
                   "updated_at": time.time(), "logs": [], "error": None,
                   "result": None, "output_folder": None, "analysis": {}, "cancel_event": threading.Event()}
            JOBS[job_id] = job
            ACTIVE_JOB = job_id
            threading.Thread(target=_run_job, args=(job,), name=f"clipper-{job_id[:8]}", daemon=True).start()
        self._json(202, {"job": _public_job(job)})


def main() -> int:
    global SERVER
    recover_unfinished_job()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout = _BestEffortTextStream(sys.stdout)
    sys.stderr = _BestEffortTextStream(sys.stderr)
    try:
        SERVER = ThreadingHTTPServer((HOST, PORT), DashboardHandler)
    except OSError as exc:
        print(f"Dashboard could not start on {HOST}:{PORT}: {exc}", flush=True)
        return 1
    SERVER.daemon_threads = True
    try:
        OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"Output folder is unavailable: {OUTPUT_ROOT}. Change it in Settings. {exc}", flush=True)
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    pid_file = STATE_ROOT / "dashboard.pid"
    pid_file.write_text(str(os.getpid()), encoding="utf-8")
    threading.Thread(target=lambda: webbrowser.open(f"http://{HOST}:{PORT}"), daemon=True).start()
    print(f"RiSoCa AI Clipper dashboard: http://{HOST}:{PORT}", flush=True)
    try:
        SERVER.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        SERVER.server_close()
        pid_file.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
