"""End-to-end orchestrator.

Two modes:
  * mode="api"   (default) — MuAPI does download / transcribe / LLM / autocrop.
                              Fast, no local deps, pay-per-call.
  * mode="local"            — yt-dlp + faster-whisper + Ollama, OpenAI, or Gemini + FFmpeg/OpenCV.
                              Self-hosted; LLM_PROVIDER selects the local LLM.
"""
import errno
import os
import re
import json
import shutil
import tempfile
import threading
import time
import hashlib
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .clipper import crop_highlights
from .config import (
    CLIP_OUTPUT_DIR, LOCAL_CACHE_DIR, LOCAL_CACHE_RETENTION_DAYS, LLM_PROVIDER, OLLAMA_MODEL,
    OLLAMA_VISION_MODEL, require_api_key, require_gemini_key, require_openai_key, require_xai_key,
)
from .ai_resources import AI_TEMP_DIR, CACHE_VISION, selected_text_model, selected_vision_model
from .downloader import download_youtube
from .highlights import (
    HIGHLIGHT_PROMPT_VERSION, MIN_CLIP_SECONDS, HighlightProviderError, call_muapi_llm,
    ensure_minimum_clip_duration, get_highlights, normalize_min_clip_seconds,
)
from .clipped_ranges import drop_blocked_clips, load_blocked_ranges, remember_clipped_ranges
from .highlight_scoring import select_diverse_highlights
from .transcriber import transcribe


def _run_local(
    youtube_url: str,
    num_clips: int,
    aspect_ratio: str,
    download_format: str,
    language: Optional[str],
    captions: bool = False,
    progress_callback: Optional[Callable[[str, Optional[float], str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    ollama_model: Optional[str] = None,
    llm_provider: Optional[str] = None,
    llm_model: Optional[str] = None,
    copy_model: Optional[str] = None,
    framing: str = "full_blur",
    caption_position: str = "bottom",
    caption_highlight_color: str = "yellow",
    caption_font_size: int = 44,
    caption_font_family: str = "DejaVu Sans",
    caption_font_style: str = "bold",
    caption_outline: int = 2,
    caption_shadow: int = 2,
    caption_margin: int = 34,
    output_root: Optional[str] = None,
    analysis_depth: str = "deep",
    analysis_callback=None,
    branding_settings: Optional[Dict] = None,
    ollama_machine: Optional[str] = None,
    ollama_endpoint: Optional[str] = None,
    activity_callback=None,
    vision_model: Optional[str] = None,
    min_clip_seconds: Optional[int] = None,
    clip_source: str = "highlights",
) -> Dict:
    root = Path(output_root or CLIP_OUTPUT_DIR).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="clipper-working-", dir=AI_TEMP_DIR)).resolve()
    try:
        return _run_local_in_workspace(
            youtube_url, num_clips, aspect_ratio, download_format, language,
            work_dir=work_dir, output_root=root, captions=captions,
            progress_callback=progress_callback, cancel_event=cancel_event,
            ollama_model=ollama_model, llm_provider=llm_provider, llm_model=llm_model,
            copy_model=copy_model,
            ollama_machine=ollama_machine, ollama_endpoint=ollama_endpoint,
            framing=framing, caption_position=caption_position,
            caption_highlight_color=caption_highlight_color,
            caption_font_size=caption_font_size, caption_font_family=caption_font_family,
            caption_font_style=caption_font_style, caption_outline=caption_outline,
            caption_shadow=caption_shadow,
            caption_margin=caption_margin,
            analysis_depth=analysis_depth,
            analysis_callback=analysis_callback,
            branding_settings=branding_settings,
            activity_callback=activity_callback,
            vision_model=vision_model,
            min_clip_seconds=min_clip_seconds,
            clip_source=clip_source,
        )
    finally:
        # This directory was created for this exact run inside AI/Temp. Final clips have already been
        # moved to their permanent, AI-titled folder by this point.
        if work_dir.parent == AI_TEMP_DIR.resolve() and work_dir.name.startswith("clipper-working-"):
            try:
                shutil.rmtree(work_dir)
            except OSError as exc:
                print(f"[pipeline/local] could not remove this run's temporary files: {exc}", flush=True)
                if progress_callback:
                    progress_callback(
                        "rendering", None,
                        "Clips are saved, but Windows could not remove a temporary file. Close any player using the source and retry cleanup.",
                    )


def _prepare_source_cache(source_url: str) -> Path:
    """Create a per-source cache and expire only cache folders owned by this app."""
    from .local.downloader import _extract_youtube_video_id

    cache_root = Path(LOCAL_CACHE_DIR).resolve()
    cache_root.mkdir(parents=True, exist_ok=True)
    source_id = _extract_youtube_video_id(source_url) or hashlib.sha256(
        str(source_url).encode("utf-8", errors="replace")
    ).hexdigest()[:16]
    cache_dir = cache_root / re.sub(r"[^A-Za-z0-9_-]", "_", source_id)
    cache_dir.mkdir(parents=True, exist_ok=True)
    marker = cache_dir / ".risoca-analysis-cache.json"
    if not marker.exists():
        marker.write_text(json.dumps({"owner": "risoca-ai-clipper", "source_id": source_id}), encoding="utf-8")
    if LOCAL_CACHE_RETENTION_DAYS > 0:
        now = time.time()
        retention_seconds = LOCAL_CACHE_RETENTION_DAYS * 86400
        for candidate in cache_root.iterdir():
            if candidate == cache_dir or not candidate.is_dir():
                continue
            owned_marker = candidate / ".risoca-analysis-cache.json"
            try:
                owner = json.loads(owned_marker.read_text(encoding="utf-8")).get("owner")
                if owner == "risoca-ai-clipper" and now - candidate.stat().st_mtime > retention_seconds:
                    shutil.rmtree(candidate)
            except (OSError, ValueError, TypeError):
                continue
    os.utime(cache_dir, None)
    return cache_dir


def _research_cache_signature(
    transcript: Dict, video_analysis: Dict, provider: str, model: str, depth: str,
    machine: str = "", endpoint: str = "",
) -> Dict:
    """Fingerprint grounded evidence so another provider or machine cannot reuse it."""
    def fingerprint(value: Dict) -> str:
        packed = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(packed.encode("utf-8")).hexdigest()

    # Bind cached candidates to the active model and prompt revision so
    # changing AI choices cannot silently reuse different model output.
    transient_detail_keys = {"warnings", "samples", "audio_samples", "sample_frames", "vision_frame_paths", "vision_frame_times"}
    stable_video_analysis = {key: value for key, value in video_analysis.items() if key not in transient_detail_keys}
    signature = {
        "version": 4,
        "prompt_version": HIGHLIGHT_PROMPT_VERSION,
        "provider": str(provider or "ollama").strip().lower(),
        "model": str(model or "").strip(),
        "depth": str(depth or "deep").strip().lower(),
        "transcript_sha256": fingerprint(transcript),
        "video_analysis_sha256": fingerprint(stable_video_analysis),
    }
    if signature["provider"] == "ollama":
        from .ollama_machines import resolve_machine
        spec = resolve_machine(machine or "runpod")
        signature["machine"] = spec["id"]
        signature["endpoint"] = str(endpoint or spec["endpoint"]).strip() or spec["endpoint"]
    return signature


def _canonical_research_signature(signature: Dict) -> Dict:
    """Treat an older Ollama cache that has no machine as RunPod."""
    item = dict(signature or {})
    if str(item.get("provider") or "").strip().lower() == "ollama":
        item.setdefault("machine", "runpod")
        item.setdefault("endpoint", "runpod-ollama")
    return item


def _load_research_cache(path: Path, signature: Dict, duration: float) -> Optional[Dict]:
    try:
        if not path.is_file() or path.is_symlink():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        stored = payload.get("signature")
        if payload.get("owner") != "risoca-ai-clipper" or not isinstance(stored, dict):
            return None
        if _canonical_research_signature(stored) != _canonical_research_signature(signature):
            return None
        candidates = payload.get("candidates")
        if not isinstance(candidates, list):
            return None
        valid = []
        for item in candidates:
            if not isinstance(item, dict):
                continue
            start, end = float(item.get("start_time", -1)), float(item.get("end_time", -1))
            if 0 <= start < end <= float(duration) + 1:
                valid.append(item)
        return {"candidates": valid, "summary": payload.get("summary", {}),
                "complete": bool(payload.get("complete"))}
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _write_research_cache(path: Path, signature: Dict, candidates: List[Dict], summary: Dict, complete: bool) -> None:
    """Atomically checkpoint verified candidates without risking the active job."""
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"owner": "risoca-ai-clipper", "signature": signature,
                   "complete": bool(complete), "candidates": candidates, "summary": summary,
                   "updated_at": time.time()}
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    except (OSError, TypeError, ValueError) as exc:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        print(f"[pipeline/local] could not save highlight research cache: {exc}", flush=True)


