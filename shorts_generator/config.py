import os
import re
import ipaddress
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

load_dotenv()

from .machine_setup import default_clip_dir

from .ai_resources import (
    AI_ROOT, AI_TEMP_DIR, CACHE_PROCESSING, CACHE_WHISPER, CACHE_VISION,
    OLLAMA_EXECUTABLE, OLLAMA_MODELS_DIR, ensure_ai_layout,
    selected_text_model, selected_vision_model,
)

MUAPI_API_KEY = os.getenv("MUAPI_API_KEY", "").strip()


def _muapi_base_url() -> str:
    value = os.getenv("MUAPI_BASE_URL", "https://api.muapi.ai/api/v1").strip().rstrip("/")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        # Accessing .port also validates malformed port numbers.
        port = parsed.port
    except ValueError as exc:
        raise RuntimeError("MUAPI_BASE_URL must be a valid HTTPS URL.") from exc

    if (
        parsed.scheme.lower() != "https"
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or port not in (None, 443)
    ):
        raise RuntimeError(
            "MUAPI_BASE_URL must be an HTTPS URL without credentials, query, fragment, "
            "or a non-standard port."
        )

    if host.lower() != "api.muapi.ai":
        raise RuntimeError(
            f"MUAPI_BASE_URL host {host!r} is not allowed. Requests include MUAPI_API_KEY; "
            "the host must be api.muapi.ai."
        )
    return value


MUAPI_BASE_URL = _muapi_base_url()

POLL_INTERVAL_SECONDS = float(os.getenv("MUAPI_POLL_INTERVAL", "5"))
POLL_TIMEOUT_SECONDS = float(os.getenv("MUAPI_POLL_TIMEOUT", "600"))

# Local-mode (--mode local) settings — only consulted when running offline.
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
XAI_API_KEY = os.getenv("XAI_API_KEY", "").strip()
XAI_MODEL = os.getenv("XAI_MODEL", "grok-4.7").strip() or "grok-4.7"
XAI_BASE_URL = os.getenv("XAI_BASE_URL", "https://api.x.ai/v1").strip().rstrip("/") or "https://api.x.ai/v1"
try:
    GEMINI_TIMEOUT_SECONDS = float(os.getenv("GEMINI_TIMEOUT_SECONDS", "300"))
except ValueError as exc:
    raise RuntimeError("GEMINI_TIMEOUT_SECONDS must be numeric.") from exc
if GEMINI_TIMEOUT_SECONDS <= 0:
    raise RuntimeError("GEMINI_TIMEOUT_SECONDS must be positive.")
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "ollama").strip().lower()


def _ollama_base_url() -> str:
    value = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11435").strip().rstrip("/")
    access_client_id = os.getenv("CF_ACCESS_CLIENT_ID", "").strip()
    access_client_secret = os.getenv("CF_ACCESS_CLIENT_SECRET", "").strip()
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
        try:
            is_loopback = bool(host) and (
                host.lower() == "localhost" or ipaddress.ip_address(host).is_loopback
            )
        except ValueError:
            is_loopback = False
    except ValueError as exc:
        raise RuntimeError("OLLAMA_BASE_URL must be a valid Ollama URL.") from exc

    common_invalid = (
        not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    )
    local_url = parsed.scheme.lower() == "http" and is_loopback and port is not None
    cloudflare_url = (
        parsed.scheme.lower() == "https"
        and host.lower() == "ollama.risoca.xyz"
        and port in (None, 443)
        and bool(access_client_id)
        and bool(access_client_secret)
    )

    if common_invalid or not (local_url or cloudflare_url):
        raise RuntimeError(
            "OLLAMA_BASE_URL must be a loopback HTTP URL or https://ollama.risoca.xyz with Access service-token values configured."
        )
    return value


