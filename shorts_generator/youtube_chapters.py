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


def save_markers(path: Path, chapters: list, captions: list, title: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"chapters": chapters, "captions": captions, "title": " ".join(str(title or "").split())}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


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


_NUMBER_LABELS = {"chapter", "part", "clip", "episode", "ep", "video", "untitled"}


def title_word_count(title: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", str(title or "")))


def chapter_needs_generated_title(title: str) -> bool:
    """A title on the video is 5, 6, or 7 words. A shorter label is not a title."""
    count = title_word_count(title)
    if not 5 <= count <= 7:
        return True
    words = re.findall(r"[A-Za-z0-9']+", str(title or ""))
    meaningful = [
        word for word in words
        if re.search(r"[A-Za-z]{3,}", word) and word.casefold() not in _NUMBER_LABELS
    ]
    return not meaningful


def chapter_passage(segments: list[dict], start: float, end: float) -> str:
    """Spoken lines that fall inside one chapter."""
    lines = []
    for segment in segments or []:
        try:
            seg_start = float(segment.get("start") or 0)
            seg_end = float(segment.get("end") or seg_start)
        except (TypeError, ValueError):
            continue
        if seg_end <= start or seg_start >= end:
            continue
        line = " ".join(str(segment.get("text") or "").split())
        if line:
            lines.append(line)
    return " ".join(lines)[:2500]


def chapter_copy_prompt(passage: str) -> str:
    return (
        "Write the on-video title and the description for one chapter. Use only the transcript below. "
        "Return one JSON object and nothing else, with keys title and description.\n"
        "title: one hook of 5, 6, or 7 words. A title of 1, 2, 3, or 4 words is not accepted. No slash, no hashtags, and do not use a number as the title.\n"
        "description: two or three sentences about what happens in this chapter.\n\n"
        f"Transcript:\n{passage}"
    )


def apply_generated_chapter_copy(highlight: dict, raw: str) -> bool:
    """Use a model answer only when the title is real words, not a number."""
    from .highlights import _format_hook_title, _parse_json_loose

    parsed = _parse_json_loose(str(raw or ""))
    if not isinstance(parsed, dict):
        return False
    title = _format_hook_title(str(parsed.get("title") or ""))
    description = " ".join(str(parsed.get("description") or "").split())
    if chapter_needs_generated_title(title) or not description:
        return False
    highlight["title"] = title
    highlight["hook_title"] = title
    highlight["description"] = description[:500]
    highlight["hook_sentence"] = description[:240]
    return True


def fallback_chapter_copy(highlight: dict, passage: str) -> bool:
    """Build a word title from the chapter transcript when the model does not."""
    from .highlights import _format_hook_title

    words = re.findall(r"[A-Za-z][A-Za-z']{2,}", passage or "")
    title = _format_hook_title(" ".join(words[:7]))
    if chapter_needs_generated_title(title):
        return False
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", passage) if part.strip()]
    description = " ".join(sentences[:2])[:500] or passage[:500]
    highlight["title"] = title
    highlight["hook_title"] = title
    highlight["description"] = description
    highlight["hook_sentence"] = description[:240]
    return True


def fill_missing_chapter_copy(highlights: list[dict], segments: list[dict], ask=None) -> int:
    """Replace a blank or numbered chapter label with a title and description from its transcript."""
    filled = 0
    for item in highlights:
        if not chapter_needs_generated_title(item.get("hook_title") or item.get("title")):
            continue
        passage = chapter_passage(segments, float(item.get("start_time") or 0), float(item.get("end_time") or 0))
        if not passage:
            continue
        applied = False
        if ask is not None:
            try:
                applied = apply_generated_chapter_copy(item, ask(chapter_copy_prompt(passage)))
            except Exception as exc:
                if "cancel" in str(exc).lower():
                    raise
                applied = False
        if not applied:
            applied = fallback_chapter_copy(item, passage)
        if applied:
            filled += 1
    return filled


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
    return {"chapters": chapters, "captions": captions, "title": " ".join(str((info or {}).get("title") or "").split())}


def fetch_markers(video_url: str) -> dict:
    """Read chapters and the English caption track without downloading the video."""
    from .local.downloader import _import_ytdlp

    yt_dlp = _import_ytdlp()
    options = {"quiet": True, "no_warnings": True, "skip_download": True, "js_runtimes": {"node": {}}}
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(video_url, download=False)
    return markers_from_info(info or {})
