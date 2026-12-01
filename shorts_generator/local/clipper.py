"""Single-pass FFmpeg clipping with native-resolution framing and captions."""
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import textwrap
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

from ..branding import branding_title_fonts, public_branding_meta, select_clip_branding
from ..config import LOCAL_OUTPUT_DIR
from .reframing import estimate_subject_crop


CAPTION_FONT_CHOICES = (
    "Arial", "Roboto", "Montserrat", "Poppins", "Bebas Neue", "Anton", "Oswald",
    "Impact", "Segoe UI", "DejaVu Sans", "Lato", "Noto Sans", "Liberation Sans", "Ubuntu",
)
CAPTION_FONT_STYLES = {"regular": (0, 0), "bold": (-1, 0), "italic": (0, -1), "bold_italic": (-1, -1)}


def _font_roots() -> List[Path]:
    roots = []
    windir = os.getenv("WINDIR") or os.getenv("SystemRoot")
    local = os.getenv("LOCALAPPDATA")
    if windir:
        roots.append(Path(windir) / "Fonts")
    if local:
        roots.append(Path(local) / "Microsoft" / "Windows" / "Fonts")
    roots.extend((Path(__file__).resolve().parents[2] / "AI" / "Fonts", Path("/usr/share/fonts"), Path("/usr/local/share/fonts")))
    return [root for root in roots if root.is_dir()]


def find_caption_font_file(family: str) -> Optional[Path]:
    """Locate an installed font file for libass; browser fonts are not sufficient."""
    wanted = " ".join(str(family or "").replace(",", " ").split()).casefold()
    if wanted:
        for item in branding_title_fonts():
            names = {item["family"].casefold(), str(item.get("ass_family") or "").casefold()}
            if wanted in names:
                candidate = Path(item["path"])
                if candidate.is_file():
                    return candidate.resolve()
    if family not in CAPTION_FONT_CHOICES:
        return None
    roots = _font_roots()
    wanted = re.sub(r"[^a-z0-9]", "", family.casefold())
    try:
        import winreg
        for hive, key_path in (
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"),
        ):
            try:
                with winreg.OpenKey(hive, key_path) as key:
                    for index in range(winreg.QueryInfoKey(key)[1]):
                        name, value, _kind = winreg.EnumValue(key, index)
                        compact_name = re.sub(r"[^a-z0-9]", "", name.casefold())
                        if wanted not in compact_name:
                            continue
                        font_path = Path(value)
                        candidates = [font_path] if font_path.is_absolute() else [root / font_path for root in roots]
                        for candidate in candidates:
                            if candidate.is_file():
                                return candidate.resolve()
            except OSError:
                continue
    except ImportError:
        pass
    for root in roots:
        try:
            for candidate in root.rglob("*"):
                if candidate.suffix.casefold() not in {".ttf", ".otf", ".ttc"}:
                    continue
                stem = re.sub(r"[^a-z0-9]", "", candidate.stem.casefold())
                if stem == wanted or stem.startswith(wanted):
                    return candidate.resolve()
        except OSError:
            continue
    return None


def available_caption_fonts() -> List[str]:
    return [family for family in CAPTION_FONT_CHOICES if find_caption_font_file(family)]


def available_title_fonts() -> List[str]:
    """System caption fonts plus every font file in branding/font-style."""
    families = [item["family"] for item in branding_title_fonts()]
    for family in available_caption_fonts():
        if family.casefold() not in {item.casefold() for item in families}:
            families.append(family)
    return families


class CancelledError(RuntimeError):
    """Raised when a dashboard user cancels a running render."""


def _ratio(aspect_ratio: str) -> float:
    try:
        w, h = aspect_ratio.split(":")
        return float(w) / float(h)
    except (ValueError, ZeroDivisionError):
        return 9.0 / 16.0


def _srt_timestamp(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d},{millis:03d}"


def _ass_timestamp(seconds: float) -> str:
    centiseconds = max(0, int(round(seconds * 100)))
    hours, remainder = divmod(centiseconds, 360_000)
    minutes, remainder = divmod(remainder, 6_000)
    whole_seconds, fraction = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{whole_seconds:02d}.{fraction:02d}"


def _join_caption_words(words: List[Dict]) -> str:
    text = ""
    for word in words:
        token = str(word["text"]).strip()
        if not token:
            continue
        no_space = bool(re.match(r"^[,.;:!?%\)\]\}’']", token))
        text += ("" if not text or no_space else " ") + token
    return text


def _caption_token_lines(words: List[Dict], width: int = 30) -> List[List[Dict]]:
    lines: List[List[Dict]] = [[]]
    line_length = 0
    for index, word in enumerate(words):
        token = str(word["text"]).strip()
        punctuation = bool(re.match(r"^[,.;:!?%\)\]\}’']", token))
        separator = " " if lines[-1] and not punctuation else ""
        if lines[-1] and line_length + len(separator) + len(token) > width:
            lines.append([])
            line_length = 0
            separator = ""
        lines[-1].append({**word, "index": index, "separator": separator})
        line_length += len(separator) + len(token)
    return lines


