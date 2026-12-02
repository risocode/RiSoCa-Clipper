"""Local YouTube download via yt-dlp.

Returns a local mp4 path so the rest of the local pipeline can read it
directly off disk.
"""
import os
import re
import json
import shutil
import subprocess
import threading
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from typing import Callable, Optional

from ..config import LOCAL_OUTPUT_DIR
from ..url_validation import validate_youtube_url


def _import_ytdlp():
    try:
        import yt_dlp  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "yt-dlp is required for --mode local. Install it with:\n"
            "    pip install -r requirements-local.txt"
        ) from e
    return yt_dlp


def _format_for(fmt: str) -> str:
    """Choose the best source up to the selected height, including 4K formats."""
    try:
        height = int(fmt)
    except (TypeError, ValueError):
        height = 1080
    if height not in {360, 480, 720, 1080, 1440, 2160}:
        height = 1080
    return (
        f"bestvideo[height<={height}]+bestaudio[ext=m4a]/"
        f"bestvideo[height<={height}]+bestaudio/best[height<={height}]"
    )


def _extract_youtube_video_id(source: str) -> Optional[str]:
    """Best-effort extraction of a YouTube video id from a URL."""
    parsed = urlparse(source)
    host = (parsed.hostname or "").lower()

    if host == "youtu.be":
        video_id = parsed.path.lstrip("/").split("/", 1)[0]
        return video_id or None

    if host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"):
        if parsed.path.startswith("/watch"):
            qs = parse_qs(parsed.query)
            video_id = qs.get("v", [""])[0]
            return video_id or None
        match = re.search(r"/(?:shorts|embed|live)/([^/?#&]+)", parsed.path)
        if match:
            return match.group(1)

    return None


def _resolve_local_path(source: str) -> Optional[str]:
    """Return a local filesystem path if the input already points at one."""
    parsed = urlparse(source)
    if parsed.scheme == "file":
        raw_path = unquote(parsed.path)
        if parsed.netloc and parsed.netloc not in ("", "localhost"):
            raw_path = f"//{parsed.netloc}{raw_path}"
        candidate = Path(raw_path).expanduser()
        if candidate.exists() and candidate.is_file():
            return str(candidate.resolve())
        raise RuntimeError(f"Local file URL does not exist: {source}")

    if parsed.scheme in ("http", "https"):
        return None

    candidate = Path(source).expanduser()
    if candidate.exists() and candidate.is_file():
        return str(candidate.resolve())

    if any(sep in source for sep in (os.sep, "/")) or source.startswith("~") or source.startswith("."):
        raise RuntimeError(f"Local file path does not exist: {source}")

    return None


def _video_height(path: str) -> int:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 0
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=height", "-of", "json", path],
            capture_output=True, text=True, check=True, timeout=15,
        )
        streams = json.loads(result.stdout).get("streams", [])
        return int(streams[0].get("height", 0)) if streams else 0
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return 0


def _existing_download(out_dir: str, video_id: str, requested_height: int) -> Optional[str]:
    """Reuse only a cached source that meets the requested height."""
    candidates = list(Path(out_dir).glob(f"source_{video_id}_*p.*"))
    candidates.extend(Path(out_dir).glob(f"source_{video_id}.*"))  # legacy cache name
    valid = []
    for path in candidates:
        if not path.is_file() or path.suffix.casefold() not in {".mp4", ".mkv", ".webm", ".mov"}:
            continue
        height = _video_height(str(path))
        if not height or height > requested_height:
            continue
        manifest = path.with_suffix(".request.json")
        try:
            requested_before = int(json.loads(manifest.read_text(encoding="utf-8")).get("requested_max_height", 0))
        except (OSError, ValueError, TypeError, AttributeError):
            requested_before = 0
        # Old cache files are reused only for the same height. A later 4K request
        # must re-check YouTube instead of silently accepting an old 1080p file.
        if requested_before >= requested_height or (requested_before == 0 and height == requested_height):
            valid.append((path, height))
    if not valid:
        return None
    valid.sort(key=lambda item: item[1], reverse=True)
    return str(valid[0][0])