def _relocate_path(source: Path, destination: Path) -> None:
    """Move a file or folder onto the output location.

    The working files live under AI/Temp and the finished clips live on the
    output path. Those are often different drives, and a rename then fails
    with "Invalid cross-device link". Copy the bytes instead. The output
    volume also rejects permission and timestamp copies, so only file contents
    are written.
    """
    try:
        source.rename(destination)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    _copy_bytes_then_remove(source, destination)


def _copy_bytes_then_remove(source: Path, destination: Path) -> None:
    if source.is_dir():
        destination.mkdir()
        try:
            for child in source.iterdir():
                target = destination / child.name
                if child.is_dir():
                    _copy_bytes_then_remove(child, target)
                else:
                    shutil.copyfile(child, target)
        except Exception:
            shutil.rmtree(destination, ignore_errors=True)
            raise
        shutil.rmtree(source, ignore_errors=True)
        return
    shutil.copyfile(source, destination)
    try:
        source.unlink()
    except OSError:
        pass


def _safe_folder_part(value: str, fallback: str, limit: int = 84) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", str(value or ""))
    value = re.sub(r"\s+", " ", value).strip(" .")
    value = value[:limit].rstrip(" .")
    if not value:
        value = fallback
    if value.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        value = f"{value} Clip"
    return value


def _organize_final_clips(shorts: List[Dict], work_dir: Path, output_root: Path, min_clip_seconds: int = MIN_CLIP_SECONDS, folder_name: str = "") -> tuple[List[Dict], Path]:
    usable = [
        clip for clip in shorts
        if (not clip.get("error") and clip.get("clip_url") and Path(clip["clip_url"]).is_file()
            and float(clip.get("end_time", 0)) - float(clip.get("start_time", 0)) >= min_clip_seconds)
    ]
    if not usable:
        errors = [clip.get("error", "Unknown render error") for clip in shorts]
        raise RuntimeError("No clips were rendered. " + "; ".join(errors[:3]))

    work_dir = work_dir.resolve()
    clip_dir = Path(usable[0]["clip_url"]).resolve().parent
    if not clip_dir.is_relative_to(work_dir) or any(Path(clip["clip_url"]).resolve().parent != clip_dir for clip in usable):
        raise RuntimeError("The renderer placed clips outside this job's temporary workspace.")

    keep = {Path(clip["clip_url"]).resolve() for clip in usable}
    for item in clip_dir.iterdir():
        if item.is_dir():
            shutil.rmtree(item)
        elif item.resolve() not in keep:
            item.unlink()

    best = max(usable, key=lambda clip: float(clip.get("score") or 0))
    title = _safe_folder_part(folder_name or best.get("title", ""), "AI Selected Clips")
    suffix = 1
    while True:
        destination = output_root / (title if suffix == 1 else f"{title} ({suffix})")
        try:
            if destination.exists():
                raise FileExistsError(errno.EEXIST, "Directory exists", str(destination))
            _relocate_path(clip_dir, destination)
            break
        except OSError as exc:
            # Another concurrent run may have claimed the same AI title after
            # our existence check. Keep it intact and claim the next suffix.
            if exc.errno not in {errno.EEXIST, errno.ENOTEMPTY} or not destination.exists():
                raise
            suffix += 1

    for index, clip in enumerate(usable, start=1):
        current = destination / Path(clip["clip_url"]).name
        clip_title = _safe_folder_part(clip.get("title", ""), f"Clip {index:02d}", limit=68)
        final_path = destination / f"{index:02d} - {clip_title}.mp4"
        _relocate_path(current, final_path)
        if not final_path.is_file() or final_path.stat().st_size <= 0:
            raise RuntimeError(f"The final clip file is missing or empty after saving: {final_path}")
        clip["clip_url"] = str(final_path)
        clip.pop("captions_path", None)
        clip.pop("styled_captions_path", None)
    return usable, destination