def _caption_groups(
    transcript_segments: List[Dict], start_time: float, end_time: float, wrap_width: int = 30,
) -> List[Dict]:
    """Build short readable caption phrases, retaining word-level speech times."""
    groups: List[Dict] = []
    clip_duration = max(0.0, end_time - start_time)
    for segment in transcript_segments:
        source_start = float(segment.get("start", 0))
        source_end = float(segment.get("end", 0))
        if source_end <= start_time or source_start >= end_time:
            continue
        timed_words = []
        for word in segment.get("words") or []:
            raw = str(word.get("word", word.get("text", "")) or "")
            if not raw.strip():
                continue
            word_start = float(word.get("start", source_start))
            word_end = float(word.get("end", source_end))
            if word_end <= start_time or word_start >= end_time or word_end <= word_start:
                continue
            token = raw.strip()
            if not re.search(r"\w", token) and timed_words:
                timed_words[-1]["text"] += token
                timed_words[-1]["end"] = min(
                    clip_duration, max(timed_words[-1]["end"], word_end - start_time)
                )
                continue
            timed_words.append({
                "start": max(0.0, word_start - start_time),
                "end": min(clip_duration, word_end - start_time),
                "text": token,
            })

        if not timed_words:
            text = str(segment.get("text") or "").strip().replace("\r", "").replace("\n", " ")
            if text:
                groups.append({
                    "start": max(0.0, source_start - start_time),
                    "end": min(clip_duration, source_end - start_time),
                    "words": [],
                    "text": text,
                })
            continue

        current: List[Dict] = []
        for word in timed_words:
            candidate = _join_caption_words(current + [word])
            ends_sentence = bool(current and re.search(r"[.!?][\"’']?$", current[-1]["text"].strip()))
            if current and (len(current) >= 6 or len(candidate) > wrap_width or ends_sentence):
                groups.append({
                    "start": current[0]["start"], "end": current[-1]["end"],
                    "words": current, "text": _join_caption_words(current),
                })
                current = []
            current.append(word)
        if current:
            groups.append({
                "start": current[0]["start"], "end": current[-1]["end"],
                "words": current, "text": _join_caption_words(current),
            })

    groups.sort(key=lambda group: (group["start"], group["end"]))
    for index, group in enumerate(groups):
        next_start = groups[index + 1]["start"] if index + 1 < len(groups) else clip_duration
        readable_end = (
            max(group["end"], group["start"] + 0.55) if group["words"] else group["end"]
        )
        group["display_end"] = min(
            next_start,
            clip_duration,
            readable_end,
        )
        if group["words"]:
            group["token_lines"] = _caption_token_lines(group["words"], width=wrap_width)
            group["lines"] = [
                "".join(item["separator"] + str(item["text"]).strip() for item in line)
                for line in group["token_lines"]
            ]
        else:
            group["lines"] = textwrap.wrap(
                group["text"], width=wrap_width, break_long_words=False, break_on_hyphens=False
            ) or [group["text"]]
    return groups


def _write_clip_captions(
    transcript_segments: List[Dict], start_time: float, end_time: float, out_path: str
) -> str:
    lines: List[str] = []
    index = 1
    for group in _caption_groups(transcript_segments, start_time, end_time):
        if group["display_end"] <= group["start"]:
            continue
        lines.extend([
            str(index),
            f"{_srt_timestamp(group['start'])} --> {_srt_timestamp(group['display_end'])}",
            "\n".join(group["lines"]),
            "",
        ])
        index += 1
    caption_path = os.path.splitext(out_path)[0] + ".srt"
    with open(caption_path, "w", encoding="utf-8-sig", newline="\n") as f:
        f.write("\n".join(lines))
    return caption_path


def _ass_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def _restore_highlight_tail(words: List[str], source: List[str], phrases: List[str]) -> List[str]:
    """Keep the rest of a highlight phrase when the title cut lands in the middle of it."""
    if not words or not source or not phrases:
        return words
    start = next((index for index in range(len(source) - len(words) + 1) if source[index:index + len(words)] == words), None)
    if start is None:
        return words
    cursor = start + len(words)
    for phrase in phrases:
        tokens = phrase.split()
        if not tokens:
            continue
        for phrase_start in range(max(0, cursor - len(tokens) + 1), cursor + 1):
            phrase_end = phrase_start + len(tokens)
            if phrase_end <= cursor or phrase_end > len(source):
                continue
            if source[phrase_start:phrase_end] == tokens:
                return words + source[cursor:phrase_end]
    return words


def _hook_title_lines(title: str, highlight: Optional[str] = None) -> List[str]:
    """Turn a clip title into one or two centered lines under the top logo.

    The first three words stay on line one. Word four onward goes on line two.
    A title of three words or fewer stays on one line. Any yellow-word phrase
    that the cut splits is kept whole.
    """
    from ..highlights import _format_hook_title

    text = _format_hook_title(title)
    if not text:
        return []
    words = text.upper().split()
    source = [token.upper() for token in re.findall(r"[A-Za-z0-9]+", str(title or ""))]
    phrases = _title_highlight_phrases(None if highlight is None else {"title_highlight": highlight})
    words = _restore_highlight_tail(words, source, phrases)
    if len(words) <= 3:
        return [" ".join(words)]
    return [" ".join(words[:3]), " ".join(words[3:])]


