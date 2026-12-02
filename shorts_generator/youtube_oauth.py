"""YouTube account sign-in. Tokens stay in the ignored AI config folder.

This module never returns a client secret, refresh token, or access token.
"""
from __future__ import annotations

import json
import os
import secrets
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Dict, List, Optional

from .ai_resources import AI_CONFIG_DIR


YOUTUBE_UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
YOUTUBE_READONLY_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
YOUTUBE_SCOPES = f"{YOUTUBE_UPLOAD_SCOPE} {YOUTUBE_READONLY_SCOPE}"
YOUTUBE_CATEGORY_GAMING = "20"
TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true"
TOKEN_PATH = AI_CONFIG_DIR / "youtube-oauth.json"
ACCOUNTS_PATH = AI_CONFIG_DIR / "youtube-accounts.json"
_oauth_state = {"value": "", "at": 0.0, "account": ""}
_AUTH_EXPIRED = "This YouTube sign-in expired. Connect the account again."
_SCOPE_NOTE = "Channel details need a new approval. Uploads still use the current sign-in."


def _setting(name: str) -> str:
    return os.getenv(name, "").strip()


def _bound_path(name: str) -> Path:
    """Tests replace the path on youtube_schedule. Read that binding when it exists."""
    module = sys.modules.get("shorts_generator.youtube_schedule")
    if module is not None and isinstance(getattr(module, name, None), Path):
        return getattr(module, name)
    return TOKEN_PATH if name == "TOKEN_PATH" else ACCOUNTS_PATH


def _saved_refresh_token() -> str:
    try:
        payload = json.loads(_bound_path("TOKEN_PATH").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    token = payload.get("refresh_token") if isinstance(payload, dict) else ""
    return token.strip() if isinstance(token, str) else ""


def _account_store() -> Dict:
    try:
        payload = json.loads(_bound_path("ACCOUNTS_PATH").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"accounts": {}, "active": ""}
    if not isinstance(payload, dict):
        return {"accounts": {}, "active": ""}
    accounts = payload.get("accounts") if isinstance(payload.get("accounts"), dict) else {}
    return {"accounts": accounts, "active": str(payload.get("active") or "")}


def _write_account_store(store: Dict) -> None:
    AI_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    path = _bound_path("ACCOUNTS_PATH")
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"active": store.get("active") or "", "accounts": store.get("accounts") or {}}), encoding="utf-8")
    temporary.replace(path)


def account_ids() -> List[str]:
    """Every connected channel uses the original client in .env."""
    store = _account_store()["accounts"]
    ids = [key for key, slot in store.items() if isinstance(slot, dict) and key != "new"]
    configured = any(_setting(f"YOUTUBE_{name}") for name in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN"))
    default_slot = store.get("default") if isinstance(store.get("default"), dict) else {}
    if default_slot.get("removed"):
        ids = [item for item in ids if item != "default"]
    elif configured and "default" not in ids:
        ids.insert(0, "default")
    if "default" in ids:
        ids = ["default", *[item for item in ids if item != "default"]]
    return ids


def _client_pair(account_id: str = "") -> tuple:
    return _setting("YOUTUBE_CLIENT_ID"), _setting("YOUTUBE_CLIENT_SECRET")


def _slot(account_id: str) -> Dict:
    current = _account_store()["accounts"].get(account_id)
    return dict(current) if isinstance(current, dict) else {}


def _token_for(account_id: str = "") -> str:
    account_id = str(account_id or "default") or "default"
    slot = _slot(account_id)
    if str(slot.get("auth_error") or "").strip():
        return ""
    saved = str(slot.get("refresh_token") or "").strip()
    if saved:
        return saved
    if account_id != "default":
        return ""
    env_token = _setting("YOUTUBE_REFRESH_TOKEN")
    if env_token:
        return env_token
    return _saved_refresh_token()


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
    title = str(_slot(account_id).get("channel_title") or "").strip()
    if title:
        return title
    if account_id == "default":
        return "YouTube account"
    return "YouTube channel"


def _public_account(account_id: str, active: str) -> Dict:
    client_id, secret = _client_pair(account_id)
    slot = _slot(account_id)
    auth_error = str(slot.get("auth_error") or "").strip()
    token = _token_for(account_id)
    ready = bool(client_id and secret and token and not auth_error)
    return {
        "id": account_id,
        "label": account_label(account_id),
        "ready": ready,
        "needs_sign_in": bool(client_id and secret and not ready),
        "active": account_id == active and ready,
        "channel_id": str(slot.get("channel_id") or ""),
        "channel_title": str(slot.get("channel_title") or ""),
        "channel_thumbnail": str(slot.get("channel_thumbnail") or ""),
        "auth_error": auth_error,
        "scope_note": str(slot.get("scope_note") or ""),
    }


def youtube_accounts() -> List[Dict]:
    """Account choices for the scheduler. Tokens and secrets stay out of this list."""
    ids = account_ids()
    active = _active_account_id(ids)
    return [_public_account(account_id, active) for account_id in ids]


def refresh_token(account_id: str = "") -> str:
    if account_ids():
        return _token_for(account_id or _active_account_id())
    if _slot("default").get("auth_error"):
        return ""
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
    requested = str(account_id or "").strip()
    if requested == "new":
        account_id = "new"
    elif requested and (requested in account_ids() or requested in _account_store()["accounts"]):
        account_id = requested
    else:
        account_id = _connect_account(requested)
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
        "scope": YOUTUBE_SCOPES,
        "access_type": "offline",
        "prompt": "consent select_account",
        "include_granted_scopes": "true",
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
    path = _bound_path("TOKEN_PATH")
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"refresh_token": value}), encoding="utf-8")
    temporary.replace(path)


