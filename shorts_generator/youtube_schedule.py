"""YouTube fields and hourly publishing for finished clips.

Credentials and uploads live in youtube_oauth and youtube_publish.
This module keeps the lineup and the title text, and re-exports the
names the dashboard and tests already use.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from .upload_metadata import HASHTAG_PATTERN, compose_hashtags
from .youtube_oauth import (
    ACCOUNTS_PATH, TOKEN_PATH, YOUTUBE_CATEGORY_GAMING, YOUTUBE_UPLOAD_SCOPE,
    _client_pair, _token_for, account_ids, account_label, authorization_url,
    connection_status, consume_oauth_state, disconnect_account, exchange_authorization_code,
    refresh_channel_profile, refresh_token, remember_account_token, save_refresh_token,
    youtube_accounts,
)
from .youtube_publish import (
    upload_limit_error, upload_scheduled_video, video_processing_status,
    youtube_api_error, youtube_insert_body, youtube_watch_url,
)

_CHANNEL_STATUS_KEYS = (
    "youtube_status", "youtube_video_id", "youtube_url", "youtube_error",
    "publish_at", "publish_at_utc", "youtube_processing", "youtube_processing_failure", "youtube_processing_at",
)


def ensure_channel_record(metadata: Dict, account_id: str = "default") -> Dict:
    """Return the mutable upload record for one channel. The original send stays on default."""
    account_id = str(account_id or "default") or "default"
    uploads = metadata.get("youtube_uploads")
    if not isinstance(uploads, dict):
        uploads = {}
        metadata["youtube_uploads"] = uploads
    record = uploads.get(account_id)
    if not isinstance(record, dict):
        record = {}
        uploads[account_id] = record
    legacy_id = str(metadata.get("youtube_video_id") or "").strip()
    if account_id == "default" and legacy_id and not str(record.get("youtube_video_id") or "").strip():
        record["youtube_video_id"] = legacy_id
        record["youtube_status"] = metadata.get("youtube_status") or "scheduled"
        for key in ("youtube_url", "youtube_error", "publish_at", "publish_at_utc"):
            if metadata.get(key) and not record.get(key):
                record[key] = metadata.get(key)
    if account_id == "default" and not record.get("publish_at") and not str(record.get("youtube_video_id") or "").strip() and metadata.get("publish_at"):
        record["publish_at"] = metadata.get("publish_at") or ""
        record["publish_at_utc"] = metadata.get("publish_at_utc") or ""
    if not record.get("youtube_status"):
        record["youtube_status"] = "scheduled" if str(record.get("youtube_video_id") or "").strip() else "ready"
    return record


def channel_view(metadata: Dict, account_id: str = "default") -> Dict:
    """Status fields for one channel. Another channel does not inherit this video id."""
    record = ensure_channel_record(metadata, account_id)
    video_id = str(record.get("youtube_video_id") or "").strip()
    return {
        "youtube_status": record.get("youtube_status") or ("scheduled" if video_id else "ready"),
        "youtube_video_id": video_id,
        "youtube_url": record.get("youtube_url") or "",
        "youtube_error": record.get("youtube_error") or "",
        "publish_at": record.get("publish_at") or "",
        "publish_at_utc": record.get("publish_at_utc") or "",
        "youtube_processing": record.get("youtube_processing") or "",
        "youtube_processing_failure": record.get("youtube_processing_failure") or "",
        "youtube_processing_at": record.get("youtube_processing_at") or 0,
    }


def apply_channel_fields(metadata: Dict, account_id: str, fields: Dict) -> Dict:
    """Write one channel's upload result. The original channel also keeps the older top-level fields."""
    account_id = str(account_id or "default") or "default"
    record = ensure_channel_record(metadata, account_id)
    for key, value in fields.items():
        if key not in _CHANNEL_STATUS_KEYS:
            continue
        if value is None:
            record.pop(key, None)
        else:
            record[key] = value
    if not record.get("youtube_status"):
        record["youtube_status"] = "scheduled" if str(record.get("youtube_video_id") or "").strip() else "ready"
    if account_id == "default":
        for key in ("youtube_status", "youtube_video_id", "youtube_url", "youtube_error", "publish_at", "publish_at_utc"):
            if key not in fields:
                continue
            if fields[key] is None:
                metadata.pop(key, None)
            else:
                metadata[key] = fields[key]
    return record