def _title_highlight_phrases(branding: Optional[Dict]) -> List[str]:
    """Phrases that stay yellow. The rest of the title stays white."""
    if not branding or "title_highlight" not in branding:
        raw = "GTA 6"
    else:
        raw = str(branding.get("title_highlight") or "")
    phrases = []
    for part in raw.split(","):
        phrase = " ".join(part.upper().split())
        if phrase and phrase not in phrases:
            phrases.append(phrase)
    phrases.sort(key=len, reverse=True)
    return phrases


def _paint_hook_line(line: str, phrases: List[str]) -> str:
    """White line with the highlight phrases colored yellow."""
    if not line:
        return ""
    spans = []
    occupied = [False] * len(line)
    for phrase in phrases:
        start = 0
        while True:
            index = line.find(phrase, start)
            if index < 0:
                break
            end = index + len(phrase)
            before = index == 0 or not line[index - 1].isalnum()
            after = end == len(line) or not line[end].isalnum()
            if before and after and not any(occupied[index:end]):
                spans.append((index, end))
                for pos in range(index, end):
                    occupied[pos] = True
            start = index + max(1, len(phrase))
    if not spans:
        return _ass_escape(line)
    pieces = []
    cursor = 0
    for start, end in sorted(spans):
        if start > cursor:
            pieces.append(_ass_escape(line[cursor:start]))
        pieces.append("{\\c&H004AE1FF&}" + _ass_escape(line[start:end]) + "{\\c&H00FFFFFF&}")
        cursor = end
    if cursor < len(line):
        pieces.append(_ass_escape(line[cursor:]))
    return "".join(pieces)


def _png_pixel_size(path: Path) -> Optional[tuple]:
    try:
        header = path.read_bytes()[:24]
    except OSError:
        return None
    if len(header) < 24 or not header.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    width, height = struct.unpack(">II", header[16:24])
    if width and height:
        return int(width), int(height)
    return None


def _image_pixel_size(path: Path) -> Optional[tuple]:
    size = _png_pixel_size(path)
    if size:
        return size
    probed = probe_video(str(path))
    width, height = int(probed.get("width") or 0), int(probed.get("height") or 0)
    if width and height:
        return width, height
    return None


def _hook_title_top(crop_w: int, crop_h: int, branding: Optional[Dict]) -> int:
    """Place the title from its own top margin. Logo size does not move it."""
    branding = branding or {}
    try:
        margin_percent = int(branding.get("title_margin", 18) or 18)
    except (TypeError, ValueError):
        margin_percent = 18
    margin_percent = max(8, min(42, margin_percent))
    return max(4, int(round(crop_h * margin_percent / 100)))


def _title_horizontal_scale(lines: List[str], base_size: int, available_width: int) -> int:
    """Keep the chosen title height. Squeeze only the width when a line would leave the frame."""
    scales = []
    for line in lines:
        estimated = len(line) * base_size * 0.48
        if not line or estimated <= available_width:
            scales.append(100)
        else:
            scales.append(max(55, int(available_width / estimated * 100)))
    return min(scales) if scales else 100


def _title_type(branding: Optional[Dict], height: int) -> tuple:
    """Read the title's own font. Caption settings do not change it."""
    branding = branding or {}
    try:
        requested = int(branding.get("title_font_size", 40) or 40)
    except (TypeError, ValueError):
        requested = 40
    requested = max(28, min(84, requested))
    size = max(18, round(height / 1080 * requested))
    family = " ".join(str(branding.get("title_font_family") or "Pricedown").replace(",", " ").split()) or "Pricedown"
    wanted = family.casefold()
    for item in branding_title_fonts():
        if item["family"].casefold() == wanted:
            family = item.get("ass_family") or family
            break
    style = str(branding.get("title_font_style") or "bold_italic")
    if style not in CAPTION_FONT_STYLES:
        style = "bold_italic"
    bold, italic = CAPTION_FONT_STYLES[style]
    return size, family, bold, italic


def _hook_title_ass_document(
    lines: List[str], width: int, height: int, duration: float, top: int, branding: Optional[Dict] = None,
) -> str:
    """Build the centered on-video title. Words are white, and the highlight phrase is yellow."""
    base_size, family, bold, italic = _title_type(branding, height)
    side_margin = max(12, round(width * 0.06))
    available = max(40, width - 2 * side_margin)
    shown = lines[:2]
    size = base_size
    scale_x = _title_horizontal_scale(shown, base_size, available)
    outline = max(2, round(height * 0.0035))
    shadow = max(1, round(height * 0.002))
    phrases = _title_highlight_phrases(branding)
    styles = []
    events = []
    cursor = max(1, int(top))
    end = _ass_timestamp(max(0.1, duration))
    for index, line in enumerate(shown):
        style = "HookLine1" if index == 0 else "HookLine2"
        styles.append(
            f"Style: {style},{family},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,"
            f"{bold},{italic},0,0,{scale_x},100,0,0,1,{outline},{shadow},8,{side_margin},{side_margin},{cursor},1"
        )
        events.append(
            f"Dialogue: 0,0:00:00.00,{end},{style},,{side_margin},{side_margin},{cursor},,{{\\an8}}{_paint_hook_line(line, phrases)}"
        )
        cursor += max(1, round(size * 0.92))
    header = [
        "[Script Info]", "ScriptType: v4.00+", "WrapStyle: 2",
        f"PlayResX: {width}", f"PlayResY: {height}", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding",
        *styles, "", "[Events]",
        "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
        *events,
    ]
    return "\n".join(header) + "\n"


