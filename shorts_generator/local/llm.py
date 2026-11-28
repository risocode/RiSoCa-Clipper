"""LLM backends — local or Cloudflare-protected Ollama, OpenAI, or Gemini."""
import base64
import json
import queue
import threading

import requests

from ..config import (
    GEMINI_MODEL,
    GEMINI_TIMEOUT_SECONDS,
    LLM_PROVIDER,
    OLLAMA_BASE_URL,
    OLLAMA_HTTP_HEADERS,
    OLLAMA_MODEL,
    OLLAMA_NUM_CTX,
    OLLAMA_TIMEOUT_SECONDS,
    OLLAMA_VISION_MODEL,
    OPENAI_MODEL,
    require_gemini_key,
    require_openai_key,
)


def check_ollama(model: str = None) -> None:
    """Fail early with a useful message if the configured Ollama model is unavailable."""
    try:
        response = requests.get(
            f"{OLLAMA_BASE_URL}/api/tags",
            timeout=5,
            **({"headers": OLLAMA_HTTP_HEADERS} if OLLAMA_HTTP_HEADERS else {}),
        )
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        raise RuntimeError(
            f"Cannot reach Ollama at {OLLAMA_BASE_URL}. Check that the configured "
            "configured Ollama endpoint is running and reachable, then retry."
        ) from exc
    except ValueError as exc:
        raise RuntimeError(f"Ollama at {OLLAMA_BASE_URL} returned invalid model data.") from exc

    available = {
        item.get("name") or item.get("model")
        for item in payload.get("models", [])
        if isinstance(item, dict)
    }
    selected_model = model or OLLAMA_MODEL
    if selected_model not in available:
        raise RuntimeError(
            f"Model {selected_model!r} is not available from {OLLAMA_BASE_URL}. "
            f"Available models: {', '.join(sorted(x for x in available if x)) or '(none)'}. "
            "Choose a model installed on the configured Ollama server."
        )


def call_ollama_llm(prompt: str, model: str = None, cancel_event=None) -> str:
    """Call the Clipper's local Ollama chat endpoint and request JSON output."""
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("Job cancelled during Ollama highlight analysis.")

    result_queue = queue.Queue(maxsize=1)
    shared = {"response": None}

    def read_response():
        response = None
        try:
            response = requests.post(
                f"{OLLAMA_BASE_URL}/api/chat",
                json={
                    "model": model or OLLAMA_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": True,
                    "format": "json",
                    # Qwen3 can spend the short JSON response budget on hidden reasoning.
                    "think": False,
                    "keep_alive": "2m",
                    "options": {"temperature": 0.2, "num_ctx": OLLAMA_NUM_CTX, "num_predict": 384},
                },
                timeout=(5, OLLAMA_TIMEOUT_SECONDS),
                stream=True,
                **({"headers": OLLAMA_HTTP_HEADERS} if OLLAMA_HTTP_HEADERS else {}),
            )
            shared["response"] = response
            response.raise_for_status()
            pieces = []
            for line in response.iter_lines(decode_unicode=True):
                if not line:
                    continue
                if isinstance(line, bytes):
                    line = line.decode("utf-8")
                payload = json.loads(line)
                if payload.get("error"):
                    raise RuntimeError(str(payload["error"]))
                content = payload.get("message", {}).get("content")
                if isinstance(content, str):
                    pieces.append(content)
                if payload.get("done"):
                    result_queue.put(("complete", "".join(pieces)))
                    return
            result_queue.put(("error", RuntimeError("Ollama closed the response before completing it.")))
        except Exception as exc:
            result_queue.put(("error", exc))
        finally:
            if response is not None:
                response.close()

    worker = threading.Thread(target=read_response, name="ollama-response", daemon=True)
    worker.start()
    while True:
        if cancel_event is not None and cancel_event.is_set():
            response = shared.get("response")
            if response is not None:
                response.close()
            raise RuntimeError("Job cancelled during Ollama highlight analysis.")
        try:
            kind, value = result_queue.get(timeout=0.1)
        except queue.Empty:
            continue
        if kind == "complete":
            if not value.strip():
                raise RuntimeError("Ollama returned no message content.")
            return value
        if isinstance(value, requests.Timeout):
            raise RuntimeError(
                f"Ollama did not finish within {OLLAMA_TIMEOUT_SECONDS:g} seconds. "
                "Try qwen2.5:3b or increase OLLAMA_TIMEOUT_SECONDS."
            ) from value
        if isinstance(value, requests.RequestException):
            detail = getattr(getattr(value, "response", None), "text", "")
            raise RuntimeError(f"Ollama request failed: {detail or value}") from value
        if isinstance(value, RuntimeError):
            raise value
        raise RuntimeError(f"Ollama request failed: {value}") from value


