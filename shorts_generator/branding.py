"""Discover and select RiSoCa clip branding overlays.

Assets live under the project branding folders. Filenames are never renamed;
new versions (v3, v4, …) are picked up automatically by scanning.
"""
from __future__ import annotations

import random
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from .ai_resources import PROJECT_ROOT

VERSION_RE = re.compile(r"(?:^|[-_])v(\d+)\.(?:png|webp|jpg|jpeg)$", re.IGNORECASE)
TOP_LOGO_KIND = "top_logo"
BOTTOM_FOLLOW_KIND = "bottom_follow"
SECOND_LOGO_FILENAME = "gta6-logo.png"
KIND_FOLDERS = {
    TOP_LOGO_KIND: "top-logo",
    BOTTOM_FOLLOW_KIND: "bottom-follow",
}

DEFAULT_BRANDING_SETTINGS: Dict[str, Any] = {
    "branding_top_logo": True,
    "branding_bottom_follow": True,
    "branding_random": True,
    "branding_top_logo_version": "random",
    "branding_bottom_follow_version": "random",
    "branding_top_logo_width": 46,
    "branding_top_logo_opacity": 79,
    "branding_top_logo_margin": 4,
    "branding_title_margin": 18,
    "branding_title_font_size": 40,
    "branding_title_font_family": "DejaVu Sans",
    "branding_title_font_style": "bold_italic",
    "branding_second_logo": False,
    "branding_second_logo_width": 28,
    "branding_second_logo_opacity": 100,
    "branding_second_logo_margin": 4,
    "branding_bottom_follow_width": 67,
    "branding_bottom_follow_margin": 8,
    "branding_bottom_follow_duration": 0,
}


def branding_root() -> Path:
    """Prefer the existing `asssets/branding` tree; also accept `assets/branding`."""
    for relative in ("asssets/branding", "assets/branding"):
        candidate = (PROJECT_ROOT / relative).resolve()
        if candidate.is_dir():
            return candidate
    return (PROJECT_ROOT / "asssets" / "branding").resolve()


def _version_from_name(filename: str) -> Optional[int]:
    match = VERSION_RE.search(filename)
    return int(match.group(1)) if match else None


def _list_kind_assets(kind: str) -> List[Dict[str, Any]]:
    folder_name = KIND_FOLDERS[kind]
    directory = branding_root() / folder_name
    if not directory.is_dir():
        return []
    assets = []
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        if path.suffix.casefold() not in {".png", ".webp", ".jpg", ".jpeg"}:
            continue
        if path.stat().st_size < 32:
            continue
        version = _version_from_name(path.name)
        if version is None:
            continue
        assets.append({
            "kind": kind,
            "version": version,
            "version_label": f"v{version}",
            "filename": path.name,
            "path": str(path.resolve()),
            "url": f"/api/branding/assets/{kind}/{path.name}",
        })
    assets.sort(key=lambda item: (item["version"], item["filename"].casefold()))
    return assets


def discover_branding_assets() -> Dict[str, List[Dict[str, Any]]]:
    return {
        TOP_LOGO_KIND: _list_kind_assets(TOP_LOGO_KIND),
        BOTTOM_FOLLOW_KIND: _list_kind_assets(BOTTOM_FOLLOW_KIND),
    }


def branding_combinations() -> List[Dict[str, Any]]:
    assets = discover_branding_assets()
    combos = []
    for top in assets[TOP_LOGO_KIND]:
        for bottom in assets[BOTTOM_FOLLOW_KIND]:
            combos.append({
                "top_logo": top["filename"],
                "bottom_follow": bottom["filename"],
                "top_logo_url": top["url"],
                "bottom_follow_url": bottom["url"],
                "label": f"Logo {top['version_label']} + Follow {bottom['version_label']}",
            })
    return combos


def second_logo_asset() -> Optional[Dict[str, Any]]:
    """The optional GTA logo. It stays out of the random RiSoCa logo list."""
    directory = (branding_root() / KIND_FOLDERS[TOP_LOGO_KIND]).resolve()
    path = (directory / SECOND_LOGO_FILENAME).resolve()
    if path.parent != directory or not path.is_file() or path.stat().st_size < 32:
        return None
    return {
        "kind": TOP_LOGO_KIND,
        "filename": SECOND_LOGO_FILENAME,
        "path": str(path),
        "url": f"/api/branding/assets/{TOP_LOGO_KIND}/{SECOND_LOGO_FILENAME}",
    }


