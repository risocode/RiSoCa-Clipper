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
    OLLAMA_VISION_MODEL, require_api_key, require_gemini_key, require_openai_key,
)
from .ai_resources import AI_TEMP_DIR, CACHE_VISION, selected_text_model, selected_vision_model
from .downloader import download_youtube
from .highlights import (
    HIGHLIGHT_PROMPT_VERSION, MIN_CLIP_SECONDS, HighlightProviderError, call_muapi_llm,
    ensure_minimum_clip_duration, get_highlights,
)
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
            framing=framing, caption_position=caption_position,
            caption_highlight_color=caption_highlight_color,
            caption_font_size=caption_font_size, caption_font_family=caption_font_family,
            caption_font_style=caption_font_style, caption_outline=caption_outline,
            caption_shadow=caption_shadow,
            caption_margin=caption_margin,
            analysis_depth=analysis_depth,
            analysis_callback=analysis_callback,
            branding_settings=branding_settings,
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


def _research_cache_signature(transcript: Dict, video_analysis: Dict, provider: str, model: str, depth: str) -> Dict:
    """Fingerprint grounded evidence so another provider can continue saved research."""
    def fingerprint(value: Dict) -> str:
        packed = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(packed.encode("utf-8")).hexdigest()

    # Bind cached candidates to the active model and prompt revision so
    # changing AI choices cannot silently reuse different model output.
    transient_detail_keys = {"warnings", "samples", "audio_samples", "sample_frames", "vision_frame_paths", "vision_frame_times"}
    stable_video_analysis = {key: value for key, value in video_analysis.items() if key not in transient_detail_keys}
    return {
        "version": 4,
        "prompt_version": HIGHLIGHT_PROMPT_VERSION,
        "provider": str(provider or "ollama").strip().lower(),
        "model": str(model or "").strip(),
        "depth": str(depth or "deep").strip().lower(),
        "transcript_sha256": fingerprint(transcript),
        "video_analysis_sha256": fingerprint(stable_video_analysis),
    }


def _load_research_cache(path: Path, signature: Dict, duration: float) -> Optional[Dict]:
    try:
        if not path.is_file() or path.is_symlink():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("owner") != "risoca-ai-clipper" or payload.get("signature") != signature:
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