def _write_hook_title_ass(
    title: str, out_path: str, width: int, height: int, duration: float,
    branding: Optional[Dict] = None, font_family: str = "DejaVu Sans",
) -> Optional[str]:
    lines = _hook_title_lines(title, ", ".join(_title_highlight_phrases(branding)))
    if not lines:
        return None
    _, ass_family, _, _ = _title_type(branding, height)
    display = " ".join(str((branding or {}).get("title_font_family") or "").replace(",", " ").split())
    if find_caption_font_file(display) or find_caption_font_file(ass_family):
        resolved = display or ass_family
    elif find_caption_font_file("DejaVu Sans"):
        resolved = "DejaVu Sans"
    elif find_caption_font_file(font_family):
        resolved = font_family
    else:
        raise ValueError(f"The title font '{display or ass_family}' is not installed, so the hook title cannot be drawn on the clip.")
    drawn = dict(branding or {})
    drawn["title_font_family"] = resolved
    document = _hook_title_ass_document(lines, width, height, duration, _hook_title_top(width, height, branding), drawn)
    ass_path = _safe_subtitle_path(out_path, ".hook.ass")
    with open(ass_path, "w", encoding="utf-8-sig", newline="\n") as handle:
        handle.write(document)
    return ass_path


def _ass_phrase(group: Dict, active_word: Optional[int], highlight: str) -> str:
    lines = []
    for line in group.get("token_lines") or []:
        tokens = []
        for word in line:
            token = str(word["text"]).strip()
            text = _ass_escape(word["separator"] + token)
            if word["index"] == active_word:
                text = f"{{\\c{highlight}&\\b1}}{_ass_escape(token)}{{\\rDefault}}"
                if word["separator"]:
                    text = _ass_escape(word["separator"]) + text
            tokens.append(text)
        lines.append("".join(tokens))
    return r"\N".join(lines)


def _write_clip_ass_captions(
    transcript_segments: List[Dict], start_time: float, end_time: float, out_path: str,
    width: int, height: int, caption_position: str = "bottom", highlight_color: str = "yellow",
    font_size: int = 44, font_family: str = "DejaVu Sans", font_style: str = "bold",
    outline: int = 2, shadow: int = 2, caption_margin: int = 34,
) -> str:
    if not find_caption_font_file(font_family):
        raise ValueError(f"The selected caption font '{font_family}' is not installed on the rendering server. Choose an available font in Settings.")
    if font_style not in CAPTION_FONT_STYLES:
        raise ValueError("Choose a supported caption font style.")
    colors = {"yellow": "&H0000FFFF", "red": "&H000000FF"}
    highlight = colors.get(highlight_color, colors["yellow"])
    caption_position = caption_position if caption_position in {"bottom", "center"} else "bottom"
    alignment = 5 if caption_position == "center" else 2
    margin_percent = max(8, min(48, int(caption_margin)))
    margin_v = 0 if caption_position == "center" else max(48, round(height * margin_percent / 100))
    side_margin = max(12, round(width * 0.055))
    font_size = max(12, round(height / 1080 * max(28, min(84, int(font_size)))))
    wrap_width = max(12, min(34, int((width - 2 * side_margin) / max(1, font_size * 0.55))))
    bold, italic = CAPTION_FONT_STYLES[font_style]
    outline = max(1, min(8, int(outline)))
    shadow = max(0, min(6, int(shadow)))
    font_family = font_family.replace(",", "")
    header = [
        "[Script Info]", "ScriptType: v4.00+", "WrapStyle: 2",
        f"PlayResX: {width}", f"PlayResY: {height}", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding",
        f"Style: Default,{font_family},{font_size},&H00FFFFFF,&H00000000,&HCC000000,&H64000000,{bold},{italic},0,0,100,100,0,0,1,{outline},{shadow},{alignment},{side_margin},{side_margin},{margin_v},1",
        "", "[Events]",
        "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
    ]
    events = []
    for group in _caption_groups(transcript_segments, start_time, end_time, wrap_width=wrap_width):
        words = group["words"]
        if not words:
            plain_text = r"\N".join(_ass_escape(line) for line in group["lines"])
            events.append(
                f"Dialogue: 0,{_ass_timestamp(group['start'])},{_ass_timestamp(group['display_end'])},"
                f"Default,,0,0,0,,{plain_text}"
            )
            continue
        for word_index, word in enumerate(words):
            event_start = word["start"]
            event_end = words[word_index + 1]["start"] if word_index + 1 < len(words) else group["display_end"]
            event_end = min(group["display_end"], max(event_start + 0.04, event_end))
            if event_end <= event_start:
                continue
            phrase = _ass_phrase(group, word_index, highlight)
            events.append(
                f"Dialogue: 0,{_ass_timestamp(event_start)},{_ass_timestamp(event_end)},"
                f"Default,,0,0,0,,{phrase}"
            )
    ass_path = _safe_subtitle_path(out_path, ".ass")
    with open(ass_path, "w", encoding="utf-8-sig", newline="\n") as f:
        f.write("\n".join(header + events) + "\n")
    return ass_path


