"""Local, configurable highlight scoring and diversity selection."""
from __future__ import annotations

import json
import os
import re
from difflib import SequenceMatcher
from typing import Dict, Iterable, List, Mapping, Optional


DEFAULT_SCORE_WEIGHTS = {
    "entertainment": 20,
    "surprise": 15,
    "visual_interest": 15,
    "audience_engagement": 15,
    "emotional_impact": 10,
    "storytelling": 10,
    "shareability": 10,
    "audio_dialogue": 5,
}


def normalize_weights(weights: Optional[Mapping[str, object]] = None) -> Dict[str, float]:
    """Return non-negative weights normalized to 100; unknown keys are ignored."""
    merged = dict(DEFAULT_SCORE_WEIGHTS)
    if weights:
        for key in merged:
            try:
                value = float(weights.get(key, merged[key]))
            except (TypeError, ValueError):
                value = float(merged[key])
            merged[key] = max(0.0, value)
    total = sum(merged.values())
    if total <= 0:
        return {key: float(value) for key, value in DEFAULT_SCORE_WEIGHTS.items()}
    return {key: value * 100.0 / total for key, value in merged.items()}


def configured_weights() -> Dict[str, float]:
    raw = os.getenv("HIGHLIGHT_SCORE_WEIGHTS", "").strip()
    if not raw:
        return normalize_weights()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return normalize_weights()
    return normalize_weights(data if isinstance(data, dict) else None)


def weighted_score(ratings: object, fallback: object = 50, weights=None) -> int:
    """Score an LLM candidate from 0-100 using the configured rubric."""
    criteria = normalize_weights(weights or configured_weights())
    try:
        fallback_value = max(0.0, min(100.0, float(fallback)))
    except (TypeError, ValueError):
        fallback_value = 50.0
    if not isinstance(ratings, Mapping):
        return round(fallback_value)
    values = []
    for key, weight in criteria.items():
        try:
            rating = max(0.0, min(100.0, float(ratings.get(key, fallback_value))))
        except (TypeError, ValueError):
            rating = fallback_value
        values.append(weight * rating)
    return round(sum(values) / 100.0)


def _words(candidate: Mapping) -> set[str]:
    text = " ".join(str(candidate.get(key, "")) for key in ("title", "description", "main_event"))
    common = {"the", "and", "for", "with", "that", "this", "from", "into", "when", "what",
              "your", "you", "they", "then", "there", "here", "game", "gameplay", "video",
              "clip", "moment", "speech", "line", "event", "scene", "gta", "short", "has",
              "distinct", "setup", "payoff", "clear", "unique", "unfolds", "resolves",
              "viewer", "viewers", "unexpected", "happens", "watch", "through"}
    return {word for word in re.findall(r"[a-z0-9]+", text.casefold())
            if len(word) > 2 and word not in common and not word.isdigit()}


def semantically_similar(first: Mapping, second: Mapping) -> bool:
    """Conservative duplicate check using overlap plus the event descriptions."""
    a, b = _words(first), _words(second)
    if not a or not b:
        return False
    union = len(a | b)
    jaccard = len(a & b) / union if union else 0.0
    text_a = " ".join(sorted(a))
    text_b = " ".join(sorted(b))
    return jaccard >= 0.72 or SequenceMatcher(None, text_a, text_b).ratio() >= 0.86


def select_diverse_highlights(
    candidates: Iterable[Dict], count: int, duration: float = 0.0,
) -> List[Dict]:
    """Greedily rank verified candidates, favor novelty and useful time coverage."""
    remaining = list(candidates)
    selected: List[Dict] = []
    while remaining and len(selected) < max(0, int(count)):
        viable = []
        for candidate in remaining:
            if any(semantically_similar(candidate, chosen) or _substantial_overlap(candidate, chosen)
                   for chosen in selected):
                continue
            center = (float(candidate.get("start_time", 0)) + float(candidate.get("end_time", 0))) / 2
            spacing = 0.0
            if selected and duration > 0:
                nearest = min(abs(center - (float(item.get("start_time", 0)) + float(item.get("end_time", 0))) / 2)
                              for item in selected)
                spacing = min(6.0, nearest / duration * 18)
            effective = float(candidate.get("score", 0)) + spacing
            viable.append((effective, float(candidate.get("score", 0)), candidate))
        if not viable:
            break
        effective, _score, chosen = max(viable, key=lambda item: (item[0], item[1]))
        chosen["selection_score"] = round(effective, 2)
        selected.append(chosen)
        remaining.remove(chosen)
    return sorted(selected, key=lambda item: float(item.get("score", 0)), reverse=True)


def _substantial_overlap(first: Mapping, second: Mapping) -> bool:
    try:
        a0, a1 = float(first["start_time"]), float(first["end_time"])
        b0, b1 = float(second["start_time"]), float(second["end_time"])
    except (KeyError, TypeError, ValueError):
        return False
    overlap = min(a1, b1) - max(a0, b0)
    shorter = min(a1 - a0, b1 - b0)
    return shorter > 0 and overlap >= 0.5 * shorter