def _assign_title_highlights(highlights, *, provider, model, base_url, cancel_event, emit) -> None:
    """Let the text model choose the yellow words in each title."""
    from .highlights import ask_title_model, classify_title_highlights

    titles = [str(item.get("hook_title") or item.get("title") or "") for item in highlights]
    emit("rendering", 0.0, "Choosing the yellow words")

    def ask(prompt: str) -> str:
        return ask_title_model(
            prompt, provider=provider or "ollama", model=model or "",
            base_url=base_url or "", cancel_event=cancel_event,
        )

    for item, phrase in zip(highlights, classify_title_highlights(titles, ask)):
        item["title_highlight"] = phrase


def _write_titles_with_copy_model(highlights, model, provider, cancel_event, emit) -> None:
    """Replace on-video titles with the model chosen for short copy. Keep the originals if it fails."""
    from .highlights import _format_hook_title, _parse_json_loose
    from .local.llm import call_local_llm

    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("Job cancelled by user.")
    moments = []
    for index, item in enumerate(highlights):
        moments.append({
            "index": index,
            "spoken": str(item.get("hook_sentence") or item.get("hook") or "")[:240],
            "moment": str(item.get("main_event") or item.get("description") or "")[:240],
        })
    emit("finding_highlights", None, f"Writing titles with {model}")
    try:
        raw = call_local_llm(
            "Write one on-video hook title for each moment. "
            "Each hook_title is 5 to 7 words, contains no slash, and does not copy the spoken words. "
            'Return JSON only: {"titles":[{"index":0,"hook_title":"Five To Seven Clear Words"}]}\n'
            + json.dumps({"moments": moments}),
            model=model,
            provider=provider,
            cancel_event=cancel_event,
        )
        parsed = _parse_json_loose(raw)
        titles = parsed.get("titles") if isinstance(parsed, dict) else None
        if not isinstance(titles, list):
            raise ValueError("The title model did not return a title list.")
        applied = 0
        for entry in titles:
            if not isinstance(entry, dict):
                continue
            try:
                index = int(entry.get("index"))
            except (TypeError, ValueError):
                continue
            if index < 0 or index >= len(highlights):
                continue
            title = _format_hook_title(str(entry.get("hook_title") or ""))
            if not title:
                continue
            highlights[index]["hook_title"] = title
            highlights[index]["title"] = title
            applied += 1
        if not applied:
            raise ValueError("The title model did not return a usable title.")
    except Exception as exc:
        if cancel_event is not None and cancel_event.is_set():
            raise
        emit("finding_highlights", None, f"Titles stayed with the highlight model. {str(exc)[:180]}")


def _fill_numbered_chapter_titles(highlights, segments, *, provider, model, machine, cancel_event, emit) -> None:
    """Ask the text model for a real title and description when a chapter label is only a number."""
    from .local.llm import call_local_llm
    from .ollama_machines import resolve_machine
    from .youtube_chapters import chapter_needs_generated_title, fill_missing_chapter_copy

    if not any(chapter_needs_generated_title(item.get("title")) for item in highlights):
        return
    emit("finding_highlights", None, "Writing titles for chapters that have no title")
    base_url = ""
    if str(provider or "ollama").strip().lower() == "ollama" and machine:
        spec = resolve_machine(machine)
        if spec and spec.get("available") is not False:
            base_url = spec.get("base_url") or ""

    def ask(prompt: str) -> str:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Job cancelled by user.")
        return call_local_llm(
            prompt, model=model or None, provider=provider or "ollama",
            base_url=base_url or None, cancel_event=cancel_event,
        )

    fill_missing_chapter_copy(highlights, segments, ask)