def find_branding_asset(kind: str, filename: str) -> Optional[Dict[str, Any]]:
    wanted = Path(str(filename or "")).name
    if not wanted or wanted != Path(wanted).name:
        return None
    if kind == TOP_LOGO_KIND and wanted == SECOND_LOGO_FILENAME:
        return second_logo_asset()
    for asset in _list_kind_assets(kind):
        if asset["filename"] == wanted:
            return asset
    return None


def resolve_asset_file(kind: str, filename: str) -> Optional[Path]:
    asset = find_branding_asset(kind, filename)
    if not asset:
        return None
    path = Path(asset["path"])
    return path if path.is_file() else None


def _pick_asset(
    kind: str,
    version_choice: str,
    *,
    force_random: bool,
    rng: random.Random,
) -> Optional[Dict[str, Any]]:
    assets = _list_kind_assets(kind)
    if not assets:
        return None
    choice = str(version_choice or "random").strip().casefold()
    if force_random or choice in {"", "random", "auto"}:
        return rng.choice(assets)
    if choice.startswith("v") and choice[1:].isdigit():
        version = int(choice[1:])
        matches = [item for item in assets if item["version"] == version]
        return matches[0] if matches else None
    if choice.isdigit():
        version = int(choice)
        matches = [item for item in assets if item["version"] == version]
        return matches[0] if matches else None
    match = find_branding_asset(kind, choice)
    return match