def download_youtube_local(
    video_url: str, fmt: str = "1080", out_dir: Optional[str] = None,
    progress_callback: Optional[Callable[[Optional[float], str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> str:
    """Download a remote URL or return a local file path unchanged."""
    local_path = _resolve_local_path(video_url)
    if local_path:
        print(f"[download/local] using local file: {local_path}", flush=True)
        return local_path

    video_url = validate_youtube_url(video_url)

    yt_dlp = _import_ytdlp()
    out_dir = os.path.abspath(os.path.expanduser(out_dir or LOCAL_OUTPUT_DIR))
    os.makedirs(out_dir, exist_ok=True)

    video_id = _extract_youtube_video_id(video_url)
    try:
        requested_height = int(fmt)
    except (TypeError, ValueError):
        requested_height = 1080
    if requested_height not in {360, 480, 720, 1080, 1440, 2160}:
        requested_height = 1080
    if video_id:
        cached = _existing_download(out_dir, video_id, requested_height)
        if cached:
            if progress_callback:
                progress_callback(100.0, "Reused cached source video")
            print(f"[download/local] reusing cached download: {cached}", flush=True)
            return cached

    print(f"[download/local] downloading source video at up to {requested_height}p", flush=True)
    latest_download_percent = [0.0]
    def download_hook(data):
        if cancel_event is not None and cancel_event.is_set():
            raise yt_dlp.utils.DownloadError("Download cancelled by user.")
        if not progress_callback:
            return
        status = data.get("status")
        if status == "downloading":
            downloaded = int(data.get("downloaded_bytes") or 0)
            total = int(data.get("total_bytes") or data.get("total_bytes_estimate") or 0)
            measured = min(99.0, downloaded / total * 100) if total else None
            if measured is not None:
                latest_download_percent[0] = max(latest_download_percent[0], measured)
            percent = latest_download_percent[0] if measured is not None else None
            mb = downloaded / (1024 * 1024)
            message = f"Downloaded {mb:.0f} MB" + (f" of about {total / 1048576:.0f} MB" if total else "")
            progress_callback(percent, message)
        elif status == "finished":
            progress_callback(99.0, "Download finished; merging video and audio")

    ydl_opts = {
        "format": _format_for(fmt),
        "outtmpl": os.path.join(out_dir, "source_%(id)s_%(height)sp.%(ext)s"),
        "merge_output_format": "mp4",
        "js_runtimes": {"node": {}},
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "progress_hooks": [download_hook],
        "continuedl": True,
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Download cancelled by user.")
        info = ydl.extract_info(video_url, download=True)
        if video_id:
            try:
                from ..youtube_chapters import chapters_from_info, marker_path, save_markers
                save_markers(marker_path(out_dir, video_id), chapters_from_info(info or {}), None, (info or {}).get("title") or "")
            except (OSError, ValueError, TypeError) as exc:
                print(f"[download/local] could not save YouTube chapters: {exc}", flush=True)
        path = ydl.prepare_filename(info)
        # merge_output_format may rename the extension after merge
        if not os.path.exists(path):
            stem, _ = os.path.splitext(path)
            for ext in (".mp4", ".mkv", ".webm"):
                if os.path.exists(stem + ext):
                    path = stem + ext
                    break

    source_height = _video_height(path)
    try:
        Path(path).with_suffix(".request.json").write_text(
            json.dumps({"requested_max_height": requested_height, "source_height": source_height}, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        print(f"[download/local] could not write cache resolution note: {exc}", flush=True)
    print(f"[download/local] ready: {path}", flush=True)
    if progress_callback:
        progress_callback(100.0, f"Source ready at {_video_height(path)}p")
    return path