def call_ollama_vision(prompt: str, images: list[bytes], model: str = None) -> str:
    """Send timestamped keyframes to an explicitly configured local vision model."""
    selected_model = model or OLLAMA_VISION_MODEL
    if not selected_model:
        raise RuntimeError("No local vision model is configured. Set OLLAMA_VISION_MODEL to an installed Ollama vision model.")
    payload = {
        "model": selected_model,
        "messages": [{
            "role": "user", "content": prompt,
            "images": [base64.b64encode(image).decode("ascii") for image in images],
        }],
        "stream": False,
        "format": "json",
        "keep_alive": "2m",
        "options": {"temperature": 0.1, "num_ctx": min(OLLAMA_NUM_CTX, 8192), "num_predict": 1024},
    }
    try:
        response = requests.post(
            f"{OLLAMA_BASE_URL}/api/chat",
            json=payload,
            timeout=(5, OLLAMA_TIMEOUT_SECONDS),
            **({"headers": OLLAMA_HTTP_HEADERS} if OLLAMA_HTTP_HEADERS else {}),
        )
        response.raise_for_status()
        result = response.json()
    except requests.Timeout as exc:
        raise RuntimeError(f"Local vision model {selected_model} timed out.") from exc
    except requests.RequestException as exc:
        raise RuntimeError(f"Local vision request failed: {exc}") from exc
    except ValueError as exc:
        raise RuntimeError("Ollama returned invalid vision response data.") from exc
    content = result.get("message", {}).get("content", "")
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("The local vision model returned no observations.")
    return content
def call_openai_llm(prompt: str, model: str = None) -> str:
    """OpenAI Chat Completions backend used by --mode local."""
    try:
        from openai import OpenAI  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "openai is required for --mode local. Install it with:\n"
            "    pip install -r requirements-local.txt"
        ) from e

    client = OpenAI(api_key=require_openai_key())
    response = client.chat.completions.create(
        model=model or OPENAI_MODEL,
        temperature=0.7,
        messages=[{"role": "user", "content": prompt}],
    )
    return response.choices[0].message.content or ""


def call_gemini_llm(prompt: str, model: str = None) -> str:
    """Gemini backend used by --mode local when LLM_PROVIDER=gemini."""
    try:
        from google import genai  # type: ignore
        from google.genai import types  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "google-genai is required for LLM_PROVIDER=gemini. Install it with:\n"
            "    pip install -r requirements-local.txt"
        ) from e

    client = genai.Client(
        api_key=require_gemini_key(),
        http_options=types.HttpOptions(timeout=int(GEMINI_TIMEOUT_SECONDS * 1000)),
    )
    response = client.models.generate_content(
        model=model or GEMINI_MODEL,
        contents=prompt,
        config={
            "temperature": 0.2,
            "response_mime_type": "application/json",
            "max_output_tokens": 8192,
        },
    )
    return response.text or ""


def call_local_llm(prompt: str, model: str = None, cancel_event=None, provider: str = None) -> str:
    """Dispatch to the configured local LLM provider."""
    selected_provider = (provider or LLM_PROVIDER or "openai").strip().lower()
    if selected_provider == "openai":
        return call_openai_llm(prompt, model=model)
    if selected_provider == "gemini":
        return call_gemini_llm(prompt, model=model)
    if selected_provider == "ollama":
        return call_ollama_llm(prompt, model=model, cancel_event=cancel_event)
    raise RuntimeError(
        f"Unknown LLM provider {selected_provider!r}. Use 'ollama', 'openai', or 'gemini'."
    )
