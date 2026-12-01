"""LLM backends — local or Cloudflare-protected Ollama, OpenAI, or Gemini."""
import base64
import json
import queue
import threading
import time

import requests

from ..config import (
    GEMINI_MODEL,
    GEMINI_TIMEOUT_SECONDS,
    XAI_BASE_URL,
    XAI_MODEL,
    LLM_PROVIDER,
    OLLAMA_BASE_URL,
    OLLAMA_HTTP_HEADERS,
    OLLAMA_MODEL,
    OLLAMA_NUM_CTX,
    OLLAMA_TIMEOUT_SECONDS,
    OLLAMA_VISION_MODEL,
    OPENAI_MODEL,
    require_gemini_key,
    require_xai_key,
    require_openai_key,
)


def _ollama_endpoint(base_url: str = None) -> tuple[str, dict]:
    """Resolve one machine URL. Headers stay on the configured RunPod endpoint only."""
    url = str(base_url or OLLAMA_BASE_URL).strip().rstrip("/")
    extra = {}
    if url == OLLAMA_BASE_URL and OLLAMA_HTTP_HEADERS:
        extra["headers"] = OLLAMA_HTTP_HEADERS
    return url, extra


def _is_vision_model(name: str, capabilities: list) -> bool:
    caps = [str(item).strip().lower() for item in capabilities if str(item).strip()]
    if caps:
        return "vision" in caps
    lowered = str(name or "").lower()
    return "-vl" in lowered or ":vl" in lowered or "vision" in lowered