def _render_youtube_chapters(
    youtube_url: str, source_path: str, cache_dir: Path, work_dir: Path, output_root: Path,
    aspect_ratio: str, captions: bool, framing: str,
    caption_position: str, caption_highlight_color: str, caption_font_size: int,
    caption_font_family: str, caption_font_style: str, caption_outline: int,
    caption_shadow: int, caption_margin: int, branding_settings: Optional[Dict],
    cancel_event, emit, llm_provider: str = "", llm_model: str = "", ollama_machine: str = "",
) -> Dict:
    """Render every YouTube chapter. This path does not ask a highlight model."""
    from .local.clipper import crop_highlights_local, probe_video
    from .local.downloader import _extract_youtube_video_id
    from .youtube_chapters import (
        caption_segments, fetch_markers, highlights_from_chapters, load_markers,
        marker_path, save_markers, usable_chapters,
    )

    def check_cancelled():
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Job cancelled by user.")

    video_id = _extract_youtube_video_id(youtube_url)
    stored = load_markers(marker_path(cache_dir, video_id)) if video_id else None
    if stored is None:
        emit("downloading", None, "Reading YouTube chapters")
        check_cancelled()
        stored = fetch_markers(youtube_url)
        if video_id:
            save_markers(marker_path(cache_dir, video_id), stored.get("chapters") or [], stored.get("captions") or [], stored.get("title") or "")
    duration = float(probe_video(source_path).get("duration") or 0)
    chapters = usable_chapters(stored.get("chapters"), duration=duration or None)
    if captions and stored.get("captions") is None:
        check_cancelled()
        emit("downloading", None, "Reading YouTube captions for the chapters")
        refreshed = fetch_markers(youtube_url)
        stored["captions"] = refreshed.get("captions") or []
        if video_id:
            save_markers(marker_path(cache_dir, video_id), stored.get("chapters") or [], stored.get("captions") or [], stored.get("title") or "")
    cues = stored.get("captions") or []
    spoken_segments = []
    if captions and not cues:
        check_cancelled()
        emit("transcribing", 0.0, "Transcribing the spoken words for the chapters")
        from .local.transcriber import transcribe_local
        transcript = transcribe_local(
            source_path, cache_dir=str(cache_dir),
            progress_callback=lambda percent, message: emit("transcribing", percent, message or "Transcribing the spoken words"),
            cancel_event=cancel_event,
        )
        spoken_segments = list(transcript.get("segments") or [])
    burn_segments = caption_segments(cues) if cues else spoken_segments
    burn_captions = bool(captions and burn_segments)
    highlights = highlights_from_chapters(chapters, captions_missing=bool(captions) and not burn_segments)
    check_cancelled()
    _fill_numbered_chapter_titles(
        highlights, burn_segments, provider=llm_provider, model=llm_model,
        machine=ollama_machine, cancel_event=cancel_event, emit=emit,
    )
    _assign_title_highlights(highlights, provider="ollama", model="", base_url="", cancel_event=cancel_event, emit=emit)
    emit("rendering", 0.0, f"Rendering {len(highlights)} YouTube chapters")
    shorts = crop_highlights_local(
        source_path, highlights, aspect_ratio=aspect_ratio,
        transcript_segments=burn_segments if burn_captions else None,
        captions=burn_captions, out_dir=str(work_dir), framing=framing,
        caption_position=caption_position, caption_highlight_color=caption_highlight_color,
        caption_font_size=caption_font_size, caption_font_family=caption_font_family,
        caption_font_style=caption_font_style, caption_outline=caption_outline,
        caption_shadow=caption_shadow, caption_margin=caption_margin,
        cancel_event=cancel_event,
        progress_callback=lambda p, i, n, m: emit("rendering", p, f"Chapter {i} of {n}: {m}"),
        branding_settings=branding_settings,
    )
    check_cancelled()
    emit("rendering", 99.0, "Saving the chapter shorts")
    shorts, final_folder = _organize_final_clips(shorts, work_dir, output_root, 3, folder_name=str(stored.get("title") or ""))
    try:
        remember_clipped_ranges(youtube_url, shorts)
    except OSError:
        pass
    return {
        "mode": "local",
        "source_video_url": None,
        "source_path": source_path,
        "output_folder": str(final_folder),
        "transcript": {"segments": burn_segments, "duration": duration},
        "video_analysis": {},
        "highlights": highlights,
        "candidates": highlights,
        "analysis_summary": {"clip_source": "youtube_chapters", "chapters": len(highlights)},
        "shorts": shorts,
        "chapter_count": len(shorts),
        "ai": {},
    }


