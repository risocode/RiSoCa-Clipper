"""Remember every timestamp this app has already cut from a source video.

The processing cache can be cleared. This ledger lives with the other saved
settings, and finished jobs in History are folded in so clips made before the
ledger existed are skipped too.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .ai_resources import AI_CONFIG_DIR, AI_ROOT


_LOCK = threading.Lock()
_LEDGER = "clipped-ranges.json"
# A later cut that covers this much of an older clip is the same moment.
_MIN_OVERLAP_SECONDS = 20.0
_MIN_OVERLAP_RATIO = 0.35


def source_key(source: str) -> str:
    """Stable id for a YouTube URL or any other source string."""
    text = str(source or "").strip()
    match = re.search(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})", text)
    if match:
        return match.group(1)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return f"source-{digest}" if text else "source-unknown"


def drop_blocked_clips(clips: Sequence[Dict], blocked: Sequence) -> List[Dict]:
    """Keep only clips that do not repeat a saved timestamp."""
    kept: List[Dict] = []
    for clip in clips or []:
        if not isinstance(clip, dict):
            continue
        try:
            start = float(clip.get("start_time", clip.get("start")))
            end = float(clip.get("end_time", clip.get("end")))
        except (TypeError, ValueError):
            continue
        if ranges_conflict(start, end, blocked):
            continue
        kept.append(clip)
    return kept


def ranges_conflict(start: float, end: float, blocked: Sequence) -> bool:
    """True when this window repeats a moment that was already clipped."""
    start, end = float(start), float(end)
    if end <= start:
        return False
    for item in blocked or []:
        other_start, other_end = _bounds(item)
        if other_end <= other_start:
            continue
        overlap = min(end, other_end) - max(start, other_start)
        if overlap <= 0:
            continue
        shorter = min(end - start, other_end - other_start)
        if overlap >= _MIN_OVERLAP_SECONDS or overlap >= _MIN_OVERLAP_RATIO * shorter:
            return True
    return False


def load_blocked_ranges(source: str, *, ledger_path: Optional[Path] = None, history_dir: Optional[Path] = None) -> List[Dict]:
    """Saved clip windows for this source, including clips recorded in History."""
    key = source_key(source)
    with _LOCK:
        ledger = _read(ledger_path)
        remembered = list(ledger.get(key) or [])
        imported = _ranges_from_history(source, history_dir)
        merged = _merge_all(remembered + imported)
        if merged != remembered:
            ledger[key] = merged
            _write(ledger, ledger_path)
        return [dict(item) for item in merged]


def remember_clipped_ranges(
    source: str,
    clips: Iterable[Dict],
    *,
    ledger_path: Optional[Path] = None,
) -> List[Dict]:
    """Add rendered clip windows. Existing windows are kept."""
    key = source_key(source)
    incoming = []
    for clip in clips or []:
        try:
            start = float(clip.get("start", clip.get("start_time")))
            end = float(clip.get("end", clip.get("end_time")))
        except (TypeError, ValueError):
            continue
        if end - start < 1:
            continue
        incoming.append({
            "start": round(start, 2),
            "end": round(end, 2),
            "title": str(clip.get("title") or clip.get("hook_title") or "")[:80],
        })
    if not incoming:
        return []
    with _LOCK:
        ledger = _read(ledger_path)
        merged = _merge_all(list(ledger.get(key) or []) + incoming)
        ledger[key] = merged
        _write(ledger, ledger_path)
        return [dict(item) for item in merged]


def _bounds(item) -> Tuple[float, float]:
    if isinstance(item, dict):
        return (
            float(item.get("start", item.get("start_time", 0)) or 0),
            float(item.get("end", item.get("end_time", 0)) or 0),
        )
    return float(item[0]), float(item[1])


def _merge_all(items: Sequence[Dict]) -> List[Dict]:
    merged: List[Dict] = []
    ordered = sorted(items, key=lambda item: _bounds(item)[0])
    for item in ordered:
        start, end = _bounds(item)
        if end - start < 1:
            continue
        title = str(item.get("title") or "")[:80]
        placed = False
        for kept in merged:
            if ranges_conflict(start, end, [kept]):
                kept["start"] = round(min(float(kept["start"]), start), 2)
                kept["end"] = round(max(float(kept["end"]), end), 2)
                if title and not kept.get("title"):
                    kept["title"] = title
                placed = True
                break
        if not placed:
            merged.append({"start": round(start, 2), "end": round(end, 2), "title": title})
    return merged


def _ranges_from_history(source: str, history_dir: Optional[Path]) -> List[Dict]:
    root = history_dir if history_dir is not None else AI_ROOT / "History"
    index_path = root / "index.json"
    if not index_path.is_file():
        return []
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    wanted = source_key(source)
    found = []
    for entry in index.get("jobs") or []:
        if source_key(str(entry.get("source_url") or "")) != wanted:
            continue
        job_id = str(entry.get("id") or "")
        if not re.fullmatch(r"[0-9a-fA-F]{32}", job_id):
            continue
        path = root / f"{job_id}.json"
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        job = payload.get("job") if isinstance(payload, dict) else None
        shorts = ((job or {}).get("result") or {}).get("shorts") or []
        for clip in shorts:
            if not isinstance(clip, dict) or clip.get("error"):
                continue
            found.append(clip)
    return found


def _read(ledger_path: Optional[Path]) -> Dict:
    path = _path(ledger_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(ledger: Dict, ledger_path: Optional[Path]) -> None:
    path = _path(ledger_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
    temporary.replace(path)


def _path(ledger_path: Optional[Path]) -> Path:
    return ledger_path if ledger_path is not None else AI_CONFIG_DIR / _LEDGER