def channel_has_upload(metadata: Dict, account_id: str = "default") -> bool:
    view = channel_view(metadata, account_id)
    if view["youtube_video_id"]:
        return True
    return view["youtube_status"] in {"scheduled", "uploading"}


def clip_sent_on_any_channel(metadata: Dict) -> bool:
    if str(metadata.get("youtube_video_id") or "").strip() or metadata.get("youtube_status") in {"scheduled", "uploading"}:
        return True
    uploads = metadata.get("youtube_uploads")
    if not isinstance(uploads, dict):
        return False
    for record in uploads.values():
        if not isinstance(record, dict):
            continue
        if str(record.get("youtube_video_id") or "").strip() or record.get("youtube_status") in {"scheduled", "uploading"}:
            return True
    return False


def _moment(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now().astimezone()
    if now.tzinfo is None:
        return now.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return now


def _publish_moment(value: str, now: datetime) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        when = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=now.tzinfo)
    return when


PUBLISH_SLOTS = ((0, 0), (6, 0), (11, 0), (12, 0), (15, 0), (18, 0), (19, 0), (20, 0))


def _slot_stamp(when: datetime) -> tuple:
    return (when.year, when.month, when.day, when.hour, when.minute)


def _next_fixed_slot(after: datetime) -> datetime:
    """The next 12am, 6am, 11am, 12pm, 3pm, 6pm, 7pm, or 8pm after this moment."""
    moment = after
    day = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    for extra in range(4):
        base = day + timedelta(days=extra)
        for hour, minute in PUBLISH_SLOTS:
            slot = base.replace(hour=hour, minute=minute)
            if slot > moment:
                return slot
    return day + timedelta(days=4)


def _write_publish_slot(item: Dict, slot: datetime) -> bool:
    current = item.get("publish_at") or ""
    utc = slot.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    local = slot.isoformat(timespec="seconds")
    if current == local and item.get("publish_at_utc") == utc:
        return False
    item["publish_at"] = local
    item["publish_at_utc"] = utc
    if item.get("youtube_status") not in {"scheduled", "uploading"}:
        item["youtube_status"] = "ready"
    return True


def _place_on_fixed_slots(items: List[Dict], now: datetime, occupied: Optional[set] = None) -> bool:
    """Give each waiting clip the next fixed time. A passed time moves to the one after it."""
    cursor = now
    taken = set(occupied or ())
    changed = False
    for item in items:
        slot = _next_fixed_slot(cursor)
        while _slot_stamp(slot) in taken:
            slot = _next_fixed_slot(slot)
        changed = _write_publish_slot(item, slot) or changed
        cursor = slot
        taken.add(_slot_stamp(slot))
    return changed


def align_lineup_to_now(items: List[Dict], now: Optional[datetime] = None):
    """Set clips that are not on YouTube to the next fixed times, in the order given.

    A clip already sent keeps its time. That time stays reserved, and the
    remaining clips take the open times around it, starting at the next slot.
    """
    moment = _moment(now)
    occupied = set()
    waiting = []
    for item in items:
        status = item.get("youtube_status")
        if status == "uploading":
            continue
        video_id = str(item.get("youtube_video_id") or "").strip()
        if video_id or status == "scheduled":
            when = _publish_moment(item.get("publish_at") or "", moment)
            if when is not None:
                occupied.add(_slot_stamp(when))
            continue
        waiting.append(item)
    return _place_on_fixed_slots(waiting, moment, occupied), []


def upload_lineup(jobs: List[dict]) -> List[tuple]:
    """Every finished video, oldest first, so the first folder takes the earliest times."""
    finished = [
        job for job in jobs
        if isinstance(job, dict) and job.get("status") == "complete" and (job.get("result") or {}).get("shorts")
    ]
    finished.sort(key=lambda item: item.get("finished_at") or item.get("started_at") or 0)
    rows = []
    for job in finished:
        for index, _clip in enumerate((job.get("result") or {}).get("shorts") or []):
            rows.append((str(job.get("id") or ""), index))
    return rows