def _model_record(item: dict) -> dict:
    details = item.get("details") if isinstance(item.get("details"), dict) else {}
    raw_caps = item.get("capabilities")
    if raw_caps is None:
        raw_caps = details.get("capabilities") or []
    if isinstance(raw_caps, str):
        raw_caps = [raw_caps]
    capabilities = [str(cap).strip().lower() for cap in raw_caps if str(cap).strip()]
    name = str(item.get("name") or item.get("model") or "")
    vision = _is_vision_model(name, capabilities)
    try:
        context_length = int(details.get("context_length") or 0)
    except (TypeError, ValueError):
        context_length = 0
    try:
        size = int(item.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return {
        "name": name,
        "size": size,
        "modified_at": item.get("modified_at"),
        "digest": str(item.get("digest") or "")[:16],
        "family": str(details.get("family") or ""),
        "parameter_size": str(details.get("parameter_size") or ""),
        "quantization": str(details.get("quantization_level") or ""),
        "context_length": context_length,
        "capabilities": capabilities,
        "vision": vision,
        "capability_label": "Vision + Text" if vision else "Text",
    }


def check_ollama(model: str = None, base_url: str = None) -> None:
    """Fail early with a useful message if the selected machine's model is unavailable."""
    url, extra = _ollama_endpoint(base_url)
    try:
        response = requests.get(f"{url}/api/tags", timeout=5, **extra)
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        raise RuntimeError(
            f"Cannot reach Ollama at {url}. Check that this machine's Ollama endpoint "
            "is running and reachable, then retry."
        ) from exc
    except ValueError as exc:
        raise RuntimeError(f"Ollama at {url} returned invalid model data.") from exc

    available = {
        item.get("name") or item.get("model")
        for item in payload.get("models", [])
        if isinstance(item, dict)
    }
    selected_model = model or OLLAMA_MODEL
    if selected_model not in available:
        raise RuntimeError(
            f"Model {selected_model!r} is not available from {url}. "
            f"Available models: {', '.join(sorted(x for x in available if x)) or '(none)'}. "
            "Choose a model installed on this Ollama machine."
        )


def probe_ollama(base_url: str = None) -> dict:
    """Read one machine's version, installed models, and loaded models."""
    url, extra = _ollama_endpoint(base_url)
    result = {
        "reachable": False,
        "server_url": url,
        "models": [],
        "model_inventory": [],
        "loaded_models": [],
        "version": "",
        "message": "",
    }
    try:
        response = requests.get(f"{url}/api/tags", timeout=(2, 5), **extra)
        response.raise_for_status()
        raw_models = [item for item in response.json().get("models", []) if isinstance(item, dict)]
    except requests.RequestException:
        result["message"] = (
            f"Offline. Nothing responded at {url}. "
            "This machine was left offline and another machine was not used."
        )
        return result
    except ValueError:
        result["message"] = f"Ollama at {url} returned invalid model data."
        return result

    inventory = [_model_record(item) for item in raw_models if _model_record(item)["name"]]
    result["reachable"] = True
    result["model_inventory"] = inventory
    # Every installed model stays selectable. Vision support is a capability, not a reason to hide it.
    result["models"] = [item["name"] for item in inventory]
    try:
        ps_response = requests.get(f"{url}/api/ps", timeout=(2, 3), **extra)
        ps_response.raise_for_status()
        result["loaded_models"] = [
            _model_record(item) for item in ps_response.json().get("models", []) if isinstance(item, dict)
        ]
    except (requests.RequestException, ValueError, TypeError):
        result["loaded_models"] = []
    try:
        version_response = requests.get(f"{url}/api/version", timeout=(2, 3), **extra)
        version_response.raise_for_status()
        result["version"] = str(version_response.json().get("version") or "Unknown")
    except (requests.RequestException, ValueError, TypeError):
        result["version"] = "Unknown"
    result["message"] = "Ollama is ready." if result["models"] else "Ollama is running, but no text models are installed on this machine."
    return result


def _json_object_text(text: str) -> str:
    """Return the last complete JSON object in text, or an empty string."""
    decoder = json.JSONDecoder()
    found = ""
    index = 0
    while index < len(text):
        start = text.find("{", index)
        if start < 0:
            return found
        try:
            value, end = decoder.raw_decode(text[start:])
        except ValueError:
            index = start + 1
            continue
        if isinstance(value, dict):
            found = text[start:start + end]
        index = start + end
    return found


def _visible_model_answer(content: str, thinking: str = "") -> str:
    """Prefer the answer channel. A thinking model may leave that blank and put JSON in reasoning."""
    text = str(content or "").strip()
    if text:
        return text
    return _json_object_text(str(thinking or ""))


def _token_repeat_abort(message: str) -> bool:
    return "token repeat limit" in str(message or "").casefold()


class _RepeatAbort(RuntimeError):
    """Ollama stopped a looping prediction before a usable JSON object was finished."""


def _report_model_activity(callback, phase: str, text: str, state: dict) -> None:
    """Send the latest model text to the dashboard at a readable pace."""
    if callback is None:
        return
    now = time.monotonic()
    if state.get("phase") == phase and now - state.get("at", 0) < 0.4:
        return
    state["phase"] = phase
    state["at"] = now
    try:
        callback(phase, str(text or "")[-4000:])
    except Exception:
        return


def call_ollama_llm(prompt: str, model: str = None, cancel_event=None, base_url: str = None, activity_callback=None) -> str:
    """Call Ollama for JSON, retrying once if a thinking model returns no answer text."""
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("Job cancelled during Ollama highlight analysis.")

    result_queue = queue.Queue(maxsize=1)
    shared = {"response": None}

    def read_response():
        repeat_abort = False
        for attempt in range(2):
            response = None
            try:
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("Job cancelled during Ollama highlight analysis.")
                request_prompt = prompt
                if attempt and repeat_abort:
                    request_prompt += (
                        "\n\nOutput retry: the previous answer repeated itself and was stopped. "
                        "Return one compact JSON object with a highlights array, then stop. "
                        "Do not repeat keys, punctuation, or the same sentence."
                    )
                elif attempt:
                    request_prompt += (
                        "\n\nOutput retry: follow the task and data-safety rules above, then return "
                        "the requested non-empty JSON answer only. Do not return analysis or a blank answer."
                    )
                options = {
                    "temperature": 0.2,
                    "num_ctx": OLLAMA_NUM_CTX,
                    "num_predict": 2048,
                    "repeat_penalty": 1.12,
                    "repeat_last_n": 256,
                }
                if attempt and repeat_abort:
                    options.update({
                        "temperature": 0.1,
                        "num_predict": 1536,
                        "repeat_penalty": 1.35,
                        "frequency_penalty": 0.4,
                    })
                elif attempt:
                    options["num_predict"] = 4096
                url, extra = _ollama_endpoint(base_url)
                response = requests.post(
                    f"{url}/api/chat",
                    json={
                        "model": model or OLLAMA_MODEL,
                        "messages": [{"role": "user", "content": request_prompt}],
                        "stream": True,
                        "format": "json",
                        "think": False,
                        "keep_alive": "2m",
                        "options": options,
                    },
                    timeout=(5, OLLAMA_TIMEOUT_SECONDS),
                    stream=True,
                    **extra,
                )
                shared["response"] = response
                response.raise_for_status()
                pieces = []
                thoughts = []
                completed = False
                activity_state = {}
                selected_model = model or OLLAMA_MODEL
                _report_model_activity(
                    activity_callback, "working", f"Asking {selected_model} for the next answer.", activity_state,
                )
                for line in response.iter_lines(decode_unicode=True):
                    if not line:
                        continue
                    if isinstance(line, bytes):
                        line = line.decode("utf-8")
                    payload = json.loads(line)
                    message = payload.get("message") if isinstance(payload.get("message"), dict) else {}
                    content = message.get("content")
                    thinking = message.get("thinking")
                    if isinstance(content, str):
                        pieces.append(content)
                    if isinstance(thinking, str):
                        thoughts.append(thinking)
                    visible_answer = "".join(pieces).strip()
                    visible_thought = "".join(thoughts).strip()
                    if visible_thought and not visible_answer:
                        _report_model_activity(activity_callback, "thinking", visible_thought, activity_state)
                    elif visible_answer:
                        _report_model_activity(activity_callback, "answer", visible_answer, activity_state)
                    failure = str(payload.get("error") or payload.get("done_reason") or "")
                    if _token_repeat_abort(failure):
                        salvaged = _json_object_text("".join(pieces)) or _json_object_text("".join(thoughts))
                        if salvaged:
                            result_queue.put(("complete", salvaged))
                            return
                        raise _RepeatAbort(failure)
                    if payload.get("error"):
                        raise RuntimeError(str(payload["error"]))
                    if payload.get("done"):
                        completed = True
                        break
                if not completed:
                    raise RuntimeError("Ollama closed the response before completing it.")
                answer = _visible_model_answer("".join(pieces), "".join(thoughts))
                if answer.strip():
                    result_queue.put(("complete", answer))
                    return
                if attempt == 1:
                    raise RuntimeError("Ollama completed twice without visible answer text.")
            except _RepeatAbort:
                if attempt == 1:
                    result_queue.put(("error", RuntimeError(
                        "Ollama stopped because the model repeated itself and did not finish a JSON answer."
                    )))
                    return
                repeat_abort = True
            except Exception as exc:
                result_queue.put(("error", exc))
                return
            finally:
                if response is not None:
                    response.close()
        result_queue.put(("error", RuntimeError("Ollama returned no answer after one retry.")))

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
            return value
        if isinstance(value, requests.Timeout):
            raise RuntimeError(
                f"Ollama did not finish within {OLLAMA_TIMEOUT_SECONDS:g} seconds. "
                "Try qwen2.5:3b or increase OLLAMA_TIMEOUT_SECONDS."
            ) from value
        if isinstance(value, requests.RequestException):
            status = getattr(getattr(value, "response", None), "status_code", None)
            status_text = f" (HTTP {status})" if status else ""
            raise RuntimeError(f"Ollama request failed{status_text}.") from value
        if isinstance(value, RuntimeError):
            raise value
        raise RuntimeError(f"Ollama request failed: {value}") from value


def call_ollama_vision(prompt: str, images: list[bytes], model: str = None, base_url: str = None) -> str:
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
        "think": False,
        "keep_alive": "2m",
        "options": {"temperature": 0.1, "num_ctx": min(OLLAMA_NUM_CTX, 8192), "num_predict": 1024},
    }
    try:
        url, extra = _ollama_endpoint(base_url)
        response = requests.post(
            f"{url}/api/chat",
            json=payload,
            timeout=(5, OLLAMA_TIMEOUT_SECONDS),
            **extra,
        )
        response.raise_for_status()
        result = response.json()
    except requests.Timeout as exc:
        raise RuntimeError(f"Local vision model {selected_model} timed out.") from exc
    except requests.RequestException as exc:
        raise RuntimeError(f"Local vision request failed: {exc}") from exc
    except ValueError as exc:
        raise RuntimeError("Ollama returned invalid vision response data.") from exc
    message = result.get("message") if isinstance(result.get("message"), dict) else {}
    content = _visible_model_answer(str(message.get("content") or ""), str(message.get("thinking") or ""))
    if not content:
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