OLLAMA_BASE_URL = _ollama_base_url()
OLLAMA_HTTP_HEADERS = {}
if urlsplit(OLLAMA_BASE_URL).hostname == "ollama.risoca.xyz":
    OLLAMA_HTTP_HEADERS = {
        key: value
        for key, value in {
            "CF-Access-Client-Id": os.getenv("CF_ACCESS_CLIENT_ID", "").strip(),
            "CF-Access-Client-Secret": os.getenv("CF_ACCESS_CLIENT_SECRET", "").strip(),
        }.items()
        if value
    }
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen3:32b-q8_0").strip() or "qwen3:32b-q8_0"
OLLAMA_VISION_MODEL = os.getenv("OLLAMA_VISION_MODEL", "").strip()
ensure_ai_layout(
    base_url=OLLAMA_BASE_URL,
    text_model=OLLAMA_MODEL,
    vision_model=OLLAMA_VISION_MODEL,
)
OLLAMA_MODEL = selected_text_model(OLLAMA_MODEL)
OLLAMA_VISION_MODEL = selected_vision_model(OLLAMA_VISION_MODEL)
OLLAMA_MODELS = str(OLLAMA_MODELS_DIR)
OLLAMA_EXE = str(OLLAMA_EXECUTABLE)
os.environ["OLLAMA_MODELS"] = OLLAMA_MODELS
os.environ["HF_HOME"] = str(CACHE_WHISPER)
os.environ["HUGGINGFACE_HUB_CACHE"] = str(CACHE_WHISPER / "hub")
os.environ["TRANSFORMERS_CACHE"] = str(CACHE_WHISPER / "transformers")
tempfile.tempdir = str(AI_TEMP_DIR)
try:
    OLLAMA_TIMEOUT_SECONDS = float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "300"))
    OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "8192"))
except ValueError as exc:
    raise RuntimeError("OLLAMA_TIMEOUT_SECONDS and OLLAMA_NUM_CTX must be numeric.") from exc
if OLLAMA_TIMEOUT_SECONDS <= 0 or OLLAMA_NUM_CTX < 1024:
    raise RuntimeError("OLLAMA_TIMEOUT_SECONDS must be positive and OLLAMA_NUM_CTX at least 1024.")

LOCAL_WHISPER_MODEL = os.getenv("LOCAL_WHISPER_MODEL", "base")
LOCAL_WHISPER_DEVICE = os.getenv("LOCAL_WHISPER_DEVICE", "auto")  # auto / cpu / cuda
LOCAL_OUTPUT_DIR = os.path.abspath(
    os.path.expanduser(os.getenv("LOCAL_OUTPUT_DIR", "output").strip() or "output")
)
_WINDOWS_DRIVE_PATH = re.compile(r"(^|[/\\])[A-Za-z]:[/\\]")


def windows_style_path(value) -> bool:
    """True for D:\\clips, D:/clips, UNC paths, and those paths joined onto a Linux folder."""
    text = str(value or "").strip().strip('"')
    return bool(_WINDOWS_DRIVE_PATH.search(text)) or text.startswith("\\\\") or text.startswith("//")


def default_clip_output_dir() -> str:
    """Youtube-Clip on the project's drive on Windows; the persistent volume on RunPod."""
    return str(default_clip_dir())


def resolve_clip_output_dir(value=None) -> Path:
    """Absolute clip folder. Windows drive paths stay valid on Windows and are not joined on Linux."""
    raw = str(value or "").strip().strip('"')
    if os.name == "nt":
        path = Path(os.path.expandvars(os.path.expanduser(raw or default_clip_output_dir())))
        if not path.is_absolute():
            raise ValueError("Output folder must be an absolute path, such as D:\\Youtube-Clip.")
        return path.resolve()
    if not raw or windows_style_path(raw):
        path = Path(default_clip_output_dir())
    else:
        path = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not path.is_absolute() or windows_style_path(path.name) or windows_style_path(str(path)):
            path = Path(default_clip_output_dir())
    return path.resolve()


