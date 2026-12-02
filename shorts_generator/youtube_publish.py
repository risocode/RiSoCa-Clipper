"""Send one finished clip to YouTube and record what YouTube returns.

The video id is the only YouTube identifier this module keeps. Access tokens
are requested for the call and are not returned.
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict

from .youtube_oauth import YOUTUBE_CATEGORY_GAMING, _access_token


UPLOAD_START_URL = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"


def youtube_watch_url(video_id: str) -> str:
    value = str(video_id or "").strip()
    if not value:
        return ""
    return f"https://www.youtube.com/watch?v={value}"


def youtube_insert_body(metadata: Dict) -> Dict:
    """Build the videos.insert body YouTube requires for a scheduled Gaming upload."""
    tags = []
    for value in metadata.get("tags") or []:
        tag = str(value or "").strip().lstrip("#")
        if tag and tag.casefold() not in {item.casefold() for item in tags}:
            tags.append(tag[:30])
    title = " ".join(str(metadata.get("title") or "Clip").split())[:100]
    description = str(metadata.get("description") or title).strip()[:5000]
    publish_at = str(metadata.get("publish_at_utc") or "").strip()
    if not publish_at:
        raise ValueError("Each clip needs a publish time before it can be scheduled.")
    return {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags[:30],
            "categoryId": YOUTUBE_CATEGORY_GAMING,
            "defaultLanguage": "en",
            "defaultAudioLanguage": "en",
        },
        "status": {
            "privacyStatus": "private",
            "publishAt": publish_at,
            "selfDeclaredMadeForKids": False,
            "embeddable": True,
        },
    }


def youtube_api_error(status_code: int, payload: object, stage: str) -> str:
    """Turn a YouTube error body into a short message for the upload page."""
    reason = ""
    message = ""
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "").strip()
            details = error.get("errors") or []
            if details and isinstance(details[0], dict):
                reason = str(details[0].get("reason") or "")
    if reason == "uploadLimitExceeded":
        return "YouTube has reached this channel's upload limit. This clip was not sent. Schedule the remaining clips after YouTube allows more uploads."
    if reason in {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"}:
        return "YouTube is limiting requests right now. This clip was not sent. Try again later."
    if message:
        return message[:240]
    if stage == "open":
        return f"YouTube did not open the upload ({status_code})."
    return f"YouTube did not accept the video ({status_code})."


def upload_limit_error(message: str) -> bool:
    return "upload limit" in str(message or "").casefold()


def upload_scheduled_video(path: Path, metadata: Dict, account_id: str = "") -> str:
    """Upload one private video and let YouTube publish it at the scheduled time."""
    import requests

    video = Path(path)
    if not video.is_file() or video.stat().st_size <= 0:
        raise RuntimeError(f"The clip file is missing: {video.name}")
    body = youtube_insert_body(metadata)
    started = requests.post(
        UPLOAD_START_URL,
        json=body,
        headers={
            "Authorization": f"Bearer {_access_token(account_id or str(metadata.get('youtube_account_id') or ''))}",
            "X-Upload-Content-Type": "video/mp4",
            "X-Upload-Content-Length": str(video.stat().st_size),
        },
        timeout=60,
    )
    if started.status_code >= 400:
        try:
            started_payload = started.json()
        except ValueError:
            started_payload = {}
        raise RuntimeError(youtube_api_error(started.status_code, started_payload, "open"))
    location = started.headers.get("Location")
    if not location:
        raise RuntimeError("YouTube did not return an upload address.")
    with video.open("rb") as handle:
        uploaded = requests.put(
            location,
            data=handle,
            headers={"Content-Type": "video/mp4", "Content-Length": str(video.stat().st_size)},
            timeout=900,
        )
    try:
        payload = uploaded.json()
    except ValueError:
        payload = {}
    if uploaded.status_code >= 400 or not isinstance(payload, dict) or not payload.get("id"):
        raise RuntimeError(youtube_api_error(uploaded.status_code, payload, "accept"))
    return str(payload["id"])


def video_processing_status(video_ids: list, account_id: str = "") -> Dict[str, Dict]:
    """Ask YouTube how uploaded videos are processing. Failures stay empty for the caller."""
    import requests

    ids = []
    for value in video_ids or []:
        video_id = str(value or "").strip()
        if video_id and video_id not in ids:
            ids.append(video_id)
    if not ids:
        return {}
    response = requests.get(
        VIDEOS_URL,
        params={"part": "status,processingDetails", "id": ",".join(ids[:50])},
        headers={"Authorization": f"Bearer {_access_token(account_id)}"},
        timeout=30,
    )
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code >= 400:
        raise RuntimeError(youtube_api_error(response.status_code, payload, "accept"))
    found = {}
    for item in payload.get("items") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        status = item.get("status") if isinstance(item.get("status"), dict) else {}
        processing = item.get("processingDetails") if isinstance(item.get("processingDetails"), dict) else {}
        found[str(item["id"])] = {
            "upload_status": str(status.get("uploadStatus") or ""),
            "processing": str(processing.get("processingStatus") or ""),
            "failure_reason": str(processing.get("processingFailureReason") or "")[:180],
        }
    return found