def probe_video(path: str) -> Dict:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return {}
    result = subprocess.run(
        [ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
        capture_output=True, text=True, check=True, timeout=30,
    )
    data = json.loads(result.stdout)
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), {})
    fmt = data.get("format", {})
    rate = video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1"
    try:
        n, d = rate.split("/")
        fps = float(n) / float(d)
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    return {
        "width": int(video.get("width") or 0), "height": int(video.get("height") or 0),
        "video_codec": video.get("codec_name", "unknown"), "audio_codec": audio.get("codec_name"),
        "fps": round(fps, 3), "video_bitrate": int(video.get("bit_rate") or 0),
        "duration": float(fmt.get("duration") or video.get("duration") or 0),
        "size": int(fmt.get("size") or os.path.getsize(path)),
        "bitrate": int(fmt.get("bit_rate") or 0),
    }


def _crop_dimensions(width: int, height: int, aspect_ratio: str) -> tuple[int, int]:
    ratio = _ratio(aspect_ratio)
    if ratio <= 0 or width <= 0 or height <= 0:
        raise RuntimeError("Cannot frame this video: source dimensions are unavailable.")
    if ratio < width / height:
        crop_h = height - (height % 2)
        crop_w = int(round(crop_h * ratio / 2) * 2)
    else:
        crop_w = width - (width % 2)
        crop_h = int(round(crop_w / ratio / 2) * 2)
    return max(2, crop_w - crop_w % 2), max(2, crop_h - crop_h % 2)


