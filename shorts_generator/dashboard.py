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
from .upload_metadata import HASHTAG_LIMIT, build_upload_metadata, hashtags_in_text
from .youtube_schedule import (
    align_lineup_to_now, account_ids, apply_channel_fields, assign_hourly_schedule, authorization_url, channel_has_upload, channel_view, clip_sent_on_any_channel, connection_status, consume_oauth_state, disconnect_account, ensure_channel_record, refresh_channel_profile, upload_limit_error, upload_lineup, video_processing_status, youtube_watch_url,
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










def _save_render_settings(settings: dict) -> None:
    AI_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    temporary = RENDER_SETTINGS_PATH.with_name(RENDER_SETTINGS_PATH.name + ".tmp")
    temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(RENDER_SETTINGS_PATH)








































TITLE_REFRESH = {"running": False, "progress": 0, "message": "", "error": "", "done": 0, "total": 0}
COPY_IMPROVE = {"running": False, "progress": 0, "message": "", "error": "", "done": 0, "total": 0, "job_id": ""}


































from .dashboard_http import HttpMixin
from .dashboard_jobs import (
    _recovery_record, _write_job_recovery, recover_unfinished_job, prepare_resume, _record_ai_trace, _event, _clip_records, _upload_package, _output_root_for_job, _inside_saved_clips, _history_entry_has_clips, _known_output_root, _persist_upload_package, _read_history_index, _import_legacy_output_history, _remember_job_ranges, _persist_history_job, _restore_history_job, _persist_history_safely, _apply_upload_ledger, _public_job, _run_job,
)
from .dashboard_render import (
    _set_caption_repair, _clip_filename, _publish_rendered_clip, _remove_replaced_clip_files, _finished_spoken_file, rerender_chapter_spoken_captions, _chapter_caption_worker, _edit_clip_floor, _edited_hook_title, _title_refresh_state, _set_title_refresh, _clip_is_on_youtube, _clip_needs_title_refresh, _saved_clip_title, _clip_title_highlight, rerender_one_clip, _title_refresh_targets, _title_refresh_worker,
)
from .dashboard_youtube import (
    YouTubeMixin, _youtube_tags_from_title, _latest_complete_job, _complete_job_by_id, _jobs_for_upload_lineup, _youtube_lineup_rows, _uploaded_youtube_clips, _youtube_accounts_page, _youtube_queue, _copy_improve_worker,
)

class DashboardHandler(YouTubeMixin, HttpMixin, BaseHTTPRequestHandler):
    server_version = "RiSoCaClipper/1.0"







    def _serve_web_file(self, route: str) -> None:
        root = (Path(__file__).resolve().parent / "web").resolve()
        relative = unquote(route[len("/web/"):]).lstrip("/")
        path = (root / relative).resolve()
        if not relative or not path.is_file() or not path.is_relative_to(root):
            self._json(404, {"error": "Not found."})
            return
        content_type = {
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".html": "text/html; charset=utf-8",
        }.get(path.suffix.lower(), "application/octet-stream")
        self._send(200, path.read_bytes(), content_type)

    def _serve_channel_image(self) -> None:
        account_id = (parse_qs(urlparse(self.path).query).get("account") or [""])[0]
        accounts = connection_status().get("accounts") or []
        match = next((item for item in accounts if item.get("id") == account_id), None)
        image_url = str((match or {}).get("channel_thumbnail") or "")
        if not image_url.startswith("https://"):
            self._json(404, {"error": "This account has no channel picture yet."})
            return
        import requests
        try:
            response = requests.get(image_url, timeout=20, allow_redirects=False)
        except Exception:
            self._json(404, {"error": "The channel picture is unavailable."})
            return
        content_type = response.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
        if response.status_code != 200 or not content_type.startswith("image/"):
            self._json(404, {"error": "The channel picture is unavailable."})
            return
        self._send(200, response.content, content_type)

    def _disconnect_youtube(self) -> None:
        try:
            body = self._read_json()
            account_id = str(body.get("account") or "").strip()
            if not account_id:
                raise ValueError("Choose the YouTube account to disconnect.")
            self._json(200, disconnect_account(account_id))
        except (RuntimeError, ValueError, TypeError) as exc:
            self._json(400, {"error": str(exc)[:300]})

    def do_GET(self):
        if not self._allowed_local_request():
            return
        route = urlparse(self.path).path
        if route == "/" or route.strip("/").casefold() in {"create", "jobs", "library", "youtube", "uploads", "connect", "ai", "settings"}:
            page = Path(__file__).with_name("web").joinpath("dashboard.html")
            self._send(200, page.read_bytes(), "text/html; charset=utf-8")
            return
        if route.startswith("/web/"):
            self._serve_web_file(route)
            return
        if route == "/api/youtube/uploads":
            account_id = (parse_qs(urlparse(self.path).query).get("account") or [""])[0]
            self._json(200, _uploaded_youtube_clips(account_id))
            return
        if route == "/api/youtube/accounts":
            self._json(200, _youtube_accounts_page())
            return
        if route == "/api/youtube/channel-image":
            self._serve_channel_image()
            return
        if route == "/api/youtube":
            account_id = (parse_qs(urlparse(self.path).query).get("account") or [""])[0]
            self._json(200, _youtube_queue(account_id))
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
                            "title_refresh": dict(TITLE_REFRESH), "copy_improve": dict(COPY_IMPROVE)}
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
                if _inside_saved_clips(folder, need_dir=True) and record.is_file() and _history_entry_has_clips(item):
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
        if route == "/api/youtube/disconnect":
            self._disconnect_youtube()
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
        if route == "/api/library/improve-titles":
            self._start_copy_improve()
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
                if not title or len(title) > 100:
                    raise ValueError(f"Clip {index + 1} title must be 1-100 characters.")
                if len(description) > 5000:
                    raise ValueError(f"Clip {index + 1} description must be under 5,000 characters.")
                hashtags = None
                if "hashtags" in update:
                    hashtags = update.get("hashtags")
                    if not isinstance(hashtags, list) or len(hashtags) > HASHTAG_LIMIT:
                        raise ValueError(f"Clip {index + 1} can have up to {HASHTAG_LIMIT} hashtags.")
                    tag_pattern = re.compile(r"^#[A-Za-z0-9_]{2,32}$")
                    hashtags = ["#" + tag.lstrip("#") for tag in hashtags if isinstance(tag, str)]
                    if any(not tag_pattern.fullmatch(tag) for tag in hashtags):
                        raise ValueError(f"Clip {index + 1} has an invalid hashtag.")
                    hashtags = list({tag.casefold(): tag for tag in hashtags}.values())
                tags = None
                if "tags" in update:
                    raw_tags = update.get("tags")
                    if isinstance(raw_tags, str):
                        raw_tags = [part.strip() for part in raw_tags.split(",") if part.strip()]
                    if not isinstance(raw_tags, list):
                        raise ValueError(f"Clip {index + 1} tags must be a list.")
                    tags = []
                    for tag in raw_tags:
                        word = " ".join(str(tag).lstrip("#").split())[:30]
                        if word and word.casefold() not in {item.casefold() for item in tags}:
                            tags.append(word)
                        if len(tags) >= 15:
                            break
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
                metadata = dict(previous)
                metadata.update({
                    "title": title,
                    "description": description,
                    "thumbnail_hooks": hooks,
                    "selected_thumbnail_hook": selected,
                    "accepted": bool(update.get("accepted", True)),
                })
                if hashtags is not None:
                    metadata["hashtags"] = list(dict.fromkeys(hashtags))
                if tags is not None:
                    metadata["tags"] = tags
                cleaned.append(metadata)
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