def _clear_legacy_token() -> None:
    path = _bound_path("TOKEN_PATH")
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return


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
            error = payload.get("error_description") or payload.get("error") or ""
            message = str(error)[:240]
        raise RuntimeError(message or f"YouTube rejected the request ({response.status_code}).")
    return payload if isinstance(payload, dict) else {}


def _mark_auth_error(account_id: str, message: str) -> None:
    store = _account_store()
    slot = dict(store["accounts"].get(account_id) or {})
    slot["auth_error"] = str(message or _AUTH_EXPIRED)[:240]
    slot.pop("channel_title", None)
    slot.pop("channel_thumbnail", None)
    slot.pop("channel_id", None)
    store["accounts"][account_id] = slot
    _write_account_store(store)


def _auth_expired(message: str) -> bool:
    text = str(message or "").casefold()
    return "invalid_grant" in text or "revoked" in text or "token has been expired" in text


def _fresh_slot_id(store: Dict) -> str:
    while True:
        slot_id = secrets.token_hex(4)
        if slot_id not in store["accounts"] and slot_id not in {"new", "default"}:
            return slot_id


def remember_account_token(account_id: str, token: str) -> str:
    value = str(token or "").strip()
    if not value:
        raise RuntimeError("YouTube did not return a refresh token. Approve the connection again and allow offline access.")
    store = _account_store()
    account_id = str(account_id or "").strip() or "default"
    if account_id == "new":
        account_id = _fresh_slot_id(store)
    slot = dict(store["accounts"].get(account_id) or {})
    slot["refresh_token"] = value
    slot["auth_error"] = ""
    slot["scope_note"] = ""
    slot.pop("removed", None)
    store["accounts"][account_id] = slot
    store["active"] = account_id
    _write_account_store(store)
    _oauth_state["account"] = account_id
    if account_id == "default":
        save_refresh_token(value)
    return account_id


def exchange_authorization_code(code: str, redirect_uri: str) -> None:
    account_id = str(_oauth_state.get("account") or _connect_account())
    client_id, secret = _client_pair(account_id)
    try:
        payload = _post_form(TOKEN_URL, {
            "code": code,
            "client_id": client_id,
            "client_secret": secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        })
    except RuntimeError as exc:
        if _auth_expired(str(exc)):
            _mark_auth_error(account_id, _AUTH_EXPIRED)
        raise
    remember_account_token(account_id, str(payload.get("refresh_token") or ""))


def disconnect_account(account_id: str) -> Dict:
    """Remove the saved sign-in for one slot. Client id and secret stay in .env."""
    account_id = _connect_account(account_id) if account_id else ""
    if account_id not in account_ids() and account_id not in _account_store()["accounts"]:
        raise RuntimeError("That YouTube account is not configured.")
    store = _account_store()
    slot = dict(store["accounts"].get(account_id) or {})
    slot.pop("refresh_token", None)
    slot.pop("channel_id", None)
    slot.pop("channel_title", None)
    slot.pop("channel_thumbnail", None)
    slot["auth_error"] = ""
    slot["scope_note"] = ""
    if account_id == "default":
        slot["removed"] = True
    store["accounts"][account_id] = slot
    if store.get("active") == account_id:
        store["active"] = ""
    _write_account_store(store)
    if account_id == "default":
        _clear_legacy_token()
    if account_id == "default" and _setting("YOUTUBE_REFRESH_TOKEN"):
        slot = _slot(account_id)
        slot["scope_note"] = "A refresh token is still set in .env. Remove that value and restart to finish disconnecting."
        store = _account_store()
        store["accounts"][account_id] = slot
        _write_account_store(store)
    return connection_status()


