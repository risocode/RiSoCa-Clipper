"""Local transcription via faster-whisper.

Reads a local media file and returns the same shape the highlight generator
expects: {duration, segments[start, end, text]}.
"""
import json
import os
import re
from pathlib import Path
from typing import Callable, Dict, Optional

from ..config import LOCAL_OUTPUT_DIR, LOCAL_WHISPER_DEVICE, LOCAL_WHISPER_MODEL


def _transcript_cache_path(media_path: str, cache_dir: Optional[str] = None) -> Path:
    """Return the .srt cache path for a media file."""
    cache_root = Path(cache_dir or LOCAL_OUTPUT_DIR)
    cache_root.mkdir(parents=True, exist_ok=True)
    stem = Path(media_path).stem
    # Resolution-specific download filenames share the transcript cached for
    # the same YouTube ID; audio content does not change with video quality.
    stem = re.sub(r"_\d+p$", "", stem)
    return cache_root / (stem + ".srt")


def _word_transcript_cache_path(media_path: str, cache_dir: Optional[str] = None) -> Path:
    """Return the richer JSON cache that preserves word-level timings."""
    cache_root = Path(cache_dir or LOCAL_OUTPUT_DIR)
    cache_root.mkdir(parents=True, exist_ok=True)
    stem = Path(media_path).stem
    stem = re.sub(r"_\d+p$", "", stem)
    return cache_root / (stem + ".transcript.json")