def measure_loudness(path: str) -> Optional[float]:
    """Read the integrated loudness of a rendered clip, in LUFS."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not os.path.isfile(path):
        return None
    try:
        completed = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", path, "-af", "loudnorm=print_format=json", "-f", "null", "-"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = f"{completed.stderr or ''}\n{completed.stdout or ''}"
    start, end = text.rfind("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        measured = float(json.loads(text[start:end + 1]).get("input_i"))
    except (ValueError, TypeError):
        return None
    if measured != measured or abs(measured) > 70:
        return None
    return round(measured, 1)


def _run_ffmpeg(
    cmd: List[str], duration: float, *, cancel_event=None,
    progress_callback: Optional[Callable[[Optional[float], str], None]] = None,
) -> None:
    # -nostdin is still present as defense in depth; stdout carries only FFmpeg's
    # machine-readable progress records so a long render can also be cancelled.
    process = subprocess.Popen(
        cmd + ["-progress", "pipe:1", "-nostats"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    last_error: List[str] = []
    try:
        assert process.stdout is not None
        for line in process.stdout:
            if cancel_event is not None and cancel_event.is_set():
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                raise CancelledError("Job cancelled during video rendering.")
            line = line.strip()
            if line.startswith("out_time_ms=") and duration > 0 and progress_callback:
                try:
                    elapsed = int(line.split("=", 1)[1]) / 1_000_000
                    progress_callback(min(99.0, elapsed / duration * 100), "Rendering video")
                except ValueError:
                    pass
            elif line and not line.startswith(("frame=", "fps=", "bitrate=", "speed=", "progress=")):
                last_error.append(line)
                del last_error[:-8]
        return_code = process.wait()
        if return_code:
            raise RuntimeError("FFmpeg could not render this clip. " + " ".join(last_error[-4:]))
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        if process.stdout:
            process.stdout.close()


def _safe_subtitle_path(out_path: str, suffix: str) -> str:
    """Caption files FFmpeg opens must not inherit apostrophes from the clip title.

    The subtitles filter treats quotes and the Windows drive colon as syntax.
    A title such as It's A… makes the real output path impossible to open.
    """
    directory = Path(tempfile.gettempdir()) / "risoca-captions"
    directory.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(out_path).stem).strip("-")[:40] or "clip"
    return str(directory / f"{stem}-{uuid.uuid4().hex[:8]}{suffix}")


def _ffmpeg_escape_path(path: str) -> str:
    return os.path.abspath(path).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


FOLLOW_CENTER_START_SECONDS = 5.0
FOLLOW_CENTER_SHOW_SECONDS = 2.0


def _follow_center_enable() -> str:
    """Show the Follow logo from 5s through 7s. Commas are escaped for the filter graph."""
    start = FOLLOW_CENTER_START_SECONDS
    end = start + FOLLOW_CENTER_SHOW_SECONDS
    return f"between(t\\,{start:g}\\,{end:g})"


def _logo_slots(crop_w: int, crop_h: int, logos: List[Dict]) -> List[Dict]:
    """Place one logo in the center, or two logos side by side."""
    gap = max(8, int(round(crop_w * 0.025)))
    boxes = []
    for logo in logos:
        width = max(32, int(round(crop_w * int(logo["width"]) / 100)))
        top = max(4, int(round(crop_h * int(logo["margin"]) / 100)))
        boxes.append({**logo, "pixel_width": width, "pixel_top": top})
    if len(boxes) == 1:
        boxes[0]["x"] = "(W-w)/2"
        return boxes
    total = sum(box["pixel_width"] for box in boxes) + gap * (len(boxes) - 1)
    cursor = max(0, (crop_w - total) // 2)
    for box in boxes:
        box["x"] = str(cursor)
        cursor += box["pixel_width"] + gap
    return boxes


def _append_branding_overlays(
    graph: List[str],
    current_label: str,
    *,
    crop_w: int,
    crop_h: int,
    duration: float,
    branding: Dict,
    next_input_index: int,
) -> tuple[str, List[str], int]:
    """Append top-logo / bottom-follow overlays after framing and captions."""
    extra_inputs: List[str] = []
    label = current_label
    input_index = next_input_index
    logos = []
    if branding.get("top_logo_enabled") and branding.get("top_logo_path"):
        logos.append({
            "path": branding["top_logo_path"],
            "width": int(branding.get("top_logo_width", 42) or 42),
            "opacity": int(branding.get("top_logo_opacity", 92) or 92),
            "margin": int(branding.get("top_logo_margin", 3) or 3),
            "name": "brand_logo",
        })
    if branding.get("second_logo_enabled") and branding.get("second_logo_path"):
        logos.append({
            "path": branding["second_logo_path"],
            "width": int(branding.get("second_logo_width", 28) or 28),
            "opacity": int(branding.get("second_logo_opacity", 100) or 100),
            "margin": int(branding.get("second_logo_margin", 4) or 4),
            "name": "brand_second",
        })
    placed = _logo_slots(crop_w, crop_h, [logo for logo in logos if Path(str(logo["path"])).is_file()])
    for logo in placed:
        logo_path = Path(str(logo["path"]))
        extra_inputs.extend(["-loop", "1", "-t", f"{duration:.3f}", "-i", str(logo_path.resolve())])
        opacity = max(0.05, min(1.0, int(logo["opacity"]) / 100))
        logo_label = logo["name"]
        graph.append(
            f"[{input_index}:v]scale={logo['pixel_width']}:-1:flags=lanczos,format=rgba,"
            f"colorchannelmixer=aa={opacity:.3f}[{logo_label}]"
        )
        next_label = f"with_{logo_label}"
        graph.append(
            f"[{label}][{logo_label}]overlay={logo['x']}:{logo['pixel_top']}:format=auto[{next_label}]"
        )
        label = next_label
        input_index += 1

    if (
        branding.get("bottom_follow_enabled")
        and branding.get("bottom_follow_path")
        and duration > FOLLOW_CENTER_START_SECONDS
    ):
        follow_path = Path(branding["bottom_follow_path"])
        if follow_path.is_file():
            extra_inputs.extend(["-loop", "1", "-t", f"{duration:.3f}", "-i", str(follow_path.resolve())])
            follow_w = max(48, int(round(crop_w * int(branding.get("bottom_follow_width", 67)) / 100)))
            graph.append(
                f"[{input_index}:v]scale={follow_w}:-1:flags=lanczos,format=rgba[brand_follow]"
            )
            next_label = "with_follow"
            graph.append(
                f"[{label}][brand_follow]overlay=(W-w)/2:(H-h)/2:enable='{_follow_center_enable()}':format=auto[{next_label}]"
            )
            label = next_label
            input_index += 1

    return label, extra_inputs, input_index


def crop_clip_local(
    source_path: str, start_time: float, end_time: float, aspect_ratio: str,
    out_path: str, transcript_segments: Optional[List[Dict]] = None,
    captions: bool = False, framing: str = "full_blur", cancel_event=None,
    caption_position: str = "bottom",
    caption_highlight_color: str = "yellow",
    caption_font_size: int = 44,
    caption_font_family: str = "DejaVu Sans",
    caption_font_style: str = "bold",
    caption_outline: int = 2,
    caption_shadow: int = 2,
    caption_margin: int = 34,
    vision_fn=None,
    framing_callback: Optional[Callable[[Dict], None]] = None,
    progress_callback: Optional[Callable[[Optional[float], str], None]] = None,
    branding_settings: Optional[Dict] = None,
    branding_selection: Optional[Dict] = None,
    branding_mode: str = "new",
    hook_title: str = "",
) -> str:
    source_path = os.path.abspath(os.path.expanduser(source_path))
    out_path = os.path.abspath(os.path.expanduser(out_path))
    source = probe_video(source_path)
    crop_w, crop_h = _crop_dimensions(source["width"], source["height"], aspect_ratio)
    framing = framing if framing in {"auto", "left", "center", "right", "full_blur"} else "full_blur"
    if framing == "full_blur":
        reframe = {"method": "full landscape with blurred shadow background", "warning": "", "tracked_subjects": 0}
        crop_x = None
    elif framing == "auto":
        reframe = estimate_subject_crop(source_path, start_time, end_time, source["width"], crop_w, vision_fn)
        crop_x = reframe["x_expression"]
    else:
        reframe = {"method": f"manual {framing}", "warning": "", "tracked_subjects": 0}
        crop_x = {"left": "0", "center": "(iw-ow)/2", "right": "iw-ow"}[framing]
    if framing_callback:
        framing_callback(reframe)

    branding = branding_selection or select_clip_branding(
        branding_settings, previous=None, mode=branding_mode or "new",
    )
    # Resolved selection is attached for callers that inspect framing_callback-like side channels.
    reframe["branding"] = public_branding_meta(branding)

    subtitle_paths = []
    subtitle_filter = None
    if captions and transcript_segments is not None:
        subtitle_paths.append(
            _write_clip_captions(transcript_segments, start_time, end_time, out_path)
        )
        styled_subtitles = _write_clip_ass_captions(
            transcript_segments, start_time, end_time, out_path, crop_w, crop_h,
            caption_position=caption_position, highlight_color=caption_highlight_color,
            font_size=caption_font_size, font_family=caption_font_family, font_style=caption_font_style,
            outline=caption_outline, shadow=caption_shadow, caption_margin=caption_margin,
        )
        subtitle_paths.append(styled_subtitles)
        escaped = _ffmpeg_escape_path(styled_subtitles)
        font_file = find_caption_font_file(caption_font_family)
        if font_file is None:
            raise ValueError(f"The selected caption font '{caption_font_family}' is not installed.")
        font_dir = _ffmpeg_escape_path(str(font_file.parent))
        subtitle_filter = f"subtitles='{escaped}':fontsdir='{font_dir}'"

    title_path = _write_hook_title_ass(
        hook_title or "", out_path, crop_w, crop_h, end_time - start_time,
        branding=branding, font_family=caption_font_family,
    )
    title_filter = None
    if title_path:
        subtitle_paths.append(title_path)
        title_family = str((branding or {}).get("title_font_family") or "DejaVu Sans")
        title_font = find_caption_font_file(title_family) or find_caption_font_file("DejaVu Sans") or find_caption_font_file(caption_font_family)
        if title_font is None:
            raise ValueError(f"The title font '{title_family}' is not installed.")
        title_filter = (
            f"subtitles='{_ffmpeg_escape_path(title_path)}':"
            f"fontsdir='{_ffmpeg_escape_path(str(title_font.parent))}'"
        )

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg was not found. Install it and reopen the app.")
    duration = end_time - start_time
    needs_branding = bool(
        (branding.get("top_logo_enabled") and branding.get("top_logo_path"))
        or (branding.get("second_logo_enabled") and branding.get("second_logo_path"))
        or (branding.get("bottom_follow_enabled") and branding.get("bottom_follow_path"))
    )

    # Keep -ss/-t as input options on the source so later branding -i args do not steal them.
    cmd = [
        ffmpeg, "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{start_time:.3f}", "-t", f"{duration:.3f}", "-i", source_path,
    ]

    if framing == "full_blur" or needs_branding or subtitle_filter or title_filter:
        graph: List[str] = []
        if framing == "full_blur":
            blur = max(8, min(28, round(crop_h * 0.018)))
            graph.extend([
                "[0:v]split=2[background_source][foreground_source]",
                f"[background_source]scale={crop_w}:{crop_h}:force_original_aspect_ratio=increase,crop={crop_w}:{crop_h},boxblur={blur}:2,eq=brightness=-0.20:saturation=0.70[background]",
                f"[foreground_source]scale={crop_w}:{crop_h}:force_original_aspect_ratio=decrease:flags=lanczos[foreground]",
                "[background][foreground]overlay=(W-w)/2:(H-h)/2:shortest=1[framed]",
            ])
            current = "framed"
        else:
            graph.append(f"[0:v]crop={crop_w}:{crop_h}:{crop_x}:0[framed]")
            current = "framed"

        if subtitle_filter:
            graph.append(f"[{current}]{subtitle_filter}[captioned]")
            current = "captioned"

        branding_inputs: List[str] = []
        if needs_branding:
            current, branding_inputs, _ = _append_branding_overlays(
                graph, current, crop_w=crop_w, crop_h=crop_h, duration=duration,
                branding=branding, next_input_index=1,
            )
        if title_filter:
            graph.append(f"[{current}]{title_filter}[titled]")
            current = "titled"
        cmd.extend(branding_inputs)
        cmd.extend(["-filter_complex", ";".join(graph), "-map", f"[{current}]"])
    else:
        cmd.extend(["-vf", f"crop={crop_w}:{crop_h}:{crop_x}:0", "-map", "0:v:0"])

    cmd.extend([
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
    ])
    if source.get("audio_codec"):
        cmd.extend(["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"])
    cmd.extend(["-map", "0:a:0?", "-t", f"{duration:.3f}", "-movflags", "+faststart", out_path])
    try:
        _run_ffmpeg(cmd, duration, cancel_event=cancel_event, progress_callback=progress_callback)
        for subtitle_path in subtitle_paths:
            if "risoca-captions" in subtitle_path.replace("\\", "/"):
                try:
                    os.remove(subtitle_path)
                except OSError:
                    pass
    except Exception:
        if os.path.exists(out_path):
            os.remove(out_path)
        for subtitle_path in subtitle_paths:
            if os.path.exists(subtitle_path):
                os.remove(subtitle_path)
        raise
    if not os.path.exists(out_path) or os.path.getsize(out_path) < 1024:
        raise RuntimeError("FFmpeg did not produce a usable video file.")
    produced = probe_video(out_path)
    if source.get("audio_codec") and not produced.get("audio_codec"):
        raise RuntimeError("The rendered clip is missing its audio track.")
    produced_duration = float(produced.get("duration") or 0)
    if produced_duration and abs(produced_duration - duration) > max(1.5, duration * 0.08):
        raise RuntimeError("The rendered clip duration does not match the selected moment.")
    return out_path


def crop_highlights_local(
    source_path: str, highlights: List[Dict], aspect_ratio: str = "9:16",
    out_dir: Optional[str] = None, transcript_segments: Optional[List[Dict]] = None,
    captions: bool = False, framing: str = "full_blur", cancel_event=None,
    caption_position: str = "bottom",
    caption_highlight_color: str = "yellow",
    caption_font_size: int = 44,
    caption_font_family: str = "DejaVu Sans",
    caption_font_style: str = "bold",
    caption_outline: int = 2,
    caption_shadow: int = 2,
    caption_margin: int = 34,
    vision_fn=None,
    progress_callback: Optional[Callable[[Optional[float], str], None]] = None,
    branding_settings: Optional[Dict] = None,
) -> List[Dict]:
    out_dir = os.path.abspath(os.path.expanduser(out_dir or LOCAL_OUTPUT_DIR))
    os.makedirs(out_dir, exist_ok=True)
    run_name = "clips_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = os.path.join(out_dir, run_name)
    suffix = 1
    while os.path.exists(run_dir):
        run_dir = os.path.join(out_dir, f"{run_name}_{suffix}")
        suffix += 1
    os.makedirs(run_dir)
    from ..highlights import join_title_highlights
    results: List[Dict] = []
    count = len(highlights)
    for index, highlight in enumerate(highlights, 1):
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Job cancelled before the next clip.")
        out_path = os.path.join(run_dir, f"short_{index:02d}.mp4")
        title = str(highlight.get("title", "Untitled"))
        print(f"[clip/local] {index}/{count}: {title}", flush=True)
        def clip_progress(percent, message, _index=index):
            total_percent = ((_index - 1) + (percent or 0) / 100) / max(1, count) * 100
            if progress_callback:
                progress_callback(total_percent, _index, count, message)
        try:
            render_info = {}
            branding = select_clip_branding(branding_settings, mode="new")
            branding = dict(branding)
            branding["title_highlight"] = join_title_highlights(
                highlight.get("title_highlight"), branding.get("title_highlight"),
            )
            crop_clip_local(
                source_path, float(highlight["start_time"]), float(highlight["end_time"]),
                aspect_ratio, out_path, transcript_segments=transcript_segments,
                captions=captions, framing=framing, cancel_event=cancel_event,
                hook_title=str(highlight.get("hook_title") or highlight.get("title") or ""),
                caption_position=caption_position,
                caption_highlight_color=caption_highlight_color,
                caption_font_size=caption_font_size,
                caption_font_family=caption_font_family,
                caption_font_style=caption_font_style,
                caption_outline=caption_outline,
                caption_shadow=caption_shadow,
                caption_margin=caption_margin,
                vision_fn=vision_fn,
                framing_callback=lambda info: render_info.update(info),
                progress_callback=clip_progress,
                branding_settings=branding_settings,
                branding_selection=branding,
                branding_mode="new",
            )
            result = {
                **highlight,
                "clip_url": out_path,
                "video_info": probe_video(out_path),
                "loudness_lufs": measure_loudness(out_path),
                "framing_info": {key: value for key, value in render_info.items() if key != "branding"},
                "branding": public_branding_meta(branding),
            }
            caption_path = os.path.splitext(out_path)[0] + ".srt"
            if captions and os.path.exists(caption_path):
                result["captions_path"] = caption_path
            styled_captions_path = os.path.splitext(out_path)[0] + ".ass"
            if captions and os.path.exists(styled_captions_path):
                result["styled_captions_path"] = styled_captions_path
            results.append(result)
        except CancelledError:
            raise
        except Exception as exc:
            print(f"[clip/local] {index} failed: {exc}", flush=True)
            results.append({**highlight, "clip_url": None, "framing_info": render_info, "error": str(exc)})
    return results