def _run_local_in_workspace(
    youtube_url: str,
    num_clips: int,
    aspect_ratio: str,
    download_format: str,
    language: Optional[str],
    work_dir: Path,
    output_root: Path,
    captions: bool = False,
    progress_callback: Optional[Callable[[str, Optional[float], str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    ollama_model: Optional[str] = None,
    llm_provider: Optional[str] = None,
    llm_model: Optional[str] = None,
    copy_model: Optional[str] = None,
    framing: str = "full_blur",
    caption_position: str = "bottom",
    caption_highlight_color: str = "yellow",
    caption_font_size: int = 44,
    caption_font_family: str = "DejaVu Sans",
    caption_font_style: str = "bold",
    caption_outline: int = 2,
    caption_shadow: int = 2,
    caption_margin: int = 34,
    analysis_depth: str = "deep",
    analysis_callback=None,
    branding_settings: Optional[Dict] = None,
    ollama_machine: Optional[str] = None,
    ollama_endpoint: Optional[str] = None,
    activity_callback=None,
    vision_model: Optional[str] = None,
    min_clip_seconds: Optional[int] = None,
    clip_source: str = "highlights",
) -> Dict:
    from .local.clipper import crop_highlights_local, probe_video
    clip_floor = normalize_min_clip_seconds(min_clip_seconds)
    from .local.downloader import download_youtube_local
    from .local.llm import call_local_llm, call_ollama_vision, call_xai_vision, probe_ollama
    from .local.transcriber import transcribe_local
    from .local.video_analysis import analyze_video_structure
    from .ollama_machines import cloud_fallback_machine, local_standalone_mode, resolve_machine, resolve_vision_model

    emit = progress_callback or (lambda stage, percent, message: None)
    def check_cancelled():
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Job cancelled by user.")
    cache_dir = _prepare_source_cache(youtube_url)
    check_cancelled()
    emit("downloading", None, "Finding or downloading the source video")
    source_path = download_youtube_local(
        youtube_url, fmt=download_format,
        out_dir=str(cache_dir),
        progress_callback=lambda p, m: emit("downloading", p, m),
        cancel_event=cancel_event,
    )
    if str(clip_source) == "youtube_chapters":
        return _render_youtube_chapters(
            youtube_url, source_path, cache_dir, work_dir, output_root,
            aspect_ratio, captions, framing, caption_position, caption_highlight_color,
            caption_font_size, caption_font_family, caption_font_style, caption_outline,
            caption_shadow, caption_margin, branding_settings, cancel_event, emit,
            llm_provider=str(llm_provider or ""), llm_model=str(llm_model or ollama_model or ""),
            ollama_machine=str(ollama_machine or ""),
        )

    check_cancelled()
    emit("transcribing", None, "Loading speech transcript")
    transcript = transcribe_local(
        source_path, language=language,
        cache_dir=str(cache_dir),
        progress_callback=lambda p, m: emit("transcribing", p, m),
        cancel_event=cancel_event,
    )
    check_cancelled()
    source_duration = float(probe_video(source_path).get("duration") or transcript.get("duration", 0) or 0)
    if source_duration < clip_floor:
        raise RuntimeError(
            f"This source video is shorter than {clip_floor} seconds, so it cannot produce a clip of the selected length."
        )
    emit("analyzing_video", 0.0, "Analyzing scenes, visual activity, and audio events")
    provider_name = str(llm_provider or "ollama").strip().lower()
    model_name = str(llm_model or ollama_model or "").strip()
    machine_spec = resolve_machine(ollama_machine) if provider_name == "ollama" else None
    if machine_spec and machine_spec.get("available") is False:
        raise RuntimeError(
            machine_spec.get("unavailable_reason")
            or "The selected Ollama machine is unavailable and the request was not sent elsewhere."
        )
    text_base_url = machine_spec["base_url"] if machine_spec else ""
    if machine_spec and ollama_endpoint and str(ollama_endpoint).strip() not in {"", machine_spec["endpoint"]}:
        raise ValueError("The selected Ollama endpoint does not match the selected machine.")
    vision_fn = None
    vision_warning = None
    requested_vision = str(vision_model or "").strip()
    if provider_name == "xai":
        grok_vision = requested_vision or model_name
        if not grok_vision:
            vision_warning = "Grok did not receive a model for frame inspection."
        else:
            def vision_fn(prompt, images, _model=grok_vision):
                return call_xai_vision(prompt, images, model=_model)
            vision_fn.cache_key = f"xai:{grok_vision}"
            vision_fn.model_label = grok_vision
    else:
        if machine_spec:
            vision_machine = machine_spec
        elif local_standalone_mode():
            vision_machine = resolve_machine("desktop")
        else:
            vision_machine = cloud_fallback_machine()
        configured_vision = requested_vision or selected_vision_model(OLLAMA_VISION_MODEL)
        selected_for_vision = "" if requested_vision else (model_name if machine_spec else "")
        if vision_machine.get("available") is False:
            vision_warning = (
                vision_machine.get("unavailable_reason")
                or f"Vision on {vision_machine['label']} is unavailable. "
                "Frame description stayed off and was not sent to another machine."
            )
        elif configured_vision or selected_for_vision:
            vision_probe = probe_ollama(vision_machine["base_url"])
            if not vision_probe["reachable"]:
                vision_warning = (
                    f"Vision on {vision_machine['label']} is offline. "
                    "Frame description stayed off and was not sent to another machine."
                )
            else:
                vision_model, vision_message = resolve_vision_model(
                    vision_machine["id"], selected_for_vision, configured_vision,
                    vision_probe["model_inventory"],
                )
                if not vision_model:
                    vision_warning = vision_message
                else:
                    vision_url = vision_machine["base_url"]
                    def vision_fn(prompt, images, _model=vision_model, _url=vision_url):
                        return call_ollama_vision(prompt, images, model=_model, base_url=_url)
                    vision_fn.cache_key = f"{vision_machine['id']}:{vision_model}"
                    vision_fn.model_label = vision_model
    video_analysis = analyze_video_structure(
        source_path, depth=analysis_depth,
        progress_callback=lambda p, m: emit("analyzing_video", p, m),
        cancel_event=cancel_event,
        vision_fn=vision_fn,
        cache_path=str(CACHE_VISION / cache_dir.name / f"video-analysis-{analysis_depth}.json"),
    )
    if vision_warning:
        video_analysis.setdefault("warnings", []).append(vision_warning)
    if analysis_callback:
        analysis_callback({
            "source_duration": video_analysis.get("duration", transcript.get("duration", 0)),
            "scenes_analyzed": video_analysis.get("scene_count", 0),
            "visual_events_detected": len(video_analysis.get("visual_events", [])),
            "audio_events_detected": len(video_analysis.get("audio_events", [])),
            "samples_analyzed": video_analysis.get("samples_analyzed", 0),
            "vision_enabled": video_analysis.get("vision_enabled", False),
            "warnings": video_analysis.get("warnings", []),
            "current_stage": "video_reconnaissance",
            "message": "Full-video scene, motion, and audio reconnaissance complete",
        })

    check_cancelled()
    research_signature = _research_cache_signature(
        transcript, video_analysis, provider_name, model_name, analysis_depth,
        machine=machine_spec["id"] if machine_spec else "",
        endpoint=machine_spec["endpoint"] if machine_spec else "",
    )
    selection = {"provider": provider_name, "model": model_name}
    if machine_spec:
        selection.update({
            "machine": machine_spec["id"],
            "endpoint": machine_spec["endpoint"],
            "base_url": text_base_url,
        })
    research_cache_path = cache_dir / f"highlight-research-{str(analysis_depth).lower()}.json"
    saved_research = _load_research_cache(
        research_cache_path, research_signature, float(transcript.get("duration", 0)),
    )
    cached_candidates = saved_research.get("candidates", []) if saved_research else []
    highlights_result = None
    cache_duration = float(transcript.get("duration", 0))
    try:
        blocked_ranges = load_blocked_ranges(youtube_url)
    except OSError:
        blocked_ranges = []
    if blocked_ranges:
        emit(
            "finding_highlights", None,
            f"Skipping {len(blocked_ranges)} moments already clipped from this video",
        )
    if saved_research:
        cached_candidates = [
            expanded for item in cached_candidates
            if (expanded := ensure_minimum_clip_duration(item, cache_duration, clip_floor)) is not None
        ]
        cached_candidates = drop_blocked_clips(cached_candidates, blocked_ranges)
        saved_research["candidates"] = cached_candidates
    if saved_research and saved_research.get("complete") and len(cached_candidates) >= num_clips:
        cached_selected = select_diverse_highlights(cached_candidates, num_clips, cache_duration)
        if len(cached_selected) >= num_clips:
            for index, item in enumerate(cached_selected, start=1):
                item["clip_number"] = index
                item["duration"] = round(float(item["end_time"]) - float(item["start_time"]), 2)
            summary = dict(saved_research.get("summary") or {})
            summary.update({
                "source_duration": cache_duration,
                "scenes_analyzed": int(video_analysis.get("scene_count", 0)),
                "candidates_discovered": len(cached_candidates),
                "candidates_verified": len(cached_candidates),
                "candidate_pool": len(cached_candidates),
                "final_selected": len(cached_selected),
                "current_stage": "complete",
                "research_cache_reused": True,
                "message": (
                    f"Selected {len(cached_selected)} new clips and skipped {len(blocked_ranges)} already clipped"
                    if blocked_ranges else
                    f"Reused saved research and selected {len(cached_selected)} clips from {len(cached_candidates)} verified candidates"
                ),
            })
            if analysis_callback:
                analysis_callback(summary)
            if blocked_ranges:
                emit(
                    "finding_highlights", None,
                    f"Saved research still has {len(cached_candidates)} moments that were not clipped before",
                )
            else:
                emit("finding_highlights", None, f"Reusing saved highlight research · {len(cached_candidates)} verified moments")
            emit("finding_highlights", 100.0, f"Selected {len(cached_selected)} clips from saved research")
            highlights_result = {
                "highlights": cached_selected,
                "candidates": cached_candidates,
                "analysis_summary": summary,
            }

    if highlights_result is None:
        emit("finding_highlights", None, "Preparing transcript for highlight analysis")

        provider_state = {
            "provider": provider_name, "model": model_name, "fell_back": False,
            "machine": selection.get("machine", ""),
            "endpoint": selection.get("endpoint", ""),
            "base_url": selection.get("base_url", ""),
        }

        def transient_provider_error(exc):
            message = str(exc).casefold()
            return any(marker in message for marker in (
                "503", "unavailable", "resource_exhausted", "429", "quota", "rate limit",
                "timed out", "timeout", "high demand", "temporarily unavailable", "connection error",
            ))

        def highlight_llm(prompt):
            try:
                return call_local_llm(
                    prompt, model=provider_state["model"] or ollama_model,
                    cancel_event=cancel_event, provider=provider_state["provider"],
                    base_url=provider_state.get("base_url") or None,
                    activity_callback=activity_callback,
                )
            except Exception as exc:
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("Job cancelled during highlight analysis.") from exc
                if provider_state["provider"] == "ollama" or provider_state["fell_back"]:
                    machine_label = provider_state.get("endpoint") or "Ollama"
                    raise HighlightProviderError(
                        f"{machine_label} {provider_state['model']} could not continue highlight analysis: {str(exc)[:300]}"
                    ) from exc
                if not transient_provider_error(exc):
                    raise HighlightProviderError(
                        f"{provider_state['provider'].title()} could not continue highlight analysis: {str(exc)[:300]}"
                    ) from exc
                fallback = cloud_fallback_machine()
                if fallback.get("available") is False:
                    raise HighlightProviderError(
                        f"{provider_state['provider'].title()} is temporarily unavailable ({str(exc)[:220]}). "
                        "RunPod is stopped in this Windows session, so analysis was not sent to another machine."
                    ) from exc
                fallback_model = selected_text_model(OLLAMA_MODEL)
                from .local.llm import check_ollama
                try:
                    check_ollama(model=fallback_model, base_url=fallback["base_url"])
                except Exception as local_error:
                    raise HighlightProviderError(
                        f"{provider_state['provider'].title()} is temporarily unavailable ({str(exc)[:220]}). "
                        f"RunPod continuation is not ready: {str(local_error)[:300]}"
                    ) from local_error
                previous_provider = provider_state["provider"]
                provider_state.update({
                    "provider": "ollama", "model": fallback_model, "fell_back": True,
                    "machine": fallback["id"], "endpoint": fallback["endpoint"],
                    "base_url": fallback["base_url"],
                })
                selection.update({
                    "provider": "ollama", "model": fallback_model,
                    "machine": fallback["id"], "endpoint": fallback["endpoint"],
                })
                message = (
                    f"{previous_provider.title()} is temporarily unavailable; continuing highlight analysis "
                    f"with RunPod Ollama {fallback_model}. The Windows PC and laptop were not used."
                )
                emit("finding_highlights", None, message)
                if analysis_callback:
                    analysis_callback({"current_stage": "provider_fallback", "message": message,
                                       "fallback_used": True, "fallback_provider": "ollama",
                                       "fallback_model": fallback_model, "fallback_machine": fallback["id"],
                                       "fallback_endpoint": fallback["endpoint"]})
                try:
                    return call_local_llm(
                        prompt, model=fallback_model, cancel_event=cancel_event,
                        provider="ollama", base_url=fallback["base_url"],
                    )
                except Exception as local_error:
                    raise HighlightProviderError(
                        f"RunPod Ollama {fallback_model} could not continue highlight analysis: {str(local_error)[:300]}"
                    ) from local_error

        def save_candidate_checkpoint(candidates, summary, complete=False):
            _write_research_cache(research_cache_path, research_signature, candidates, summary, complete)

        highlights_result = get_highlights(
            transcript,
            num_clips=num_clips,
            llm_fn=highlight_llm,
            anchor_segments=True,
            video_analysis=video_analysis,
            analysis_depth=analysis_depth,
            metrics_callback=analysis_callback,
            progress_callback=lambda p, m: emit("finding_highlights", p, m),
            cancel_event=cancel_event,
            model_label=lambda: f"{provider_state['provider'].upper()} {provider_state['model'] or ollama_model or ''}".strip(),
            existing_candidates=cached_candidates,
            candidate_checkpoint_callback=save_candidate_checkpoint,
            completed_windows=[] if blocked_ranges else (saved_research or {}).get("summary", {}).get("completed_windows", []),
            blocked_ranges=blocked_ranges,
        )
        if provider_state["fell_back"]:
            highlights_result.setdefault("analysis_summary", {})["fallback_used"] = True
            highlights_result["analysis_summary"]["fallback_provider"] = "ollama"
            highlights_result["analysis_summary"]["fallback_model"] = provider_state["model"]
            highlights_result["analysis_summary"]["fallback_machine"] = provider_state["machine"]
            highlights_result["analysis_summary"]["fallback_endpoint"] = provider_state["endpoint"]
    all_highlights: List[Dict] = highlights_result.get("highlights", [])
    research_candidates = highlights_result.get("candidates", all_highlights)
    research_candidates = [
        expanded for item in research_candidates
        if (expanded := ensure_minimum_clip_duration(item, cache_duration, clip_floor)) is not None
    ]
    research_candidates = drop_blocked_clips(research_candidates, blocked_ranges)
    all_highlights = drop_blocked_clips(all_highlights, blocked_ranges)
    if not research_candidates:
        if blocked_ranges:
            raise RuntimeError(
                "Every usable moment in this video was already clipped. There are no new clips left to cut."
            )
        raise RuntimeError("No verified moments could be extended to the required 1-minute clip length.")
    all_highlights = select_diverse_highlights(research_candidates, num_clips, cache_duration)
    highlights_result["candidates"] = research_candidates
    highlights_result["highlights"] = all_highlights
    _write_research_cache(
        research_cache_path, research_signature, research_candidates,
        highlights_result.get("analysis_summary", {}), True,
    )
    if not all_highlights:
        raise RuntimeError(
            "No verifiable highlight moments were found. Try another AI model or a video with clearer speech or visual events."
        )

    top = sorted(all_highlights, key=lambda h: int(h.get("score", 0)), reverse=True)[:num_clips]
    title_model = str(copy_model or "").strip()
    if provider_name == "xai" and title_model and title_model != model_name:
        _write_titles_with_copy_model(
            top, title_model, provider_name, cancel_event, emit,
        )
    print(f"[pipeline/local] cropping {len(top)} of {len(all_highlights)} candidates", flush=True)
    check_cancelled()
    _assign_title_highlights(
        top, provider=provider_name, model=model_name, base_url=text_base_url,
        cancel_event=cancel_event, emit=emit,
    )
    emit("rendering", 0.0, f"Rendering {len(top)} captioned clips")

    shorts = crop_highlights_local(
        source_path,
        top,
        aspect_ratio=aspect_ratio,
        transcript_segments=transcript.get("segments", []),
        captions=captions,
        out_dir=str(work_dir),
        framing=framing,
        caption_position=caption_position,
        caption_highlight_color=caption_highlight_color,
        caption_font_size=caption_font_size,
        caption_font_family=caption_font_family,
        caption_font_style=caption_font_style,
        caption_outline=caption_outline,
        caption_shadow=caption_shadow,
        caption_margin=caption_margin,
        vision_fn=vision_fn,
        cancel_event=cancel_event,
        progress_callback=lambda p, i, n, m: emit("rendering", p, f"Clip {i} of {n}: {m}"),
        branding_settings=branding_settings,
    )

    check_cancelled()
    emit("rendering", 99.0, "Saving final videos and clearing temporary source and transcript files")
    shorts, final_folder = _organize_final_clips(shorts, work_dir, output_root, clip_floor)
    try:
        remember_clipped_ranges(youtube_url, shorts)
    except OSError:
        pass

    summary = dict(highlights_result.get("analysis_summary") or {})
    for key in ("provider", "model", "machine", "endpoint"):
        if selection.get(key):
            summary[key] = selection[key]
    return {
        "mode": "local",
        "source_video_url": None,
        "source_path": source_path,
        "output_folder": str(final_folder),
        "transcript": transcript,
        "video_analysis": video_analysis,
        "highlights": all_highlights,
        "candidates": highlights_result.get("candidates", all_highlights),
        "analysis_summary": summary,
        "shorts": shorts,
        "ai": {key: summary[key] for key in ("provider", "model", "machine", "endpoint") if summary.get(key)},
    }


def _run_api(
    youtube_url: str,
    num_clips: int,
    aspect_ratio: str,
    download_format: str,
    language: Optional[str],
) -> Dict:
    source_url = download_youtube(youtube_url, fmt=download_format)

    transcript = transcribe(source_url, language=language)
    if float(transcript.get("duration", 0) or 0) < MIN_CLIP_SECONDS:
        raise RuntimeError("This source video is shorter than 60 seconds, so it cannot produce clips that meet the 1-minute minimum.")
    if not transcript["segments"]:
        raise RuntimeError(
            "Whisper produced no segments. The video may have no detectable speech."
        )

    highlights_result = get_highlights(transcript, num_clips=num_clips, llm_fn=call_muapi_llm)
    all_highlights: List[Dict] = highlights_result.get("candidates", highlights_result.get("highlights", []))
    all_highlights = [
        expanded for item in all_highlights
        if (expanded := ensure_minimum_clip_duration(item, float(transcript.get("duration", 0)))) is not None
    ]
    all_highlights = select_diverse_highlights(all_highlights, num_clips, float(transcript.get("duration", 0)))
    if not all_highlights:
        raise RuntimeError("Highlight generator returned zero clips.")

    top = sorted(all_highlights, key=lambda h: int(h.get("score", 0)), reverse=True)[:num_clips]
    print(f"[pipeline] cropping {len(top)} of {len(all_highlights)} candidates", flush=True)

    shorts = crop_highlights(source_url, top, aspect_ratio=aspect_ratio)

    return {
        "mode": "api",
        "source_video_url": source_url,
        "transcript": transcript,
        "highlights": all_highlights,
        "shorts": shorts,
    }


def generate_shorts(
    youtube_url: str,
    num_clips: int = 3,
    aspect_ratio: str = "9:16",
    download_format: str = "2160",
    language: Optional[str] = None,
    mode: str = "api",
    captions: bool = False,
    progress_callback: Optional[Callable[[str, Optional[float], str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    ollama_model: Optional[str] = None,
    llm_provider: Optional[str] = None,
    llm_model: Optional[str] = None,
    copy_model: Optional[str] = None,
    framing: str = "full_blur",
    caption_position: str = "bottom",
    caption_highlight_color: str = "yellow",
    caption_font_size: int = 44,
    caption_font_family: str = "DejaVu Sans",
    caption_font_style: str = "bold",
    caption_outline: int = 2,
    caption_shadow: int = 2,
    caption_margin: int = 34,
    output_root: Optional[str] = None,
    analysis_depth: str = "deep",
    analysis_callback=None,
    branding_settings: Optional[Dict] = None,
    ollama_machine: Optional[str] = None,
    ollama_endpoint: Optional[str] = None,
    activity_callback=None,
    vision_model: Optional[str] = None,
    min_clip_seconds: Optional[int] = None,
    clip_source: str = "highlights",
) -> Dict:
    """Run the full pipeline and return a structured result.

    Args:
        youtube_url: source URL.
        num_clips: how many shorts to render.
        aspect_ratio: e.g. "9:16", "1:1".
        download_format: maximum source height ("360" / "480" / "720" / "1080" / "1440" / "2160").
        language: ISO-639-1 to force Whisper language detection.
        mode: "api" (default, MuAPI) or "local" (yt-dlp + faster-whisper +
            OpenAI or Gemini + ffmpeg).

    Returns:
        {
          "mode": "api" | "local",
          "source_video_url": str,   # hosted URL (api) or local path (local)
          "transcript": {...},
          "highlights": [...],       # all candidates ranked
          "shorts": [...],           # top `num_clips` with clip_url / local path
        }
    """
    from .youtube_chapters import normalize_clip_source
    mode = (mode or "api").lower()
    clip_source = normalize_clip_source(clip_source)
    if clip_source != "youtube_chapters" and not 3 <= int(num_clips) <= 15:
        raise ValueError("Choose between 3 and 15 clips.")
    if mode == "local" and clip_source == "youtube_chapters":
        return _run_local(
            youtube_url, num_clips, aspect_ratio, download_format, language,
            captions=captions, progress_callback=progress_callback,
            cancel_event=cancel_event, ollama_model=ollama_model,
            llm_provider=llm_provider, llm_model=llm_model or ollama_model,
            copy_model=copy_model,
            ollama_machine=ollama_machine, ollama_endpoint=ollama_endpoint,
            activity_callback=activity_callback,
            framing=framing,
            caption_position=caption_position,
            caption_highlight_color=caption_highlight_color,
            caption_font_size=caption_font_size,
            caption_font_family=caption_font_family,
            caption_font_style=caption_font_style,
            caption_outline=caption_outline,
            caption_shadow=caption_shadow,
            caption_margin=caption_margin,
            output_root=output_root,
            analysis_depth=analysis_depth,
            analysis_callback=analysis_callback,
            branding_settings=branding_settings,
            vision_model=vision_model,
            min_clip_seconds=min_clip_seconds,
            clip_source=clip_source,
        )
    analysis_depth = str(analysis_depth or "deep").lower()
    if analysis_depth not in {"fast", "balanced", "deep"}:
        raise ValueError("Choose Fast, Balanced, or Deep analysis.")
    if mode == "local":
        provider = (llm_provider or LLM_PROVIDER or "ollama").strip().lower()
        if provider == "openai":
            require_openai_key()
        elif provider == "gemini":
            require_gemini_key()
        elif provider == "xai":
            require_xai_key()
        elif provider == "ollama":
            from .local.llm import check_ollama
            from .ollama_machines import resolve_machine

            machine_spec = resolve_machine(ollama_machine)
            if ollama_endpoint and str(ollama_endpoint).strip() not in {"", machine_spec["endpoint"]}:
                raise ValueError("The selected Ollama endpoint does not match the selected machine.")
            check_ollama(model=llm_model or ollama_model, base_url=machine_spec["base_url"])
        else:
            raise RuntimeError(f"Unknown LLM_PROVIDER={provider!r}. Use 'ollama', 'openai', 'gemini', or 'xai'.")
        return _run_local(
            youtube_url, num_clips, aspect_ratio, download_format, language,
            captions=captions, progress_callback=progress_callback,
            cancel_event=cancel_event, ollama_model=ollama_model,
            llm_provider=provider, llm_model=llm_model or ollama_model,
            copy_model=copy_model,
            ollama_machine=ollama_machine, ollama_endpoint=ollama_endpoint,
            activity_callback=activity_callback,
            framing=framing,
            caption_position=caption_position,
            caption_highlight_color=caption_highlight_color,
            caption_font_size=caption_font_size,
            caption_font_family=caption_font_family,
            caption_font_style=caption_font_style,
            caption_outline=caption_outline,
            caption_shadow=caption_shadow,
            caption_margin=caption_margin,
            output_root=output_root,
            analysis_depth=analysis_depth,
            analysis_callback=analysis_callback,
            branding_settings=branding_settings,
            vision_model=vision_model,
            min_clip_seconds=min_clip_seconds,
        )
    if mode == "api":
        require_api_key()
        return _run_api(youtube_url, num_clips, aspect_ratio, download_format, language)
    raise ValueError(f"Unknown mode: {mode!r}. Use 'api' or 'local'.")
