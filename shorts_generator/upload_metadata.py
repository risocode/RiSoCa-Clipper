"""Transcript-grounded upload titles, descriptions, hashtags, and thumbnail text."""
from __future__ import annotations

import re
from collections import Counter
from typing import Dict, List


_STOP_WORDS = {
    "a", "about", "after", "again", "all", "also", "am", "an", "and", "any",
    "are", "as", "at", "be", "because", "been", "before", "being", "but", "by",
    "can", "could", "did", "do", "does", "doing", "down", "during", "each",
    "few", "for", "from", "further", "get", "got", "had", "has", "have", "having",
    "he", "her", "here", "hers", "him", "his", "how", "i", "if", "in", "into",
    "is", "it", "its", "just", "me", "more", "most", "my", "no", "nor", "not",
    "of", "off", "on", "once", "only", "or", "other", "our", "out", "over",
    "own", "same", "she", "should", "so", "some", "such", "than", "that", "the",
    "their", "them", "then", "there", "these", "they", "this", "those", "through",
    "to", "too", "under", "until", "up", "us", "very", "was", "we", "were",
    "what", "when", "where", "which", "while", "who", "whom", "why", "will",
    "with", "would", "you", "your",
}


DEFAULT_HASHTAGS = [
    "#Gaming", "#GTA6", "#GTA", "#GrandTheftAuto", "#Gamer",
    "#VideoGames", "#GameClips", "#Reels", "#GamingCommunity", "#Gameplay",
]
CLIP_HASHTAG_COUNT = 5
HASHTAG_LIMIT = len(DEFAULT_HASHTAGS) + CLIP_HASHTAG_COUNT
HASHTAG_PATTERN = re.compile(r"#[A-Za-z0-9_]{2,32}")


def compose_hashtags(candidates: List[str], short: bool = True) -> List[str]:
    """Return the default hashtags, then up to five clip hashtags with no repeats."""
    seen = {tag.casefold() for tag in DEFAULT_HASHTAGS}
    chosen: List[str] = []
    for raw in candidates:
        tag = "#" + re.sub(r"[^A-Za-z0-9_]", "", str(raw or "").lstrip("#"))
        if not HASHTAG_PATTERN.fullmatch(tag) or tag.casefold() in seen:
            continue
        if tag.casefold() == "#shorts" and not short:
            continue
        seen.add(tag.casefold())
        chosen.append(tag)
        if len(chosen) == CLIP_HASHTAG_COUNT:
            break
    return [*DEFAULT_HASHTAGS, *chosen]


def hashtags_in_text(text: str) -> List[str]:
    """List the hashtags written in a description, without repeats, up to the limit."""
    found: List[str] = []
    seen = set()
    for tag in HASHTAG_PATTERN.findall(str(text or "")):
        if tag.casefold() not in seen:
            seen.add(tag.casefold())
            found.append(tag)
    return found[:HASHTAG_LIMIT]


def _clip_transcript(segments: List[Dict], clip: Dict) -> str:
    start = float(clip.get("start_time") or 0)
    end = float(clip.get("end_time") or start)
    selected = [
        str(segment.get("text") or "").strip()
        for segment in segments
        if float(segment.get("end") or 0) > start
        and float(segment.get("start") or 0) < end
        and str(segment.get("text") or "").strip()
    ]
    return " ".join(selected)


def _hashtag_words(transcript_text: str, title: str, limit: int = 4) -> List[str]:
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9']{1,24}", transcript_text)
    counts = Counter(token.casefold().replace("'", "") for token in tokens)
    original = {}
    for token in tokens:
        normalized = token.casefold().replace("'", "")
        original.setdefault(normalized, token)
    title_words = {
        token.casefold().replace("'", "")
        for token in re.findall(r"[A-Za-z][A-Za-z0-9']{1,24}", title)
    }
    ranked = []
    for normalized, count in counts.items():
        if normalized in _STOP_WORDS or len(normalized) < 3:
            continue
        score = count + (2.5 if normalized in title_words else 0)
        ranked.append((score, count, normalized))
    ranked.sort(key=lambda item: (-item[0], -item[1], item[2]))

    hashtags = []
    for _score, _count, normalized in ranked:
        raw = original[normalized]
        tag_word = raw.upper() if raw.isupper() else raw[:1].upper() + raw[1:]
        tag = "#" + re.sub(r"[^A-Za-z0-9]", "", tag_word)
        if tag.casefold() not in {value.casefold() for value in hashtags}:
            hashtags.append(tag)
        if len(hashtags) >= limit:
            break
    return hashtags


