"""Choose an installed local model for each kind of work.

Text jobs stay on text models. A vision model is used for frames only.
Nothing here contacts a cloud model or downloads a new one.
"""
from __future__ import annotations

import re
from typing import Dict, Iterable, List


MODES = ("automatic", "balanced", "quality", "manual")
_SIZE = re.compile(r"(?<![0-9])(\d+(?:\.\d+)?)b\b", re.IGNORECASE)


def model_size(name: str) -> float:
    match = _SIZE.search(str(name or ""))
    return float(match.group(1)) if match else 0.0


def is_vision_model(item: Dict) -> bool:
    if item.get("vision") is True:
        return True
    name = str(item.get("name") or "").casefold()
    return "vl" in name or "vision" in name


def route_models(models: Iterable, mode: str = "automatic", manual_model: str = "") -> Dict[str, str]:
    """Return the highlight, title, and vision models for one installed inventory."""
    selected_mode = str(mode or "automatic").strip().lower()
    if selected_mode not in MODES:
        raise ValueError("Choose Automatic, Balanced, Quality, or Manual.")
    named = _named_models(models)
    if not named:
        raise ValueError("No local AI model is installed on this machine.")
    vision_items = [item for item in named if is_vision_model(item)]
    text_items = [item for item in named if not is_vision_model(item)]
    writers = text_items or vision_items
    fast = _smallest(writers)
    reasoning = _reasoning_model(writers)
    strongest = _largest(writers)
    vision_name = vision_items[0]["name"] if vision_items else ""

    if selected_mode == "manual":
        manual = str(manual_model or "").strip()
        match = next((item for item in named if item["name"] == manual), None)
        if match is None:
            raise ValueError(f"{manual or 'That model'} is not installed on this machine.")
        if is_vision_model(match) and text_items:
            highlight = reasoning["name"]
            vision_name = match["name"]
            summary = (
                f"Manual vision model {manual} stays on frames. "
                f"Highlights use {highlight}."
            )
        else:
            highlight = match["name"]
            summary = f"Manual mode uses {highlight} for highlights."
        copy = fast["name"]
    elif selected_mode == "quality":
        highlight = strongest["name"]
        copy = highlight
        summary = f"Quality mode uses {highlight} for highlights and titles."
    else:
        highlight = reasoning["name"]
        copy = fast["name"]
        label = "Automatic" if selected_mode == "automatic" else "Balanced"
        summary = f"{label} mode uses {highlight} for highlights and {copy} for titles."
    if vision_name and vision_name != highlight:
        summary += f" Frames use {vision_name}."
    elif not vision_name:
        summary += " No vision model is installed, so frame description stays off."
    elif not text_items:
        summary += " That model also reads frames because it is the only one installed."
    return {
        "mode": selected_mode,
        "highlight_model": highlight,
        "copy_model": copy,
        "vision_model": vision_name,
        "summary": summary,
    }


def _named_models(models: Iterable) -> List[Dict]:
    named = []
    seen = set()
    for item in models or []:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        named.append({"name": name, "vision": bool(item.get("vision"))})
    return named


def _smallest(models: List[Dict]) -> Dict:
    return min(models, key=lambda item: (model_size(item["name"]) or 999, item["name"]))


def _largest(models: List[Dict]) -> Dict:
    return max(models, key=lambda item: (model_size(item["name"]), item["name"]))


def _reasoning_model(models: List[Dict]) -> Dict:
    """Prefer a 7B-class text model. A much larger model is not assumed to fit."""
    preferred = [item for item in models if 6 <= model_size(item["name"]) <= 9]
    if preferred:
        return min(preferred, key=lambda item: (abs(model_size(item["name"]) - 7), item["name"]))
    return _largest(models)


_GROK_FLAGSHIP = re.compile(r"^grok-(\d+)\.(\d+)$", re.IGNORECASE)


def route_grok_models(models: Iterable, mode: str = "automatic", manual_model: str = "") -> Dict[str, str]:
    """Pick a Grok model for highlight ranking and a Grok model for short titles."""
    selected_mode = str(mode or "automatic").strip().lower()
    if selected_mode not in MODES:
        raise ValueError("Choose Automatic, Balanced, Quality, or Manual.")
    names = _grok_names(models)
    if not names:
        raise ValueError("Grok did not return a model list.")
    highlight = _grok_highlight(names, selected_mode)
    copy = highlight if selected_mode == "quality" else _grok_copy(names, highlight)
    manual = str(manual_model or "").strip()
    if selected_mode == "manual":
        if manual not in names:
            raise ValueError(f"{manual or 'That model'} is not in the Grok model list.")
        highlight = manual
    vision = highlight
    if selected_mode == "manual":
        summary = f"Manual mode uses {highlight} for highlights and frames, and {copy} for titles."
    elif selected_mode == "quality":
        summary = f"Quality mode uses {highlight} for highlights, titles, and frames."
    else:
        label = "Automatic" if selected_mode == "automatic" else "Balanced"
        summary = f"{label} mode uses {highlight} for highlights and frames, and {copy} for titles."
    return {
        "mode": selected_mode,
        "highlight_model": highlight,
        "copy_model": copy,
        "vision_model": vision,
        "summary": summary,
    }


def _grok_names(models: Iterable) -> List[str]:
    names = []
    for item in models or []:
        if isinstance(item, dict):
            item = item.get("name") or item.get("id") or ""
        name = str(item or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def _grok_flagship_key(name: str):
    match = _GROK_FLAGSHIP.match(name.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)))


def _grok_flagships(names: List[str]) -> List[str]:
    return sorted((name for name in names if _grok_flagship_key(name)), key=_grok_flagship_key)


def _grok_highlight(names: List[str], mode: str) -> str:
    flagships = _grok_flagships(names)
    if flagships:
        if mode == "balanced" and len(flagships) >= 3:
            return flagships[-2]
        return flagships[-1]
    reasoning = [
        name for name in names
        if "reasoning" in name.casefold()
        and "non-reasoning" not in name.casefold()
        and "multi-agent" not in name.casefold()
    ]
    if reasoning:
        return sorted(reasoning)[-1]
    plain = [name for name in names if "multi-agent" not in name.casefold()]
    return sorted(plain or names)[-1]


def _grok_copy(names: List[str], highlight: str) -> str:
    fast = sorted(name for name in names if "non-reasoning" in name.casefold())
    if fast:
        return fast[0]
    flagships = _grok_flagships(names)
    if flagships:
        return flagships[0]
    plain = [
        name for name in names
        if "multi-agent" not in name.casefold() and "reasoning" not in name.casefold()
    ]
    return sorted(plain)[0] if plain else highlight
