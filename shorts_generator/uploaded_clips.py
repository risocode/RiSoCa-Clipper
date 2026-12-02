"""Remember clips that were already sent to YouTube.

The record lives with the other saved settings. A later Schedule click
uses it to skip a clip that already has a YouTube video, including after
the dashboard restarts.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from .ai_resources import AI_CONFIG_DIR
from .clipped_ranges import ranges_conflict, source_key


_LOCK = threading.Lock()
_LEDGER = "uploaded-clips.json"
_SEEDED = False


def match_upload(
    *,
    source: str = "",
    start=None,
    end=None,
    file_path: str = "",
    channel_id: str = "",
    ledger_path: Optional[Path] = None,
) -> Optional[Dict]:
    """Return the saved upload when this clip was already sent to this channel."""
    with _LOCK:
        clips = list(_read(ledger_path).get("clips") or [])
    return _find(clips, source=source, start=start, end=end, file_path=file_path, channel_id=channel_id)


def remember_upload(
    *,
    source: str = "",
    start=None,
    end=None,
    file_path: str = "",
    video_id: str = "",
    title: str = "",
    publish_at: str = "",
    channel_id: str = "",
    ledger_path: Optional[Path] = None,
) -> Optional[Dict]:
    """Save one successful YouTube upload. The same clip can be sent once per channel."""
    video_id = str(video_id or "").strip()
    if not video_id:
        return None
    record = _record(source, start, end, file_path, video_id, title, publish_at, channel_id)
    if record is None:
        return None
    with _LOCK:
        payload = _read(ledger_path)
        clips = [item for item in payload.get("clips") or [] if isinstance(item, dict)]
        existing = _find(clips, source=source, start=start, end=end, file_path=file_path, channel_id=channel_id)
        if existing:
            existing.update({key: value for key, value in record.items() if value})
            saved = existing
        else:
            clips.append(record)
            saved = record
        payload["clips"] = clips
        _write(payload, ledger_path)
        return dict(saved)


def seed_uploaded_clips(
    history_dir: Optional[Path] = None,
    output_roots: Iterable[Path] = (),
    *,
    ledger_path: Optional[Path] = None,
) -> int:
    """Pull video ids already written into History or upload packages."""
    global _SEEDED
    if ledger_path is None and _SEEDED:
        return 0
    found = []
    if history_dir and Path(history_dir).is_dir():
        for path in Path(history_dir).glob("*.json"):
            if path.name == "index.json":
                continue
            found.extend(_from_history_file(path))
    for root in output_roots:
        root = Path(root)
        if not root.is_dir():
            continue
        for path in root.rglob("upload_metadata.json"):
            found.extend(_from_package(path))
    added = 0
    for item in found:
        before = match_upload(ledger_path=ledger_path, channel_id=str(item.get("channel_id") or "default"), **{key: item.get(key, "") for key in ("source", "start", "end", "file_path")})
        saved = remember_upload(ledger_path=ledger_path, **item)
        if saved and not before:
            added += 1
    if ledger_path is None:
        _SEEDED = True
    return added


def _record(source, start, end, file_path, video_id, title, publish_at, channel_id="") -> Optional[Dict]:
    file_key = _file_key(file_path)
    try:
        start_value = round(float(start), 2)
        end_value = round(float(end), 2)
    except (TypeError, ValueError):
        start_value, end_value = None, None
    if not file_key and (start_value is None or end_value is None or end_value <= start_value):
        return None
    return {
        "source": source_key(str(source or "")),
        "start": start_value,
        "end": end_value,
        "file_path": file_key,
        "youtube_video_id": str(video_id).strip(),
        "title": str(title or "")[:100],
        "publish_at": str(publish_at or ""),
        "channel_id": str(channel_id or "default") or "default",
    }


def _same_channel(item: Dict, channel_id: str) -> bool:
    return str(item.get("channel_id") or "default") == (str(channel_id or "default") or "default")


def _find(clips: List[Dict], *, source: str, start, end, file_path: str, channel_id: str = "") -> Optional[Dict]:
    file_key = _file_key(file_path)
    key = source_key(str(source or ""))
    try:
        start_value = float(start)
        end_value = float(end)
    except (TypeError, ValueError):
        start_value = end_value = None
    for item in clips:
        if not _same_channel(item, channel_id):
            continue
        if file_key and item.get("file_path") == file_key and item.get("youtube_video_id"):
            return item
        if start_value is None or not item.get("youtube_video_id"):
            continue
        if item.get("source") != key:
            continue
        if ranges_conflict(start_value, end_value, [item]):
            return item
    return None


def _file_key(file_path: str) -> str:
    text = str(file_path or "").strip()
    if not text:
        return ""
    try:
        return str(Path(text).resolve()).casefold()
    except OSError:
        return text.casefold()


def _from_history_file(path: Path) -> List[Dict]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    job = payload.get("job") if isinstance(payload, dict) else None
    if not isinstance(job, dict):
        return []
    source = str((job.get("options") or {}).get("url") or "")
    shorts = (job.get("result") or {}).get("shorts") or []
    return _records_from_shorts(source, shorts)


def _from_package(path: Path) -> List[Dict]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    if not isinstance(payload, dict):
        return []
    source = str(payload.get("source_url") or "")
    folder = path.parent
    records = []
    for item in payload.get("clips") or []:
        if not isinstance(item, dict) or not str(item.get("youtube_video_id") or "").strip():
            continue
        name = Path(str(item.get("file") or "")).name
        records.append({
            "source": source,
            "start": item.get("start_seconds"),
            "end": item.get("end_seconds"),
            "file_path": str(folder / name) if name else "",
            "video_id": item.get("youtube_video_id"),
            "title": item.get("title") or "",
            "publish_at": item.get("publish_at") or "",
            "channel_id": item.get("channel_id") or "default",
        })
    return records


def _records_from_shorts(source: str, shorts) -> List[Dict]:
    records = []
    for clip in shorts or []:
        if not isinstance(clip, dict):
            continue
        metadata = clip.get("upload_metadata") or {}
        uploads = metadata.get("youtube_uploads") if isinstance(metadata.get("youtube_uploads"), dict) else {}
        found = []
        legacy_id = str(metadata.get("youtube_video_id") or "").strip()
        if legacy_id:
            found.append(("default", legacy_id, metadata.get("publish_at") or ""))
        for channel_id, record in uploads.items():
            if not isinstance(record, dict):
                continue
            video_id = str(record.get("youtube_video_id") or "").strip()
            if video_id and all(video_id != item[1] or channel_id != item[0] for item in found):
                found.append((str(channel_id or "default"), video_id, record.get("publish_at") or ""))
        for channel_id, video_id, publish_at in found:
            records.append({
                "source": source,
                "start": clip.get("start_time"),
                "end": clip.get("end_time"),
                "file_path": clip.get("clip_url") or "",
                "video_id": video_id,
                "title": metadata.get("title") or clip.get("title") or "",
                "publish_at": publish_at,
                "channel_id": channel_id,
            })
    return records


def _path(ledger_path: Optional[Path]) -> Path:
    return Path(ledger_path) if ledger_path else AI_CONFIG_DIR / _LEDGER


def _read(ledger_path: Optional[Path]) -> Dict:
    path = _path(ledger_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {"version": 1, "clips": []}
    if not isinstance(payload, dict):
        return {"version": 1, "clips": []}
    clips = payload.get("clips")
    payload["clips"] = [item for item in clips if isinstance(item, dict)] if isinstance(clips, list) else []
    payload["version"] = 1
    return payload


def _write(payload: Dict, ledger_path: Optional[Path]) -> None:
    path = _path(ledger_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