def _organize_final_clips(shorts: List[Dict], work_dir: Path, output_root: Path) -> tuple[List[Dict], Path]:
    usable = [
        clip for clip in shorts
        if (not clip.get("error") and clip.get("clip_url") and Path(clip["clip_url"]).is_file()
            and float(clip.get("end_time", 0)) - float(clip.get("start_time", 0)) >= MIN_CLIP_SECONDS)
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
    title = _safe_folder_part(best.get("title", ""), "AI Selected Clips")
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
) -> Dict:
    from .local.clipper import crop_highlights_local, probe_video
    from .local.downloader import download_youtube_local
    from .local.llm import call_local_llm, call_ollama_vision
    from .local.transcriber import transcribe_local
    from .local.video_analysis import analyze_video_structure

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
    if source_duration < MIN_CLIP_SECONDS:
        raise RuntimeError("This source video is shorter than 60 seconds, so it cannot produce clips that meet the 1-minute minimum.")
    emit("analyzing_video", 0.0, "Analyzing scenes, visual activity, and audio events")
    vision_fn = None
    vision_warning = None
    vision_model = selected_vision_model(OLLAMA_VISION_MODEL)
    if vision_model:
        try:
            from .local.llm import check_ollama
            check_ollama(model=vision_model)
            def vision_fn(prompt, images):
                return call_ollama_vision(prompt, images, model=vision_model)
            vision_fn.cache_key = vision_model
        except RuntimeError as exc:
            vision_warning = f"Optional local vision model is unavailable: {exc}"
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
    provider_name = str(llm_provider or "ollama").strip().lower()
    model_name = str(llm_model or ollama_model or "").strip()
    research_signature = _research_cache_signature(
        transcript, video_analysis, provider_name, model_name, analysis_depth,
    )
    research_cache_path = cache_dir / f"highlight-research-{str(analysis_depth).lower()}.json"
    saved_research = _load_research_cache(
        research_cache_path, research_signature, float(transcript.get("duration", 0)),
    )
    cached_candidates = saved_research.get("candidates", []) if saved_research else []
    highlights_result = None
    cache_duration = float(transcript.get("duration", 0))
    if saved_research:
        cached_candidates = [
            expanded for item in cached_candidates
            if (expanded := ensure_minimum_clip_duration(item, cache_duration)) is not None
        ]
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
                "message": f"Reused saved research and selected {len(cached_selected)} clips from {len(cached_candidates)} verified candidates",
            })
            if analysis_callback:
                analysis_callback(summary)
            emit("finding_highlights", None, f"Reusing saved highlight research · {len(cached_candidates)} verified moments")
            emit("finding_highlights", 100.0, f"Selected {len(cached_selected)} clips from saved research")
            highlights_result = {
                "highlights": cached_selected,
                "candidates": cached_candidates,
                "analysis_summary": summary,
            }

    if highlights_result is None:
        emit("finding_highlights", None, "Preparing transcript for highlight analysis")

        provider_state = {"provider": provider_name, "model": model_name, "fell_back": False}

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
                )
            except Exception as exc:
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("Job cancelled during highlight analysis.") from exc
                if provider_state["provider"] == "ollama" or provider_state["fell_back"]:
                    raise HighlightProviderError(
                        f"Local Ollama {provider_state['model']} could not continue highlight analysis: {str(exc)[:300]}"
                    ) from exc
                if not transient_provider_error(exc):
                    raise HighlightProviderError(
                        f"{provider_state['provider'].title()} could not continue highlight analysis: {str(exc)[:300]}"
                    ) from exc
                fallback_model = selected_text_model(OLLAMA_MODEL)
                from .local.llm import check_ollama
                try:
                    check_ollama(model=fallback_model)
                except Exception as local_error:
                    raise HighlightProviderError(
                        f"{provider_state['provider'].title()} is temporarily unavailable ({str(exc)[:220]}). "
                        f"Local continuation is not ready: {str(local_error)[:300]}"
                    ) from local_error
                previous_provider = provider_state["provider"]
                provider_state.update({"provider": "ollama", "model": fallback_model, "fell_back": True})
                message = (
                    f"{previous_provider.title()} is temporarily unavailable; continuing highlight analysis "
                    f"with local Ollama {fallback_model}. The saved source, transcript, and video scan are reused."
                )
                emit("finding_highlights", None, message)
                if analysis_callback:
                    analysis_callback({"current_stage": "provider_fallback", "message": message,
                                       "fallback_used": True, "fallback_provider": "ollama",
                                       "fallback_model": fallback_model})
                try:
                    return call_local_llm(prompt, model=fallback_model, cancel_event=cancel_event, provider="ollama")
                except Exception as local_error:
                    raise HighlightProviderError(
                        f"Local Ollama {fallback_model} could not continue highlight analysis: {str(local_error)[:300]}"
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
            completed_windows=(saved_research or {}).get("summary", {}).get("completed_windows", []),
        )
        if provider_state["fell_back"]:
            highlights_result.setdefault("analysis_summary", {})["fallback_used"] = True
            highlights_result["analysis_summary"]["fallback_provider"] = "ollama"
            highlights_result["analysis_summary"]["fallback_model"] = provider_state["model"]
    all_highlights: List[Dict] = highlights_result.get("highlights", [])
    research_candidates = highlights_result.get("candidates", all_highlights)
    research_candidates = [
        expanded for item in research_candidates
        if (expanded := ensure_minimum_clip_duration(item, cache_duration)) is not None
    ]
    if not research_candidates:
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
    print(f"[pipeline/local] cropping {len(top)} of {len(all_highlights)} candidates", flush=True)
    check_cancelled()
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
    shorts, final_folder = _organize_final_clips(shorts, work_dir, output_root)

    return {
        "mode": "local",
        "source_video_url": None,
        "source_path": source_path,
        "output_folder": str(final_folder),
        "transcript": transcript,
        "video_analysis": video_analysis,
        "highlights": all_highlights,
        "candidates": highlights_result.get("candidates", all_highlights),
        "analysis_summary": highlights_result.get("analysis_summary", {}),
        "shorts": shorts,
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
    mode = (mode or "api").lower()
    if not 3 <= int(num_clips) <= 15:
        raise ValueError("Choose between 3 and 15 clips.")
    analysis_depth = str(analysis_depth or "deep").lower()
    if analysis_depth not in {"fast", "balanced", "deep"}:
        raise ValueError("Choose Fast, Balanced, or Deep analysis.")
    if mode == "local":
        provider = (llm_provider or LLM_PROVIDER or "ollama").strip().lower()
        if provider == "openai":
            require_openai_key()
        elif provider == "gemini":
            require_gemini_key()
        elif provider == "ollama":
            from .local.llm import check_ollama

            check_ollama(model=llm_model or ollama_model)
        else:
            raise RuntimeError(f"Unknown LLM_PROVIDER={provider!r}. Use 'ollama', 'openai', or 'gemini'.")
        return _run_local(
            youtube_url, num_clips, aspect_ratio, download_format, language,
            captions=captions, progress_callback=progress_callback,
            cancel_event=cancel_event, ollama_model=ollama_model,
            llm_provider=provider, llm_model=llm_model or ollama_model,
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
        )
    if mode == "api":
        require_api_key()
        return _run_api(youtube_url, num_clips, aspect_ratio, download_format, language)
    raise ValueError(f"Unknown mode: {mode!r}. Use 'api' or 'local'.")