CLIP_OUTPUT_DIR = str(resolve_clip_output_dir(os.getenv("CLIP_OUTPUT_DIR", "")))
LOCAL_CACHE_DIR = os.path.abspath(
    os.path.expanduser(
        os.getenv("LOCAL_CACHE_DIR", str(CACHE_PROCESSING)).strip()
        or str(CACHE_PROCESSING)
    )
)
try:
    LOCAL_CACHE_RETENTION_DAYS = int(os.getenv("LOCAL_CACHE_RETENTION_DAYS", "0"))
    if LOCAL_CACHE_RETENTION_DAYS < 0:
        raise ValueError("must be zero or greater")
except ValueError as exc:
    raise RuntimeError("LOCAL_CACHE_RETENTION_DAYS must be zero (keep until cleared) or a positive whole number of days.") from exc

# VAD (Voice Activity Detection) settings for faster-whisper
# Default threshold is 0.5; lower = more sensitive, higher = less sensitive
# Default min_speech_duration_ms is 250ms; increase to avoid tiny false positives
# Default min_silence_duration_ms is 2000ms; increase to avoid splitting mid-sentence
# DISABLED by default because VAD is too aggressive on mixed speech/music content
LOCAL_WHISPER_VAD_FILTER = os.getenv("LOCAL_WHISPER_VAD_FILTER", "false").strip().lower() == "true"
_vad_params_env = os.getenv("LOCAL_WHISPER_VAD_PARAMETERS", "")
if _vad_params_env:
    import json
    LOCAL_WHISPER_VAD_PARAMETERS = json.loads(_vad_params_env)
else:
    # Match faster-whisper defaults when VAD is enabled
    LOCAL_WHISPER_VAD_PARAMETERS = {
        "threshold": 0.5,
        "min_speech_duration_ms": 250,
        "max_speech_duration_s": float("inf"),
        "min_silence_duration_ms": 2000,
        "speech_pad_ms": 400,
    }


_PLACEHOLDER_KEY = re.compile(
    r"^(?:your_[a-z0-9_-]*key_here|xxx+|x{4,}|changeme|change[-_ ]?me|"
    r"replace[-_ ]?me|placeholder|<[^>]+>)$",
    re.IGNORECASE,
)


def _require_key(
    value: str,
    name: str,
    setup_hint: str,
    expected_prefix: str = "",
) -> str:
    if not value:
        raise RuntimeError(f"{name} is not set. {setup_hint}")
    if _PLACEHOLDER_KEY.fullmatch(value.strip()):
        raise RuntimeError(
            f"{name} still contains a placeholder value. Replace it with a real key. {setup_hint}"
        )
    if len(value) < 16:
        raise RuntimeError(f"{name} looks too short to be a valid API key. {setup_hint}")
    if expected_prefix and not value.startswith(expected_prefix):
        raise RuntimeError(
            f"{name} must start with {expected_prefix!r}. Check that you supplied the right key. {setup_hint}"
        )
    return value


def require_api_key() -> str:
    return _require_key(
        MUAPI_API_KEY,
        "MUAPI_API_KEY",
        "Add it to your .env file or export it as an environment variable.",
    )


def require_openai_key() -> str:
    return _require_key(
        OPENAI_API_KEY,
        "OPENAI_API_KEY",
        "Local mode needs an OpenAI key for highlight ranking. Add it to your .env or export it, "
        "or switch back to --mode api.",
        expected_prefix="sk-",
    )


def require_gemini_key() -> str:
    return _require_key(
        GEMINI_API_KEY,
        "GEMINI_API_KEY",
        "Gemini needs an API key. Add GEMINI_API_KEY to your project .env file, or choose another configured provider.",
    )


def require_xai_key() -> str:
    return _require_key(
        XAI_API_KEY,
        "XAI_API_KEY",
        "Grok needs an xAI API key. Add XAI_API_KEY to your project .env file. xAI keys start with xai-.",
        expected_prefix="xai-",
    )
