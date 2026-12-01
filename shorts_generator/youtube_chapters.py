"""Turn YouTube's own chapters into shorts, without a highlight search."""
import json
import re
import urllib.request
from pathlib import Path
from typing import Optional


NO_CHAPTERS_MESSAGE = "This video has no YouTube chapters. Find moments can still be used."
CAPTION_MISSING_NOTE = "YouTube did not provide captions for this video, so this short has no burned captions."
MIN_CHAPTER_SECONDS = 3.0


def normalize_clip_source(value) -> str:
    source = str(value or "highlights").strip().lower()
    if source not in {"highlights", "youtube_chapters"}:
        raise ValueError("Choose Find moments or YouTube chapters.")
    return source


def marker_path(out_dir: str, video_id: str) -> Path:
    return Path(out_dir) / f"source_{video_id}_chapters.json"


def save_markers(path: Path, chapters: list, captions: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"chapters": chapters, "captions": captions}, ensure_ascii=False),
        encoding="utf-8",
    )


def load_markers(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def usable_chapters(raw, duration: Optional[float] = None) -> list[dict]:
    """Keep each real chapter's own start and end. A last chapter may omit its end."""
    chapters = []
    rows = [item for item in (raw or []) if isinstance(item, dict)]
    for index, item in enumerate(rows):
        try:
            start = float(item.get("start_time"))
        except (TypeError, ValueError):
            continue
        end_value = item.get("end_time")
        if end_value is None and index + 1 < len(rows):
            try:
                end_value = rows[index + 1].get("start_time")
            except AttributeError:
                end_value = None
        if end_value is None and duration is not None:
            end_value = duration
        try:
            end = float(end_value)
        except (TypeError, ValueError):
            continue
        if end - start < MIN_CHAPTER_SECONDS:
            continue
        title = " ".join(str(item.get("title") or "").split()).strip() or "Chapter"
        chapters.append({
            "start_time": round(start, 3),
            "end_time": round(end, 3),
            "title": title[:100],
        })
    chapters.sort(key=lambda chapter: chapter["start_time"])
    return chapters


def highlights_from_chapters(chapters: list[dict], *, captions_missing: bool = False) -> list[dict]:
    """One highlight per chapter, in YouTube's order. The form's clip count is not used."""
    if not chapters:
        raise RuntimeError(NO_CHAPTERS_MESSAGE)
    highlights = []
    for chapter in chapters:
        title = chapter["title"]
        highlights.append({
            "title": title,
            "hook_title": title,
            "start_time": chapter["start_time"],
            "end_time": chapter["end_time"],
            "duration": round(chapter["end_time"] - chapter["start_time"], 2),
            "score": 90,
            "reason_selected": "YouTube chapter",
            "description": CAPTION_MISSING_NOTE if captions_missing else "YouTube chapter",
        })
    return highlights


def parse_caption_text(payload: str, kind: str) -> list[dict]:
    """Read a YouTube json3 or WebVTT caption track into timed lines."""
    text = str(payload or "").lstrip("\ufeff")
    if kind == "json3":
        return _parse_json3(text)
    return _parse_vtt(text)


def _parse_json3(payload: str) -> list[dict]:
    try:
        events = json.loads(payload).get("events") or []
    except (ValueError, TypeError, AttributeError):
        return []
    cues = []
    for event in events:
        if not isinstance(event, dict):
            continue
        try:
            start = float(event.get("tStartMs") or 0) / 1000
            duration = float(event.get("dDurationMs") or 0) / 1000
        except (TypeError, ValueError):
            continue
        words = []
        for piece in event.get("segs") or []:
            if isinstance(piece, dict):
                words.append(str(piece.get("utf8") or ""))
        line = " ".join("".join(words).split()).strip()
        if line and duration > 0:
            cues.append({"start": round(start, 3), "end": round(start + duration, 3), "text": line})
    return cues


def _parse_vtt(payload: str) -> list[dict]:
    cues = []
    stamp = re.compile(
        r"(?:(\d+):)?(\d{2}):(\d{2})[.](\d{3})\s+-->\s+(?:(\d+):)?(\d{2}):(\d{2})[.](\d{3})"
    )
    lines = payload.splitlines()
    index = 0
    while index < len(lines):
        match = stamp.search(lines[index])
        if not match:
            index += 1
            continue
        start = _stamp_seconds(match.group(1), match.group(2), match.group(3), match.group(4))
        end = _stamp_seconds(match.group(5), match.group(6), match.group(7), match.group(8))
        index += 1
        text_lines = []
        while index < len(lines) and lines[index].strip():
            text_lines.append(re.sub(r"<[^>]+>", "", lines[index]))
            index += 1
        line = " ".join(" ".join(text_lines).split()).strip()
        if line and end > start:
            cues.append({"start": round(start, 3), "end": round(end, 3), "text": line})
    return cues


def _stamp_seconds(hours, minutes, seconds, millis) -> float:
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + int(millis) / 1000


def caption_segments(cues: list[dict]) -> list[dict]:
    return [
        {"start": float(cue["start"]), "end": float(cue["end"]), "text": str(cue["text"])}
        for cue in cues
        if cue.get("text")
    ]


def chapter_spoken_lines(segments: list, start: float, end: float) -> list[str]:
    """Spoken lines whose timing overlaps one chapter."""
    lines = []
    try:
        window_start = float(start)
        window_end = float(end)
    except (TypeError, ValueError):
        return lines
    for segment in segments or []:
        if not isinstance(segment, dict):
            continue
        try:
            seg_start = float(segment.get("start", 0))
            seg_end = float(segment.get("end", 0))
        except (TypeError, ValueError):
            continue
        if seg_end <= window_start or seg_start >= window_end:
            continue
        text = " ".join(str(segment.get("text") or "").split())
        if text and text not in lines:
            lines.append(text)
    return lines


def _english_caption_url(info: dict) -> tuple[str, str]:
    for bucket in ("subtitles", "automatic_captions"):
        tracks = (info or {}).get(bucket) or {}
        if not isinstance(tracks, dict):
            continue
        for lang, formats in tracks.items():
            if not str(lang).lower().startswith("en") or not isinstance(formats, list):
                continue
            by_ext = {
                item.get("ext"): item for item in formats
                if isinstance(item, dict) and item.get("url")
            }
            for ext in ("json3", "vtt"):
                if ext in by_ext:
                    return ext, str(by_ext[ext]["url"])
    return "", ""


def _download_caption_text(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "RiSoCaClipper"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read().decode("utf-8", errors="replace")


def chapters_from_info(info: dict) -> list[dict]:
    return [
        {
            "start_time": item.get("start_time"),
            "end_time": item.get("end_time"),
            "title": item.get("title") or "",
        }
        for item in (info or {}).get("chapters") or []
        if isinstance(item, dict)
    ]


def markers_from_info(info: dict) -> dict:
    chapters = chapters_from_info(info)
    kind, url = _english_caption_url(info or {})
    captions = []
    if url:
        try:
            captions = parse_caption_text(_download_caption_text(url), kind)
        except (OSError, ValueError, TimeoutError):
            captions = []
    return {"chapters": chapters, "captions": captions}


def fetch_markers(video_url: str) -> dict:
    """Read chapters and the English caption track without downloading the video."""
    from .local.downloader import _import_ytdlp

    yt_dlp = _import_ytdlp()
    options = {"quiet": True, "no_warnings": True, "skip_download": True, "js_runtimes": {"node": {}}}
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(video_url, download=False)
    return markers_from_info(info or {})