def list_xai_models() -> list:
    """Model ids from the xAI account. Image and audio models stay out of the highlight list."""
    try:
        response = requests.get(
            f"{XAI_BASE_URL}/models",
            headers={"Authorization": f"Bearer {require_xai_key()}"},
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
    except requests.Timeout as exc:
        raise RuntimeError("Grok took too long to return its model list.") from exc
    except requests.RequestException as exc:
        raise RuntimeError("Grok could not return its model list. Check XAI_API_KEY in the project .env file.") from exc
    except ValueError as exc:
        raise RuntimeError("Grok returned an unreadable model list.") from exc
    names = []
    for item in payload.get("data") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("id") or "").strip()
        lowered = name.lower()
        if not name or any(part in lowered for part in ("image", "video", "tts", "whisper", "embed", "audio")):
            continue
        names.append(name)
    return sorted(set(names))


def call_xai_vision(prompt: str, images: list, model: str = None) -> str:
    """Send keyframes to Grok. Image bytes stay on the xAI request and never go to the local 8B model."""
    if not images:
        raise RuntimeError("Grok received no frames to inspect.")
    selected_model = model or XAI_MODEL
    try:
        from openai import OpenAI  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "openai is required for Grok. Install it with:\n"
            "    pip install -r requirements-local.txt"
        ) from e
    content = [{"type": "text", "text": prompt}]
    for image in images:
        encoded = image if isinstance(image, str) else base64.b64encode(image).decode("ascii")
        content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{encoded}"},
        })
    client = OpenAI(api_key=require_xai_key(), base_url=XAI_BASE_URL)
    try:
        response = client.chat.completions.create(
            model=selected_model,
            temperature=0.1,
            messages=[{"role": "user", "content": content}],
        )
    except Exception as exc:
        raise RuntimeError(f"Grok could not inspect the frames with {selected_model}.") from exc
    answer = response.choices[0].message.content or ""
    if not answer:
        raise RuntimeError(f"Grok returned no frame observations from {selected_model}.")
    return answer


