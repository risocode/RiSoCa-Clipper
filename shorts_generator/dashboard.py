"""Loopback-only browser dashboard for the local clipping pipeline."""
from __future__ import annotations

import json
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests

from .config import (
    CLIP_OUTPUT_DIR, GEMINI_API_KEY, GEMINI_MODEL, LLM_PROVIDER, LOCAL_OUTPUT_DIR,
    OLLAMA_BASE_URL, OLLAMA_HTTP_HEADERS, OLLAMA_MODEL, OLLAMA_VISION_MODEL, OPENAI_API_KEY, OPENAI_MODEL,
    require_gemini_key, require_openai_key, resolve_clip_output_dir,
)
from .ai_resources import (
    AI_CONFIG_DIR, AI_LOGS_DIR, AI_ROOT, AI_TEMP_DIR, PROJECT_ROOT, CACHE_PROCESSING,
    CACHE_TRANSCRIPTION, CACHE_VISION, CACHE_WHISPER, OLLAMA_EXECUTABLE,
    OLLAMA_MODELS_DIR, append_ai_log, directory_bytes, format_bytes,
    read_ai_logs, read_ai_settings, save_model_inventory, save_selected_models,
    selected_text_model, selected_vision_model,
)
from .pipeline import generate_shorts
from .highlights import MIN_CLIP_SECONDS, ensure_minimum_clip_duration, validate_clip_count
from .branding import (
    DEFAULT_BRANDING_SETTINGS, branding_combinations, discover_branding_assets,
    normalize_branding_settings, public_branding_meta,
    resolve_asset_file, select_clip_branding,
)
from .local.clipper import (
    CAPTION_FONT_CHOICES, CAPTION_FONT_STYLES, available_caption_fonts,
    crop_clip_local, find_caption_font_file, probe_video,
)
from .upload_metadata import build_upload_metadata
from .r2_storage import presigned_download_url, upload_clip, upload_enabled
from .url_validation import validate_youtube_url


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
DEFAULT_RENDER_SETTINGS = {
    "output_dir": str(Path(CLIP_OUTPUT_DIR).resolve()),
    "framing": "full_blur", "caption_position": "bottom", "caption_highlight_color": "yellow",
    "caption_font_size": 50, "caption_font_family": "DejaVu Sans", "caption_font_style": "bold",
    "caption_outline": 1, "caption_shadow": 2, "caption_margin": 23, "captions": True,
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
    if settings.get("caption_font_family") not in available_caption_fonts():
        settings["caption_font_family"] = _fallback_caption_font()
    settings["captions"] = bool(settings.get("captions", True))
    branding = normalize_branding_settings(settings)
    settings.update(branding)
    return settings


RENDER_SETTINGS = _load_render_settings()
OUTPUT_ROOT = Path(RENDER_SETTINGS["output_dir"]).resolve()
RENDER_SETTING_KEYS = (
    "framing", "caption_position", "caption_highlight_color", "caption_font_size",
    "caption_font_family", "caption_font_style", "caption_outline", "caption_shadow", "caption_margin", "captions",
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


def _ollama_status() -> dict:
    text_model = selected_text_model(OLLAMA_MODEL)
    vision_model = selected_vision_model(OLLAMA_VISION_MODEL)
    result = {"reachable": False, "provider": LLM_PROVIDER, "configured_model": text_model,
              "models": [], "model_inventory": [], "loaded_models": [], "message": "",
              "vision_model": vision_model, "vision_configured": bool(vision_model),
              "vision_available": False, "server_url": OLLAMA_BASE_URL,
              "executable": str(OLLAMA_EXECUTABLE), "models_directory": str(OLLAMA_MODELS_DIR)}
    try:
        response = requests.get(
            f"{OLLAMA_BASE_URL}/api/tags",
            timeout=12,
            **({"headers": OLLAMA_HTTP_HEADERS} if OLLAMA_HTTP_HEADERS else {}),
        )
        response.raise_for_status()
        raw_models = [item for item in response.json().get("models", []) if isinstance(item, dict)]
        names = [str(item.get("name") or item.get("model") or "") for item in raw_models]
        inventory = [{
            "name": str(item.get("name") or item.get("model") or ""),
            "size": int(item.get("size") or 0),
            "size_display": format_bytes(int(item.get("size") or 0)),
            "modified_at": item.get("modified_at"),
            "digest": str(item.get("digest") or "")[:16],
        } for item in raw_models]
        text_models = sorted(name for name in names if name and "-vl" not in name.lower() and ":vl" not in name.lower())
        result["reachable"] = True
        result["models"] = text_models
        result["model_inventory"] = inventory
        result["vision_available"] = bool(vision_model and vision_model in names)
        result["vision_message"] = (
            f"Ollama vision ready · {vision_model}" if result["vision_available"]
            else (f"Install {vision_model} on the configured Ollama server to enable frame descriptions."
                  if vision_model else "Optional local vision model is not configured.")
        )
        try:
            ps_response = requests.get(
                f"{OLLAMA_BASE_URL}/api/ps",
                timeout=5,
                **({"headers": OLLAMA_HTTP_HEADERS} if OLLAMA_HTTP_HEADERS else {}),
            )
            ps_response.raise_for_status()
            result["loaded_models"] = [{
                "name": str(item.get("name") or item.get("model") or ""),
                "size": int(item.get("size") or 0),
                "size_display": format_bytes(int(item.get("size") or 0)),
                "expires_at": item.get("expires_at"),
            } for item in ps_response.json().get("models", []) if isinstance(item, dict)]
        except (requests.RequestException, ValueError, TypeError):
            result["loaded_models"] = []
        try:
            version_response = requests.get(
                f"{OLLAMA_BASE_URL}/api/version",
                timeout=5,
                **({"headers": OLLAMA_HTTP_HEADERS} if OLLAMA_HTTP_HEADERS else {}),
            )
            version_response.raise_for_status()
            result["version"] = str(version_response.json().get("version") or "Unknown")
        except (requests.RequestException, ValueError, TypeError):
            result["version"] = "Unknown"
        result["message"] = "Ollama is ready." if text_models else "Ollama is running, but no text models are installed on the configured server."
        save_model_inventory(inventory, result["loaded_models"], result["version"])
    except (requests.RequestException, ValueError):
        result["message"] = f"Cannot reach the configured Ollama server at {OLLAMA_BASE_URL}. Check that the configured Ollama server is running and reachable."
    return result


def _ai_overview() -> dict:
    ollama = _ollama_status()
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


def _key_configured(check) -> bool:
    try:
        check()
        return True
    except RuntimeError:
        return False


def _provider_status() -> dict:
    ollama = _ollama_status()
    gemini_ready = _key_configured(require_gemini_key)
    openai_ready = _key_configured(require_openai_key)
    return {
        "default": LLM_PROVIDER if LLM_PROVIDER in PROVIDER_MODEL_CHOICES else "ollama",
        "ollama": ollama,
        "gemini": {
            "reachable": None,
            "configured": gemini_ready,
            "models": list(GEMINI_MODEL_CHOICES),
            "configured_model": GEMINI_MODEL,
            "message": "Gemini key is ready." if gemini_ready else "Add GEMINI_API_KEY to the project .env file.",
        },
        "openai": {
            "reachable": None,
            "configured": openai_ready,
            "models": list(OPENAI_MODEL_CHOICES),
            "configured_model": OPENAI_MODEL,
            "message": "OpenAI key is ready." if openai_ready else "Add OPENAI_API_KEY to the project .env file.",
        },
    }


def _job_vision_function(options: dict):
    model = selected_vision_model(OLLAMA_VISION_MODEL)
    if not model:
        return None
    from .local.llm import call_ollama_vision
    def inspect(prompt, images):
        return call_ollama_vision(prompt, images, model=model)
    inspect.cache_key = model
    return inspect


def _redact_secrets(message: str) -> str:
    for name in (
        "MUAPI_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY",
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
            "framing_info": clip.get("framing_info", {}),
            "branding": public_branding_meta(clip.get("branding")),
            "evidence": clip.get("source_evidence", clip.get("evidence", [])),
            "accepted": bool(upload.get("accepted", True)),
            "source_index": source_index,
            "url": f"/api/jobs/{job['id']}/clips/{source_index}/video",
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
    temporary = RENDER_SETTINGS_PATH.with_suffix(".json.tmp")
    try:
        temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(RENDER_SETTINGS_PATH)
    finally:
        temporary.unlink(missing_ok=True)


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
                        "provider": "ollama", "model": selected_text_model(OLLAMA_MODEL),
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


def _persist_history_safely(job: dict) -> None:
    try:
        _persist_history_job(job)
        job.pop("history_error", None)
    except (OSError, ValueError, TypeError) as exc:
        job["history_error"] = f"Clips are ready, but history could not be saved: {exc}"
        append_ai_log(time.strftime("%Y-%m-%d %H:%M:%S"), "history", job["history_error"])


def _public_job(job: dict) -> dict:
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
    }


def _run_job(job: dict) -> None:
    global ACTIVE_JOB
    try:
        _event(job, "downloading", None, "Checking and preparing the YouTube source")
        result = generate_shorts(
            job["options"]["url"], num_clips=job["options"]["num_clips"],
            aspect_ratio=job["options"]["aspect_ratio"],
            download_format=job["options"]["quality"], mode="local",
            captions=job["options"]["captions"],
            ollama_model=job["options"]["model"] if job["options"]["provider"] == "ollama" else None,
            llm_provider=job["options"]["provider"],
            llm_model=job["options"]["model"],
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
        )
        if job["cancel_event"].is_set():
            raise RuntimeError("Job cancelled by user.")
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

    def _send_file(self, path: Path, content_type: str):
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

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length < 1 or length > 64 * 1024:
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
                            "latest_job": _public_job(latest) if latest else None}
            response["providers"] = _provider_status()
            response["ollama"] = response["providers"]["ollama"]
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
                "branding_assets": assets,
                "branding_combinations": branding_combinations(),
            })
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
        self._send_file(path, media)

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
        self._send_file(path, media)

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
        if route in {"/api/ai/settings", "/api/ai/open-folder", "/api/ai/clear-cache"}:
            self._ai_action(route)
            return
        if route == "/api/shutdown":
            self._json(200, {"ok": True})
            if SERVER:
                threading.Thread(target=SERVER.shutdown, daemon=True).start()
            return
        if route == "/api/jobs":
            self._start_job()
            return
        match = re.fullmatch(
            r"/api/jobs/([0-9a-f]{32})/(cancel|retry|continue-local|open-folder|upload-metadata|edit-clip|render-candidate)", route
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
        elif action == "render-candidate":
            self._render_candidate(job)
        elif action == "retry":
            self._create_job(job["options"])
        elif action == "continue-local":
            options = dict(job["options"])
            options["provider"] = "ollama"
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
            installed = {item["name"] for item in status["model_inventory"]}
            vision_models = {name for name in installed if "-vl" in name.lower() or ":vl" in name.lower() or "vision" in name.lower()}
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
                "captions": bool(body.get("captions", RENDER_SETTINGS["captions"])),
                **branding,
            }
            _save_render_settings(updated)
            RENDER_SETTINGS = updated
            OUTPUT_ROOT = output_root
            self._json(200, {
                "ok": True, "settings": dict(RENDER_SETTINGS), "output_dir": str(OUTPUT_ROOT),
                "output_available": True, "available_fonts": available_caption_fonts(),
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
                title = str(update.get("title") or "").strip()
                description = str(update.get("description") or "").strip()
                hashtags = update.get("hashtags")
                hooks = update.get("thumbnail_hooks")
                selected = int(update.get("selected_thumbnail_hook", 0))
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
                if not isinstance(hooks, list) or len(hooks) != 3:
                    raise ValueError(f"Clip {index + 1} needs exactly three thumbnail hook options.")
                hooks = [" ".join(str(hook or "").split()).strip() for hook in hooks]
                if any(not hook or len(hook) > 60 for hook in hooks):
                    raise ValueError(f"Each thumbnail hook for clip {index + 1} must be 1-60 characters.")
                if not 0 <= selected < 3:
                    raise ValueError(f"Choose one of the three thumbnail hooks for clip {index + 1}.")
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

    def _edit_clip_timing(self, job: dict):
        created = []
        original_clip = None
        edited_index = None
        try:
            if job.get("status") != "complete":
                raise ValueError("Clip timing can be adjusted after rendering finishes.")
            body = self._read_json()
            index = int(body.get("index", -1))
            shorts = (job.get("result") or {}).get("shorts", [])
            if not 0 <= index < len(shorts):
                raise ValueError("That clip is no longer available.")
            start, end = float(body.get("start")), float(body.get("end"))
            source_path = Path(job["result"].get("source_path") or "").resolve()
            folder = Path(job.get("output_folder") or "").resolve()
            output_root = _output_root_for_job(job)
            if not source_path.is_file() or not folder.is_relative_to(output_root) or not folder.is_dir():
                raise ValueError("The cached source or this clip's output folder is unavailable.")
            source_info = probe_video(str(source_path))
            source_duration = float(source_info.get("duration") or 0)
            if start < 0 or end <= start or end > source_duration or end - start < MIN_CLIP_SECONDS:
                raise ValueError("The edited clip must be at least 1:00 and stay inside the source video. Longer clips are allowed.")
            clip = shorts[index]
            original_clip = clip
            edited_index = index
            previous_path = Path(clip["clip_url"]).resolve()
            if not previous_path.is_relative_to(output_root):
                raise ValueError("The existing clip is outside the configured output folder.")
            new_path = folder / f"{previous_path.stem}_edit_{uuid.uuid4().hex[:6]}.mp4"
            created.append(new_path)
            options = _options_with_current_render_settings(job.get("options"))
            transcript_segments = (job["result"].get("transcript") or {}).get("segments", [])
            branding_mode = str(body.get("branding_mode", "retain")).strip().lower()
            if branding_mode not in {"retain", "reroll", "new"}:
                branding_mode = "retain"
            branding = select_clip_branding(
                _branding_settings_from(options),
                previous=clip.get("branding"),
                mode=branding_mode,
            )
            crop_clip_local(
                str(source_path), start, end, options.get("aspect_ratio", "9:16"), str(new_path),
                transcript_segments=transcript_segments, captions=bool(options.get("captions", True)),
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
                branding_mode=branding_mode,
                hook_title=str((clip.get("upload_metadata") or {}).get("title") or clip.get("hook_title") or clip.get("title") or ""),
            )
            for suffix in (".srt", ".ass"):
                sidecar = new_path.with_suffix(suffix)
                if sidecar.exists():
                    created.append(sidecar)
            updated = {**clip, "start_time": start, "end_time": end,
                       "duration": round(end - start, 2), "clip_url": str(new_path),
                       "video_info": probe_video(str(new_path)),
                       "branding": public_branding_meta(branding)}
            if options.get("captions"):
                srt = new_path.with_suffix(".srt")
                ass = new_path.with_suffix(".ass")
                updated["captions_path"] = str(srt) if srt.is_file() else None
                updated["styled_captions_path"] = str(ass) if ass.is_file() else None
            if upload_enabled() and not _copy_clip_to_r2(job, updated, index + 1):
                job["metadata_error"] = "The edited clip is saved locally, but its Cloudflare copy could not be updated. Check the dashboard log."
            shorts[index] = updated
            _persist_upload_package(job)
            _persist_history_safely(job)
            self._json(200, {"job": _public_job(job)})
        except (ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
            if original_clip is not None and edited_index is not None:
                try:
                    (job.get("result") or {}).get("shorts", [])[edited_index] = original_clip
                except (IndexError, TypeError):
                    pass
            for path in created:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            self._json(400, {"error": str(exc)[:500]})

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
            provider = str(body.get("provider", LLM_PROVIDER or "ollama")).lower()
            if provider not in PROVIDER_MODEL_CHOICES:
                raise ValueError("Choose Ollama, Gemini, or OpenAI as the highlight AI.")
            default_model = selected_text_model(OLLAMA_MODEL) if provider == "ollama" else (
                "gemini-3.5-flash-lite" if provider == "gemini" else OPENAI_MODEL
            )
            model = str(body.get("model", default_model))
            if provider == "ollama" and model not in _ollama_status()["models"]:
                raise ValueError("Choose an installed Ollama text model.")
            if provider != "ollama" and model not in PROVIDER_MODEL_CHOICES[provider]:
                raise ValueError(f"Choose a supported model for {provider}.")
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
            options = {"url": url, "num_clips": clips, "aspect_ratio": aspect,
                       "quality": quality, "captions": bool(body.get("captions", RENDER_SETTINGS["captions"])),
                       "provider": provider, "model": model, "framing": framing, "caption_position": caption_position,
                       "caption_highlight_color": caption_highlight_color, "analysis_depth": analysis_depth,
                       "caption_font_size": font_size, "caption_font_family": font_family,
                       "caption_font_style": font_style, "caption_outline": outline, "caption_shadow": shadow,
                       "caption_margin": int(body.get("caption_margin", RENDER_SETTINGS.get("caption_margin", 23))),
                       "output_dir": str(_absolute_output_path(body.get("output_dir", OUTPUT_ROOT))),
                       **branding}
            self._create_job(options)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:
            self._json(400, {"error": str(exc)[:600]})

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
        provider = options.get("provider", "ollama")
        providers = _provider_status()
        status = providers[provider]
        if provider == "ollama":
            if not status["reachable"]:
                self._json(503, {"error": status["message"]})
                return
            if options["model"] not in status["models"]:
                self._json(503, {"error": f"{options['model']} is not installed in the Clipper Ollama store. Start AI\\Scripts\\start-server.ps1 and choose an installed model."})
                return
        elif not status["configured"]:
            self._json(503, {"error": status["message"]})
            return
        with LOCK:
            if ACTIVE_JOB:
                self._json(409, {"error": "A job is already running. Wait for it to finish or stop it first."})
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
