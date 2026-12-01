"""YouTube fields and hourly publishing for finished clips.

Credentials stay in the environment or in the ignored AI config folder.
This module never returns those values.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

from .ai_resources import AI_CONFIG_DIR


YOUTUBE_UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
YOUTUBE_CATEGORY_GAMING = "20"
TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
UPLOAD_START_URL = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
TOKEN_PATH = AI_CONFIG_DIR / "youtube-oauth.json"
ACCOUNTS_PATH = AI_CONFIG_DIR / "youtube-accounts.json"
_oauth_state = {"value": "", "at": 0.0, "account": ""}


def _setting(name: str) -> str:
    return os.getenv(name, "").strip()


def _saved_refresh_token() -> str:
    try:
        payload = json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    token = payload.get("refresh_token") if isinstance(payload, dict) else ""
    return token.strip() if isinstance(token, str) else ""


def _account_store() -> Dict:
    try:
        payload = json.loads(ACCOUNTS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"accounts": {}, "active": ""}
    if not isinstance(payload, dict):
        return {"accounts": {}, "active": ""}
    accounts = payload.get("accounts") if isinstance(payload.get("accounts"), dict) else {}
    return {"accounts": accounts, "active": str(payload.get("active") or "")}


def _write_account_store(store: Dict) -> None:
    AI_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    temporary = ACCOUNTS_PATH.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"active": store.get("active") or "", "accounts": store.get("accounts") or {}}), encoding="utf-8")
    temporary.replace(ACCOUNTS_PATH)


def _numbered_account_ids() -> List[str]:
    store = _account_store()["accounts"]
    found = []
    for number in range(1, 10):
        slot = str(number)
        if slot in store or any(_setting(f"YOUTUBE_{name}_{slot}") for name in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN")):
            found.append(slot)
    return found


def account_ids() -> List[str]:
    """Configured YouTube slots. Numbered .env entries are Account 1, Account 2, and so on."""
    found = _numbered_account_ids()
    store = _account_store()["accounts"]
    if "default" in store or any(_setting(f"YOUTUBE_{name}") for name in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN")):
        return ["default", *found]
    return found


def _client_pair(account_id: str) -> tuple:
    number = "" if account_id == "default" else account_id
    suffix = f"_{number}" if number else ""
    return _setting(f"YOUTUBE_CLIENT_ID{suffix}"), _setting(f"YOUTUBE_CLIENT_SECRET{suffix}")


def _token_for(account_id: str) -> str:
    number = "" if account_id == "default" else account_id
    suffix = f"_{number}" if number else ""
    env_token = _setting(f"YOUTUBE_REFRESH_TOKEN{suffix}")
    if env_token:
        return env_token
    slot = _account_store()["accounts"].get(account_id)
    saved = str(slot.get("refresh_token") or "").strip() if isinstance(slot, dict) else ""
    if saved:
        return saved
    if account_id == "default" or (account_id == "1" and "default" not in account_ids()):
        return _saved_refresh_token()
    return ""


def _active_account_id(ids: Optional[List[str]] = None) -> str:
    slots = ids if ids is not None else account_ids()
    if not slots:
        return ""
    active = _account_store().get("active") or ""
    if active in slots and _client_pair(active)[0] and _client_pair(active)[1] and _token_for(active):
        return active
    for account_id in slots:
        client_id, secret = _client_pair(account_id)
        if client_id and secret and _token_for(account_id):
            return account_id
    return slots[0]


def account_label(account_id: str) -> str:
    if account_id == "default":
        return "YouTube account"
    return f"Account {account_id}"


def youtube_accounts() -> List[Dict]:
    """Account choices for the scheduler. Tokens and secrets stay out of this list."""
    ids = account_ids()
    active = _active_account_id(ids)
    rows = []
    for account_id in ids:
        client_id, secret = _client_pair(account_id)
        token = _token_for(account_id)
        rows.append({
            "id": account_id,
            "label": account_label(account_id),
            "ready": bool(client_id and secret and token),
            "needs_sign_in": bool(client_id and secret and not token),
            "active": account_id == active and bool(client_id and secret and token),
        })
    return rows


def refresh_token(account_id: str = "") -> str:
    if account_ids():
        return _token_for(account_id or _active_account_id())
    return _setting("YOUTUBE_REFRESH_TOKEN") or _saved_refresh_token()


def connection_status() -> Dict:
    """Report which YouTube settings are present without revealing their values."""
    accounts = youtube_accounts()
    if accounts:
        missing = [] if any(item["ready"] for item in accounts) else ["YOUTUBE_REFRESH_TOKEN"]
        connected = any(item["ready"] for item in accounts)
        active = next((item["id"] for item in accounts if item["active"]), "")
    else:
        present = {
            "YOUTUBE_CLIENT_ID": bool(_setting("YOUTUBE_CLIENT_ID")),
            "YOUTUBE_CLIENT_SECRET": bool(_setting("YOUTUBE_CLIENT_SECRET")),
            "YOUTUBE_REFRESH_TOKEN": bool(_setting("YOUTUBE_REFRESH_TOKEN") or _saved_refresh_token()),
        }
        missing = [name for name, ready in present.items() if not ready]
        connected = not missing
        active = ""
    return {
        "connected": connected,
        "missing": missing,
        "accounts": accounts,
        "active_account_id": active,
        "category_id": YOUTUBE_CATEGORY_GAMING,
        "category_label": "Gaming",
        "privacy_status": "private",
        "interval_hours": 1,
        "redirect_uri": "",
    }


def _moment(now: Optional[datetime] = None) -> datetime:
    moment = now.astimezone() if now and now.tzinfo else (now or datetime.now().astimezone())
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return moment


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


def align_lineup_to_now(items: List[Dict], now: Optional[datetime] = None):
    """Set the lineup from the current time. The first open clip publishes one hour from now.

    A clip already on YouTube keeps its time once that time has passed. Returns whether
    local times changed, and the scheduled clips whose YouTube time should be updated.
    """
    moment = _moment(now)
    slot = (moment + timedelta(hours=1)).replace(second=0, microsecond=0)
    changed = False
    youtube_updates = []
    for item in items:
        status = item.get("youtube_status")
        if status == "uploading":
            continue
        video_id = str(item.get("youtube_video_id") or "").strip()
        if video_id or status == "scheduled":
            continue
        current = _publish_moment(item.get("publish_at") or "", moment)
        if current is not None and abs((current - slot).total_seconds()) <= 10 * 60:
            slot += timedelta(hours=1)
            continue
        previous = (item.get("publish_at") or "", item.get("publish_at_utc") or "")
        item["publish_at"] = slot.isoformat(timespec="seconds")
        item["publish_at_utc"] = slot.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if video_id:
            youtube_updates.append((item, previous))
        elif status not in {"scheduled", "uploading"}:
            item["youtube_status"] = "ready"
        changed = True
        slot += timedelta(hours=1)
    return changed, youtube_updates


def upload_lineup(jobs: List[dict]) -> List[tuple]:
    """Publish order for the upload page.

    The last job that already has a clip on YouTube comes first, including the
    clip that was sent. The newest finished job follows it. Older jobs that
    were never sent stay in history.
    """
    finished = [
        job for job in jobs
        if isinstance(job, dict) and job.get("status") == "complete" and (job.get("result") or {}).get("shorts")
    ]
    finished.sort(key=lambda item: item.get("finished_at") or item.get("started_at") or 0)
    if not finished:
        return []
    latest = finished[-1]
    prior = None
    for job in reversed(finished[:-1]):
        shorts = (job.get("result") or {}).get("shorts") or []
        sent = False
        for clip in shorts:
            metadata = clip.get("upload_metadata") or {}
            if str(metadata.get("youtube_video_id") or "").strip() or metadata.get("youtube_status") == "scheduled":
                sent = True
                break
        if sent:
            prior = job
            break
    rows = []
    if prior is not None and prior.get("id") != latest.get("id"):
        for index, _clip in enumerate((prior.get("result") or {}).get("shorts") or []):
            rows.append((str(prior.get("id") or ""), index))
    for index, _clip in enumerate((latest.get("result") or {}).get("shorts") or []):
        rows.append((str(latest.get("id") or ""), index))
    return rows


def repair_stale_publish_times(items: List[Dict], now: Optional[datetime] = None) -> bool:
    """Move an elapsed lineup forward. The first open clip publishes one hour from now."""
    moment = _moment(now)
    pending = [
        item for item in items
        if not item.get("youtube_video_id") and item.get("youtube_status") not in {"scheduled", "uploading"}
    ]
    if not pending:
        return False
    earliest = None
    for item in pending:
        when = _publish_moment(item.get("publish_at") or "", moment)
        if when is None:
            earliest = None
            break
        if earliest is None or when < earliest:
            earliest = when
    if earliest and earliest > moment + timedelta(minutes=2):
        return False
    assign_hourly_schedule(pending, moment)
    return True


def assign_hourly_schedule(items: List[Dict], now: Optional[datetime] = None) -> List[Dict]:
    """Publish the first clip one hour from now, then one clip each hour."""
    moment = _moment(now)
    first = (moment + timedelta(hours=1)).replace(second=0, microsecond=0)
    for index, item in enumerate(items):
        when = first + timedelta(hours=index)
        item["publish_at"] = when.isoformat(timespec="seconds")
        item["publish_at_utc"] = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if item.get("youtube_status") not in {"scheduled", "uploading"}:
            item["youtube_status"] = "ready"
    return items


def youtube_copy_prompt(details: Dict) -> str:
    """Ask the local model for a YouTube title, description, and tags."""
    kind = "YouTube Short" if details.get("youtube_format") == "short" else "YouTube video"
    shorts_rule = "End the description with #Gaming and #Shorts." if kind == "YouTube Short" else "End the description with #Gaming. Do not add #Shorts."
    transcript = str(details.get("transcript") or "").strip()[:2500] or "No transcript lines were saved for this clip."
    return (
        "Write the YouTube upload text for one Gaming clip. Use only events that are in the notes below. "
        "Return one JSON object and nothing else, with keys title, description, and tags.\n"
        "title: rewrite it as one hook of 5 to 7 words. One phrase only, with no slash and no second line. No hashtags, quotes, or emojis.\n"
        "description: two or three sentences about what happens, then a blank line, then the hashtags. "
        "Do not ask the viewer a question and do not use filler such as which part stood out.\n"
        f"{shorts_rule}\n"
        "tags: an array of plain words without #. Include Gaming"
        + (" and Shorts." if kind == "YouTube Short" else ".")
        + "\n\n"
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
    if not title or not description:
        raise ValueError("The AI returned an empty title or description.")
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
    extras = []
    folded = description.casefold()
    if "#gaming" not in folded:
        extras.append("#Gaming")
    if is_short and "#shorts" not in folded:
        extras.append("#Shorts")
    if not is_short:
        description = re.sub(r"(?i)#shorts\b", "", description)
        description = re.sub(r"[ \t]+\n", "\n", description).strip()
    if extras:
        description = description.rstrip() + "\n\n" + " ".join(extras)
    return {"title": title, "description": description[:5000], "tags": tags[:12]}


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


def _connect_account(account_id: str = "") -> str:
    requested = str(account_id or "").strip()
    ids = account_ids()
    if requested and requested in ids:
        return requested
    for item in youtube_accounts():
        if item["needs_sign_in"]:
            return item["id"]
    return _active_account_id(ids) or (ids[0] if ids else "default")


def authorization_url(redirect_uri: str, account_id: str = "") -> str:
    account_id = _connect_account(account_id)
    client_id, secret = _client_pair(account_id)
    if not client_id or not secret:
        raise RuntimeError("Add the YouTube client id and secret for that account to .env, then restart the dashboard.")
    state = secrets.token_urlsafe(24)
    _oauth_state["value"] = state
    _oauth_state["at"] = time.time()
    _oauth_state["account"] = account_id
    query = urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": YOUTUBE_UPLOAD_SCOPE,
        "access_type": "offline",
        "prompt": "consent select_account",
        "state": state,
    })
    return f"{AUTH_URL}?{query}"


def consume_oauth_state(state: str) -> bool:
    saved = _oauth_state.get("value") or ""
    fresh = time.time() - float(_oauth_state.get("at") or 0) < 600
    _oauth_state["value"] = ""
    return bool(saved) and secrets.compare_digest(saved, str(state or "")) and fresh


def save_refresh_token(token: str) -> None:
    value = str(token or "").strip()
    if not value:
        raise RuntimeError("YouTube did not return a refresh token. Approve the connection again and allow offline access.")
    AI_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    temporary = TOKEN_PATH.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"refresh_token": value}), encoding="utf-8")
    temporary.replace(TOKEN_PATH)


def _post_form(url: str, fields: Dict[str, str]) -> Dict:
    import requests

    response = requests.post(url, data=fields, timeout=30)
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code >= 400:
        message = ""
        if isinstance(payload, dict):
            message = str((payload.get("error_description") or payload.get("error") or ""))[:240]
        raise RuntimeError(message or f"YouTube rejected the request ({response.status_code}).")
    return payload if isinstance(payload, dict) else {}


def remember_account_token(account_id: str, token: str) -> None:
    value = str(token or "").strip()
    if not value:
        raise RuntimeError("YouTube did not return a refresh token. Approve the connection again and allow offline access.")
    store = _account_store()
    current = store["accounts"].get(account_id)
    slot = dict(current) if isinstance(current, dict) else {}
    slot["refresh_token"] = value
    store["accounts"][account_id] = slot
    store["active"] = account_id
    _write_account_store(store)
    if account_id in {"default", "1"} and "default" not in account_ids():
        save_refresh_token(value)
    elif account_id == "default":
        save_refresh_token(value)


def exchange_authorization_code(code: str, redirect_uri: str) -> None:
    account_id = str(_oauth_state.get("account") or _connect_account())
    client_id, secret = _client_pair(account_id)
    payload = _post_form(TOKEN_URL, {
        "code": code,
        "client_id": client_id,
        "client_secret": secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    })
    remember_account_token(account_id, str(payload.get("refresh_token") or ""))


def _access_token(account_id: str = "") -> str:
    account_id = account_id or _active_account_id() or "default"
    client_id, secret = _client_pair(account_id)
    token = refresh_token(account_id)
    if not client_id or not secret or not token:
        raise RuntimeError("That YouTube account still needs its client id, secret, and sign-in.")
    payload = _post_form(TOKEN_URL, {
        "client_id": client_id,
        "client_secret": secret,
        "refresh_token": token,
        "grant_type": "refresh_token",
    })
    token = str(payload.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("YouTube did not return an access token. Check the client id, secret, and refresh token.")
    return token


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
    if message:
        return message[:240]
    if stage == "open":
        return f"YouTube did not open the upload ({status_code})."
    return f"YouTube did not accept the video ({status_code})."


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