def call_xai_llm(prompt: str, model: str = None) -> str:
    """xAI Grok chat backend. The API matches OpenAI chat completions."""
    try:
        from openai import OpenAI  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "openai is required for Grok. Install it with:\n"
            "    pip install -r requirements-local.txt"
        ) from e

    client = OpenAI(api_key=require_xai_key(), base_url=XAI_BASE_URL)
    response = client.chat.completions.create(
        model=model or XAI_MODEL,
        temperature=0.2,
        messages=[{"role": "user", "content": prompt}],
    )
    return response.choices[0].message.content or ""


def call_local_llm(prompt: str, model: str = None, cancel_event=None, provider: str = None, base_url: str = None, activity_callback=None) -> str:
    """Dispatch to the configured local LLM provider and, for Ollama, one machine."""
    selected_provider = (provider or LLM_PROVIDER or "ollama").strip().lower()
    if selected_provider == "openai":
        return call_openai_llm(prompt, model=model)
    if selected_provider == "gemini":
        return call_gemini_llm(prompt, model=model)
    if selected_provider == "xai":
        return call_xai_llm(prompt, model=model)
    if selected_provider == "ollama":
        kwargs = {"model": model, "cancel_event": cancel_event, "activity_callback": activity_callback}
        if base_url:
            kwargs["base_url"] = base_url
        return call_ollama_llm(prompt, **kwargs)
    raise RuntimeError(
        f"Unknown LLM provider {selected_provider!r}. Use 'ollama', 'openai', 'gemini', or 'xai'."
    )