def _access_token(account_id: str = "") -> str:
    account_id = account_id or _active_account_id() or "default"
    client_id, secret = _client_pair(account_id)
    token = refresh_token(account_id)
    if not client_id or not secret or not token:
        raise RuntimeError("That YouTube account still needs its client id, secret, and sign-in.")
    try:
        payload = _post_form(TOKEN_URL, {
            "client_id": client_id,
            "client_secret": secret,
            "refresh_token": token,
            "grant_type": "refresh_token",
        })
    except RuntimeError as exc:
        if _auth_expired(str(exc)):
            _mark_auth_error(account_id, _AUTH_EXPIRED)
            raise RuntimeError(_AUTH_EXPIRED) from exc
        raise
    access = str(payload.get("access_token") or "").strip()
    if not access:
        raise RuntimeError("YouTube did not return an access token. Check the client id, secret, and refresh token.")
    return access


def _claim_channel(account_id: str) -> str:
    """Keep one card per YouTube channel. A repeat sign-in updates that card."""
    slot = _slot(account_id)
    channel_id = str(slot.get("channel_id") or "").strip()
    if not channel_id:
        return account_id
    store = _account_store()
    owner = ""
    for key, item in (store.get("accounts") or {}).items():
        if key == account_id or not isinstance(item, dict):
            continue
        if str(item.get("channel_id") or "") == channel_id:
            owner = key
            break
    if not owner:
        return account_id
    kept = dict(store["accounts"].get(owner) or {})
    kept["refresh_token"] = slot.get("refresh_token") or kept.get("refresh_token") or ""
    kept["auth_error"] = ""
    kept["scope_note"] = slot.get("scope_note") or ""
    kept.pop("removed", None)
    for key in ("channel_id", "channel_title", "channel_thumbnail"):
        if slot.get(key):
            kept[key] = slot.get(key)
    store["accounts"][owner] = kept
    if account_id != "default":
        store["accounts"].pop(account_id, None)
    store["active"] = owner
    _write_account_store(store)
    _oauth_state["account"] = owner
    return owner


def _remember_channel(account_id: str, channel: Dict, scope_note: str = "") -> None:
    store = _account_store()
    slot = dict(store["accounts"].get(account_id) or {})
    slot["channel_id"] = str(channel.get("id") or "")
    slot["channel_title"] = str(channel.get("title") or "")
    slot["channel_thumbnail"] = str(channel.get("thumbnail") or "")
    slot["scope_note"] = scope_note
    store["accounts"][account_id] = slot
    _write_account_store(store)


def refresh_channel_profile(account_id: str = "") -> Dict:
    """Read the signed-in channel. A token from before the read scope keeps working for uploads."""
    import requests

    account_id = account_id or _active_account_id() or "default"
    if not _token_for(account_id):
        return _public_account(account_id, _active_account_id())
    try:
        access = _access_token(account_id)
    except RuntimeError as exc:
        _remember_channel(account_id, {}, "")
        raise RuntimeError(str(exc)[:240]) from exc
    response = requests.get(CHANNELS_URL, headers={"Authorization": f"Bearer {access}"}, timeout=30)
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code == 403:
        store = _account_store()
        slot = dict(store["accounts"].get(account_id) or {})
        slot["scope_note"] = _SCOPE_NOTE
        store["accounts"][account_id] = slot
        _write_account_store(store)
        return _public_account(account_id, _active_account_id())
    if response.status_code >= 400:
        message = ""
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                message = str(error.get("message") or "")
        if _auth_expired(message):
            _mark_auth_error(account_id, _AUTH_EXPIRED)
            raise RuntimeError(_AUTH_EXPIRED)
        raise RuntimeError(message[:240] or f"YouTube did not return the channel ({response.status_code}).")
    items = payload.get("items") if isinstance(payload, dict) else None
    item = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else {}
    snippet = item.get("snippet") if isinstance(item.get("snippet"), dict) else {}
    thumbnails = snippet.get("thumbnails") if isinstance(snippet.get("thumbnails"), dict) else {}
    thumbnail = ""
    for key in ("default", "medium", "high"):
        entry = thumbnails.get(key)
        if isinstance(entry, dict) and entry.get("url"):
            thumbnail = str(entry["url"])
            break
    _remember_channel(account_id, {
        "id": item.get("id") or "",
        "title": snippet.get("title") or "",
        "thumbnail": thumbnail,
    })
    account_id = _claim_channel(account_id)
    return _public_account(account_id, _active_account_id())