def normalize_branding_settings(raw: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    settings = dict(DEFAULT_BRANDING_SETTINGS)
    if isinstance(raw, dict):
        for key in DEFAULT_BRANDING_SETTINGS:
            if key in raw:
                settings[key] = raw[key]
    settings["branding_top_logo"] = bool(settings.get("branding_top_logo", True))
    settings["branding_bottom_follow"] = bool(settings.get("branding_bottom_follow", True))
    settings["branding_random"] = bool(settings.get("branding_random", True))
    settings["branding_second_logo"] = bool(settings.get("branding_second_logo", False))
    settings["branding_top_logo_version"] = str(
        settings.get("branding_top_logo_version") or "random"
    ).strip() or "random"
    settings["branding_bottom_follow_version"] = str(
        settings.get("branding_bottom_follow_version") or "random"
    ).strip() or "random"

    def clamp(name: str, low: int, high: int) -> None:
        try:
            settings[name] = max(low, min(high, int(settings[name])))
        except (TypeError, ValueError):
            settings[name] = DEFAULT_BRANDING_SETTINGS[name]

    clamp("branding_top_logo_width", 18, 90)
    clamp("branding_top_logo_opacity", 20, 100)
    clamp("branding_top_logo_margin", 1, 18)
    clamp("branding_title_margin", 8, 42)
    clamp("branding_title_font_size", 28, 84)
    title_style = str(settings.get("branding_title_font_style") or "").strip()
    settings["branding_title_font_style"] = title_style if title_style in {"regular", "bold", "italic", "bold_italic"} else "bold_italic"
    title_family = " ".join(str(settings.get("branding_title_font_family") or "").replace(",", " ").split())
    settings["branding_title_font_family"] = title_family or "DejaVu Sans"
    clamp("branding_second_logo_width", 16, 70)
    clamp("branding_second_logo_opacity", 20, 100)
    clamp("branding_second_logo_margin", 1, 18)
    clamp("branding_bottom_follow_width", 30, 95)
    clamp("branding_bottom_follow_margin", 2, 28)
    return settings


def public_branding_meta(selection: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    selection = selection or {}
    return {
        "top_logo": selection.get("top_logo"),
        "bottom_follow": selection.get("bottom_follow"),
        "randomized": bool(selection.get("randomized", False)),
        "top_logo_enabled": bool(selection.get("top_logo_enabled", False)),
        "bottom_follow_enabled": bool(selection.get("bottom_follow_enabled", False)),
        "top_logo_width": selection.get("top_logo_width"),
        "top_logo_opacity": selection.get("top_logo_opacity"),
        "top_logo_margin": selection.get("top_logo_margin"),
        "title_margin": selection.get("title_margin"),
        "title_font_size": selection.get("title_font_size"),
        "title_font_family": selection.get("title_font_family"),
        "title_font_style": selection.get("title_font_style"),
        "second_logo": selection.get("second_logo"),
        "second_logo_enabled": bool(selection.get("second_logo_enabled", False)),
        "second_logo_width": selection.get("second_logo_width"),
        "second_logo_opacity": selection.get("second_logo_opacity"),
        "second_logo_margin": selection.get("second_logo_margin"),
        "bottom_follow_width": selection.get("bottom_follow_width"),
        "bottom_follow_margin": selection.get("bottom_follow_margin"),
        "bottom_follow_duration": selection.get("bottom_follow_duration"),
    }


def select_clip_branding(
    settings: Optional[Dict[str, Any]] = None,
    *,
    previous: Optional[Dict[str, Any]] = None,
    mode: str = "new",
    rng: Optional[random.Random] = None,
) -> Dict[str, Any]:
    """Pick branding for one clip.

    mode:
      - new: fresh selection from settings
      - retain: keep previous filenames when still valid
      - reroll: force a new random/manual pick
    """
    cfg = normalize_branding_settings(settings)
    picker = rng or random.Random()
    mode_name = str(mode or "new").strip().casefold()
    if mode_name not in {"new", "retain", "reroll"}:
        mode_name = "new"

    previous = previous or {}
    force_random = bool(cfg["branding_random"]) or mode_name == "reroll"

    top_enabled = bool(cfg["branding_top_logo"])
    second_enabled = bool(cfg["branding_second_logo"])
    bottom_enabled = bool(cfg["branding_bottom_follow"])
    randomized = bool(cfg["branding_random"]) or mode_name == "reroll"

    top_asset = None
    bottom_asset = None

    if mode_name == "retain" and previous:
        if top_enabled and previous.get("top_logo"):
            top_asset = find_branding_asset(TOP_LOGO_KIND, previous["top_logo"])
        if bottom_enabled and previous.get("bottom_follow"):
            bottom_asset = find_branding_asset(BOTTOM_FOLLOW_KIND, previous["bottom_follow"])
        randomized = bool(previous.get("randomized", randomized))

    if top_enabled and top_asset is None:
        top_asset = _pick_asset(
            TOP_LOGO_KIND, cfg["branding_top_logo_version"],
            force_random=force_random and mode_name != "retain",
            rng=picker,
        )
        if top_asset is None and not force_random:
            top_asset = _pick_asset(TOP_LOGO_KIND, "random", force_random=True, rng=picker)

    second_asset = second_logo_asset() if second_enabled else None

    if bottom_enabled and bottom_asset is None:
        bottom_asset = _pick_asset(
            BOTTOM_FOLLOW_KIND, cfg["branding_bottom_follow_version"],
            force_random=force_random and mode_name != "retain",
            rng=picker,
        )
        if bottom_asset is None and not force_random:
            bottom_asset = _pick_asset(BOTTOM_FOLLOW_KIND, "random", force_random=True, rng=picker)

    selection = {
        "top_logo_enabled": bool(top_enabled and top_asset),
        "bottom_follow_enabled": bool(bottom_enabled and bottom_asset),
        "top_logo": top_asset["filename"] if top_asset else None,
        "bottom_follow": bottom_asset["filename"] if bottom_asset else None,
        "top_logo_path": top_asset["path"] if top_asset else None,
        "bottom_follow_path": bottom_asset["path"] if bottom_asset else None,
        "randomized": bool(randomized and (top_enabled or bottom_enabled)),
        "top_logo_width": cfg["branding_top_logo_width"],
        "top_logo_opacity": cfg["branding_top_logo_opacity"],
        "top_logo_margin": cfg["branding_top_logo_margin"],
        "title_margin": cfg["branding_title_margin"],
        "title_font_size": cfg["branding_title_font_size"],
        "title_font_family": cfg["branding_title_font_family"],
        "title_font_style": cfg["branding_title_font_style"],
        "second_logo_enabled": bool(second_enabled and second_asset),
        "second_logo": second_asset["filename"] if second_asset else None,
        "second_logo_path": second_asset["path"] if second_asset else None,
        "second_logo_width": cfg["branding_second_logo_width"],
        "second_logo_opacity": cfg["branding_second_logo_opacity"],
        "second_logo_margin": cfg["branding_second_logo_margin"],
        "bottom_follow_width": cfg["branding_bottom_follow_width"],
        "bottom_follow_margin": cfg["branding_bottom_follow_margin"],
        "bottom_follow_duration": cfg["branding_bottom_follow_duration"],
    }
    return selection