def _fallback_thumbnail_hooks(title: str, hook_sentence: str, transcript_text: str) -> List[str]:
    candidates = []
    source_terms = {
        word.casefold()
        for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9'’-]*", f"{hook_sentence} {transcript_text}")
    }

    def add_phrase(value: str, take: str = "first") -> None:
        words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'’-]*", value)
        if not words:
            return
        if len(words) > 5:
            words = words[:5] if take == "first" else words[-5:]
        if any(word.casefold() not in source_terms for word in words):
            return
        phrase = " ".join(words).strip()
        if phrase and phrase.casefold() not in {item.casefold() for item in candidates}:
            candidates.append(phrase)

    add_phrase(title)
    add_phrase(hook_sentence)
    add_phrase(hook_sentence, "last")
    sentences = re.split(r"(?<=[.!?])\s+", transcript_text)
    for sentence in sentences:
        add_phrase(sentence)
        add_phrase(sentence, "last")
        words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'’-]*", sentence)
        # A few short, literal transcript phrases provide distinct alternatives
        # without inventing a promise or outcome for the thumbnail.
        for offset in range(0, max(0, len(words) - 1), 3):
            phrase = " ".join(words[offset:offset + 5]).strip()
            if 2 <= len(phrase.split()) <= 5 and phrase.casefold() not in {x.casefold() for x in candidates}:
                candidates.append(phrase)
            if len(candidates) >= 3:
                break
        if len(candidates) >= 3:
            break
    # Very short or empty transcripts may not contain three distinct grounded
    # phrases. Repeat an available source phrase rather than inventing one.
    while candidates and len(candidates) < 3:
        candidates.append(candidates[0])
    return candidates[:3]


def _clean_thumbnail_hooks(value, title: str, hook_sentence: str, transcript_text: str) -> List[str]:
    source_terms = {
        word.casefold()
        for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9'’-]*", f"{hook_sentence} {transcript_text}")
    }
    hooks = []
    if isinstance(value, list):
        for item in value:
            phrase = " ".join(str(item or "").split()).strip(" .!?")
            words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'’-]*", phrase)
            if not phrase or len(phrase) > 48 or not 2 <= len(words) <= 6:
                continue
            if any(word.casefold() not in source_terms for word in words):
                continue
            if phrase.casefold() not in {hook.casefold() for hook in hooks}:
                hooks.append(phrase)
            if len(hooks) == 3:
                break
    if len(hooks) == 3:
        return hooks
    return _fallback_thumbnail_hooks(title, hook_sentence, transcript_text)


def build_upload_metadata(
    transcript_segments: List[Dict], clip: Dict, aspect_ratio: str = "9:16",
) -> Dict:
    """Create compact, editable metadata suggestions from the selected passage."""
    passage = _clip_transcript(transcript_segments, clip)
    hook = str(clip.get("hook_sentence") or "").strip()
    from .highlights import _format_hook_title

    raw_hook = " ".join(str(clip.get("hook_title") or "").split())
    hook_title = _format_hook_title(raw_hook) if raw_hook else ""
    plain_title = " ".join(str(clip.get("title") or "Untitled clip").split())
    title = hook_title or _format_hook_title(plain_title) or plain_title
    stored_duration = clip.get("duration")
    if stored_duration:
        duration = float(stored_duration)
    else:
        duration = float(clip.get("end_time") or 0) - float(clip.get("start_time") or 0)
    is_short = aspect_ratio == "9:16" and (duration <= 0 or duration <= 180)
    clip_candidates: List[str] = ["#Shorts"] if is_short else []
    for word in re.findall(r"[A-Za-z][A-Za-z0-9']{2,24}", title):
        clean = re.sub(r"[^A-Za-z0-9]", "", word)
        if clean.casefold() in _STOP_WORDS or len(clean) < 4:
            continue
        clip_candidates.append("#" + (clean if clean.isupper() else clean[:1].upper() + clean[1:]))
    clip_candidates.extend(_hashtag_words(passage or hook, title, limit=8))
    hashtags = compose_hashtags(clip_candidates, short=is_short)

    description_source = hook or passage
    sentences = re.split(r"(?<=[.!?])\s+", description_source.strip())
    summary = " ".join(sentence for sentence in sentences[:2] if sentence)[:500].strip() or title
    description = f"{title}\n\n{summary}\n\n{' '.join(hashtags)}"
    plain_tags = []
    for tag in hashtags:
        word = tag.lstrip("#").strip()
        if word and word.casefold() not in {item.casefold() for item in plain_tags}:
            plain_tags.append(word[:30])

    hooks = _clean_thumbnail_hooks(
        clip.get("thumbnail_hooks"), title, hook, passage,
    )
    if hook_title:
        hooks = [hook_title] + [item for item in hooks if item.casefold() != hook_title.casefold()]
        hooks = hooks[:3]
    return {
        "title": title[:100],
        "description": description[:5000],
        "hashtags": hashtags,
        "tags": plain_tags,
        "category_id": "20",
        "category_label": "Gaming",
        "default_language": "en",
        "privacy_status": "private",
        "made_for_kids": False,
        "youtube_format": "short" if is_short else "video",
        "publish_at": "",
        "publish_at_utc": "",
        "youtube_status": "ready",
        "youtube_video_id": "",
        "youtube_error": "",
        "thumbnail_hooks": hooks,
        "selected_thumbnail_hook": 0,
    }