def _format_srt_timestamp(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _parse_srt_timestamp(value: str) -> float:
    match = re.fullmatch(r"(\d{2}):(\d{2}):(\d{2}),(\d{3})", value.strip())
    if not match:
        raise ValueError(f"Invalid SRT timestamp: {value!r}")
    hours, minutes, seconds, millis = map(int, match.groups())
    return hours * 3600 + minutes * 60 + seconds + (millis / 1000.0)


def _write_srt_cache(media_path: str, transcript: Dict, cache_dir: Optional[str] = None) -> Path:
    cache_path = _transcript_cache_path(media_path, cache_dir=cache_dir)
    lines = []
    for idx, segment in enumerate(transcript.get("segments", []), start=1):
        start = _format_srt_timestamp(float(segment["start"]))
        end = _format_srt_timestamp(float(segment["end"]))
        text = str(segment.get("text", "")).strip().replace("\r", "").replace("\n", " ")
        lines.append(str(idx))
        lines.append(f"{start} --> {end}")
        lines.append(text)
        lines.append("")

    cache_path.write_text("\n".join(lines), encoding="utf-8")
    return cache_path


def _load_srt_cache(cache_path: Path) -> Dict:
    content = cache_path.read_text(encoding="utf-8-sig").strip()
    if not content:
        return {"duration": 0.0, "segments": []}

    segments = []
    for block in re.split(r"\n\s*\n", content):
        lines = [line.strip("\ufeff") for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        if "-->" not in lines[0] and len(lines) > 1 and "-->" in lines[1]:
            lines = lines[1:]
        if not lines or "-->" not in lines[0]:
            continue
        start_raw, end_raw = [part.strip() for part in lines[0].split("-->", 1)]
        text = "\n".join(lines[1:]).strip()
        segments.append(
            {
                "start": _parse_srt_timestamp(start_raw),
                "end": _parse_srt_timestamp(end_raw),
                "text": text,
            }
        )

    duration = segments[-1]["end"] if segments else 0.0
    return {"duration": duration, "segments": segments}


def _load_word_transcript_cache(cache_path: Path) -> Dict:
    value = json.loads(cache_path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or not isinstance(value.get("segments"), list):
        raise ValueError("Invalid transcript cache")
    return value


def _has_word_timing_cache(transcript: Dict) -> bool:
    if transcript.get("word_timestamps_requested"):
        return True
    return any(segment.get("words") for segment in transcript.get("segments", []))


def _resolve_device() -> str:
    if LOCAL_WHISPER_DEVICE != "auto":
        return LOCAL_WHISPER_DEVICE
    try:
        import torch  # type: ignore
        if torch.cuda.is_available():
            # Test that CUDA actually works (catches missing cuBLAS/cuDNN libs)
            torch.zeros(1, device="cuda")
            return "cuda"
    except (ImportError, OSError, RuntimeError):
        pass
    return "cpu"


def transcribe_local(
    media_path: str, language: Optional[str] = None,
    progress_callback: Optional[Callable[[Optional[float], str], None]] = None,
    cancel_event=None,
    cache_dir: Optional[str] = None,
) -> Dict:
    """Run faster-whisper and cache both readable SRT and word-timed JSON."""
    cache_path = _transcript_cache_path(media_path, cache_dir=cache_dir)
    word_cache_path = _word_transcript_cache_path(media_path, cache_dir=cache_dir)
    if cache_path.exists() or word_cache_path.exists():
        source_mtime = os.path.getmtime(media_path)
        source_stem = Path(media_path).stem
        is_resolution_variant = bool(re.match(r"source_.+_\d+p$", source_stem))
        same_transcript_source = cache_path.stem == re.sub(r"_\d+p$", "", source_stem)
        cached_paths = [path for path in (cache_path, word_cache_path) if path.exists()]
        cache_mtime = max((path.stat().st_mtime for path in cached_paths), default=0.0)
        cache_is_current = same_transcript_source and (
            cache_mtime >= source_mtime or is_resolution_variant
        )
        if cache_is_current and word_cache_path.exists():
            try:
                cached = _load_word_transcript_cache(word_cache_path)
            except (OSError, ValueError, json.JSONDecodeError):
                cached = {"duration": 0.0, "segments": []}
            if cached["segments"] and cached["duration"] > 0 and _has_word_timing_cache(cached):
                print(f"[transcribe/local] reusing word-timed transcript: {word_cache_path}", flush=True)
                if progress_callback:
                    progress_callback(100.0, "Reused word-timed transcript")
                print(
                    f"[transcribe/local] {len(cached['segments'])} cached segments, "
                    f"{cached['duration']:.0f}s of audio",
                    flush=True,
                )
                return cached

        if cache_is_current and cache_path.exists():
            print(f"[transcribe/local] checking cached transcript: {cache_path}", flush=True)
            cached = _load_srt_cache(cache_path)
            # Treat empty cache as invalid (likely from a failed/partial run) — delete and re-transcribe
            if not cached["segments"] or cached["duration"] <= 0.0:
                print(f"[transcribe/local] cache is empty/invalid, deleting: {cache_path}", flush=True)
                cache_path.unlink(missing_ok=True)
            else:
                print(
                    "[transcribe/local] old cache has phrase timings only; "
                    "refreshing once to get word timings",
                    flush=True,
                )

    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "faster-whisper is required for --mode local. Install it with:\n"
            "    pip install -r requirements-local.txt"
        ) from e

    device = _resolve_device()
    compute_type = "float16" if device == "cuda" else "int8"
    print(f"[transcribe/local] faster-whisper model={LOCAL_WHISPER_MODEL} device={device}", flush=True)

    from ..config import LOCAL_WHISPER_VAD_FILTER, LOCAL_WHISPER_VAD_PARAMETERS

    model = WhisperModel(LOCAL_WHISPER_MODEL, device=device, compute_type=compute_type)

    transcribe_kwargs = {
        "audio": media_path,
        "language": language,
        "beam_size": 5,
        "condition_on_previous_text": False,
        "word_timestamps": True,
    }
    if LOCAL_WHISPER_VAD_FILTER:
        transcribe_kwargs["vad_filter"] = True
        transcribe_kwargs["vad_parameters"] = LOCAL_WHISPER_VAD_PARAMETERS
    else:
        transcribe_kwargs["vad_filter"] = False

    segments_iter, info = model.transcribe(**transcribe_kwargs)

    segments = []
    for s in segments_iter:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Job cancelled during transcription.")
        words = []
        for word in getattr(s, "words", None) or []:
            word_text = str(getattr(word, "word", "") or "")
            if not word_text.strip():
                continue
            words.append({
                "start": float(word.start),
                "end": float(word.end),
                "word": word_text,
            })
        segments.append({
            "start": float(s.start),
            "end": float(s.end),
            "text": (s.text or "").strip(),
            "words": words,
        })
        if progress_callback and getattr(info, "duration", 0):
            progress_callback(
                min(99.0, float(s.end) / float(info.duration) * 100),
                f"Transcribed through {float(s.end) / 60:.1f} minutes",
            )

    duration = float(getattr(info, "duration", 0.0)) or (segments[-1]["end"] if segments else 0.0)
    print(f"[transcribe/local] {len(segments)} segments, {duration:.0f}s of audio", flush=True)
    transcript = {"duration": duration, "segments": segments, "word_timestamps_requested": True}
    _write_srt_cache(media_path, transcript, cache_dir=cache_dir)
    temp_cache_path = word_cache_path.with_name(word_cache_path.name + ".tmp")
    temp_cache_path.write_text(json.dumps(transcript, ensure_ascii=False), encoding="utf-8")
    temp_cache_path.replace(word_cache_path)
    print(f"[transcribe/local] wrote word-timed cache: {word_cache_path}", flush=True)
    if progress_callback:
        progress_callback(100.0, f"Word-timed transcript ready ({len(segments)} speech segments)")
    return transcript