def repair_stale_publish_times(items: List[Dict], now: Optional[datetime] = None) -> bool:
    """Move waiting clips whose time has passed onto the next fixed times."""
    moment = _moment(now)
    pending = [
        item for item in items
        if not item.get("youtube_video_id") and item.get("youtube_status") not in {"scheduled", "uploading"}
    ]
    if not pending:
        return False
    occupied = set()
    for item in items:
        if item in pending:
            continue
        when = _publish_moment(item.get("publish_at") or "", moment)
        if when is not None:
            occupied.add(_slot_stamp(when))
    return _place_on_fixed_slots(pending, moment, occupied)


def assign_hourly_schedule(items: List[Dict], now: Optional[datetime] = None) -> List[Dict]:
    """Give each clip the next fixed publish time, rotating through the day."""
    _place_on_fixed_slots(items, _moment(now))
    return items


def youtube_copy_prompt(details: Dict) -> str:
    """Ask the local model for a YouTube title, description, and tags."""
    kind = "YouTube Short" if details.get("youtube_format") == "short" else "YouTube video"
    transcript = str(details.get("transcript") or "").strip()[:2500] or "No transcript lines were saved for this clip."
    return (
        "Write the YouTube upload text for one Gaming clip. Use only events that are in the notes below. "
        "Return one JSON object and nothing else, with keys title, description, and tags.\n"
        "title: rewrite it as one hook of 5, 6, or 7 words. A title of 1, 2, 3, or 4 words is not accepted. One phrase only, with no slash and no second line. No hashtags, quotes, or emojis.\n"
        "description: two or three sentences about what happens. Do not write hashtags here; the app adds them. "
        "Do not ask the viewer a question and do not use filler such as which part stood out.\n"
        "tags: an array of 5 plain words about this clip, without #. Do not include Gaming or Shorts.\n\n"
        f"Format: {kind}\n"
        f"Length: {details.get('duration') or 'unknown'}\n"
        f"Current title: {details.get('title') or 'Clip'}\n"
        f"Current description:\n{details.get('description') or ''}\n\n"
        f"Clip notes:\n{transcript}"
    )


def parse_youtube_copy(raw: str, is_short: bool) -> Dict:
    """Turn the model answer into title, description, and plain tags."""
    text = str(raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("The AI did not return a title and description.")
        payload = json.loads(text[start:end + 1])
    if not isinstance(payload, dict):
        raise ValueError("The AI did not return a title and description.")
    from .highlights import _format_hook_title

    title = _format_hook_title(payload.get("title") or "")
    description = str(payload.get("description") or "").strip()[:5000]
    from .youtube_chapters import chapter_needs_generated_title
    if chapter_needs_generated_title(title) or not description:
        raise ValueError("The title must be 5 to 7 words.")
    tags: List[str] = []
    for value in payload.get("tags") or []:
        tag = " ".join(str(value or "").lstrip("#").split())[:30]
        if tag and tag.casefold() not in {item.casefold() for item in tags}:
            tags.append(tag)
    if "gaming" not in {tag.casefold() for tag in tags}:
        tags.insert(0, "Gaming")
    if is_short and "shorts" not in {tag.casefold() for tag in tags}:
        tags.insert(1, "Shorts")
    if not is_short:
        tags = [tag for tag in tags if tag.casefold() != "shorts"]
    body = HASHTAG_PATTERN.sub("", description)
    body = re.sub(r"[ \t]+\n", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    hashtags = compose_hashtags(
        [*(["#Shorts"] if is_short else []), *tags, *HASHTAG_PATTERN.findall(description)],
        short=is_short,
    )
    suffix = " ".join(hashtags)
    body = body[: max(0, 5000 - len(suffix) - 2)].rstrip()
    description = f"{body}\n\n{suffix}" if body else suffix
    return {"title": title, "description": description, "tags": tags[:12], "hashtags": hashtags}


