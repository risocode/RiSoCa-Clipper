"""Loopback Ollama endpoints for RunPod, the Windows PC, and the laptop.

Each machine is a separate Ollama server. The same model name on two machines
is two different choices. Cloud-provider fallback always stays on RunPod.

Local standalone mode is for running the dashboard on the Windows PC while
RunPod is stopped. The PC then uses its own Ollama on port 11434. RunPod and
the laptop stay unavailable and are not given another machine's URL.
"""
from __future__ import annotations

import os

from .config import OLLAMA_BASE_URL

LOCAL_OLLAMA_URL = "http://127.0.0.1:11434"

RUNPOD = "runpod"
DESKTOP = "desktop"
LAPTOP = "laptop"

_MACHINES = (
    {
        "id": RUNPOD,
        "label": "Ollama — RunPod L40S",
        "short_label": "RunPod",
        "endpoint": "runpod-ollama",
        "port": 11435,
    },
    {
        "id": DESKTOP,
        "label": "Ollama — My Windows PC",
        "short_label": "Windows PC",
        "endpoint": "desktop-ollama",
        "port": 11436,
    },
    {
        "id": LAPTOP,
        "label": "Ollama — My Laptop",
        "short_label": "Laptop",
        "endpoint": "laptop-ollama",
        "port": 11437,
    },
)
_BY_ID = {item["id"]: item for item in _MACHINES}
_ENDPOINT_BY_ID = {item["id"]: item["endpoint"] for item in _MACHINES}


def local_standalone_mode() -> bool:
    """True when this Windows process should use local Ollama and ignore remote machines."""
    raw = os.getenv("CLIPPER_LOCAL_STANDALONE", "").strip().lower()
    return raw in {"1", "true", "yes", "on", "local"}


def machine_catalog() -> list[dict]:
    return [resolve_machine(item["id"]) for item in _MACHINES]


def resolve_machine(machine: str | None) -> dict:
    """Return the selected machine. A missing id stays on RunPod."""
    key = str(machine or RUNPOD).strip().lower() or RUNPOD
    spec = _BY_ID.get(key)
    if spec is None:
        raise ValueError("Choose RunPod, Windows PC, or Laptop.")
    resolved = dict(spec)
    resolved["execution"] = "local-standalone" if local_standalone_mode() else "multi-machine"
    if local_standalone_mode():
        if key == DESKTOP:
            resolved["base_url"] = LOCAL_OLLAMA_URL
            resolved["available"] = True
            resolved["unavailable_reason"] = ""
        elif key == RUNPOD:
            resolved["base_url"] = ""
            resolved["available"] = False
            resolved["unavailable_reason"] = (
                "Offline · RunPod is stopped. This Windows session does not send requests to RunPod."
            )
        else:
            resolved["base_url"] = ""
            resolved["available"] = False
            resolved["unavailable_reason"] = (
                "Offline · The laptop is not part of this Windows session. Requests stay on this PC."
            )
        return resolved
    resolved["base_url"] = OLLAMA_BASE_URL if key == RUNPOD else f"http://127.0.0.1:{spec['port']}"
    resolved["available"] = True
    resolved["unavailable_reason"] = ""
    return resolved


def cloud_fallback_machine() -> dict:
    """Gemini/OpenAI recovery stays on RunPod and never uses the PC or laptop."""
    return resolve_machine(RUNPOD)


def parse_provider_choice(provider, machine=None) -> tuple[str, str | None]:
    """Split a dashboard provider value into provider plus Ollama machine."""
    raw = str(provider or "ollama").strip().lower()
    selected = str(machine or "").strip().lower()
    if raw in {"gemini", "openai", "xai"}:
        if selected:
            raise ValueError("Gemini, OpenAI, and Grok do not use an Ollama machine.")
        return raw, None
    if raw.startswith("ollama:"):
        _, embedded = raw.split(":", 1)
        embedded = embedded.strip().lower()
        if selected and selected != embedded:
            raise ValueError("The selected provider and machine do not match.")
        selected = embedded
        raw = "ollama"
    if raw != "ollama":
        raise ValueError("Choose RunPod, Windows PC, Laptop, Gemini, OpenAI, or Grok.")
    return "ollama", resolve_machine(selected or RUNPOD)["id"]


def endpoint_for(machine: str | None) -> str:
    spec = resolve_machine(machine)
    return _ENDPOINT_BY_ID[spec["id"]]


def resolve_vision_model(
    machine: str | None,
    selected_model: str,
    configured_model: str,
    models: list[dict],
) -> tuple[str, str]:
    """Use the selected model when it supports vision, otherwise the saved vision model.

    Both lookups stay on this machine's inventory. A text-only selection does not
    borrow a different vision model unless that model is the saved vision setting.
    """
    spec = resolve_machine(machine)
    selected_name = str(selected_model or "").strip()
    selected = next((item for item in models if str(item.get("name") or "") == selected_name), None)
    if selected and selected.get("vision"):
        return selected_name, f"Vision ready on {spec['label']} · {selected_name}"
    return select_vision_model(machine, configured_model, models)


def provider_choice_state(info: dict | None) -> dict:
    """Describe what the Create page should show for one provider payload."""
    info = info or {}
    if info.get("checked") is not True:
        return {"state": "checking", "status_text": "Checking this machine…", "models": []}
    if not info.get("reachable"):
        return {
            "state": "offline",
            "status_text": info.get("message") or "Offline. The SSH tunnel is not available.",
            "models": [],
        }
    models = []
    for item in info.get("model_inventory") or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        vision = bool(item.get("vision"))
        models.append({
            "name": item["name"],
            "vision": vision,
            "label": f"{item['name']} — {'Vision + Text' if vision else 'Text'}",
            "capabilities": list(item.get("capabilities") or []),
        })
    if not models:
        for name in info.get("models") or []:
            models.append({"name": name, "vision": False, "label": f"{name} — Text", "capabilities": []})
    return {"state": "online", "status_text": "Online", "models": models}


def select_vision_model(machine: str | None, configured_model: str, models: list[dict]) -> tuple[str, str]:
    """Use the configured vision model only when it is installed on this machine.

    Returns (model_name, message). An empty model name means vision stays off.
    Another machine's inventory must not be passed in.
    """
    spec = resolve_machine(machine)
    configured = str(configured_model or "").strip()
    if not configured:
        return "", f"No vision model is configured for {spec['label']}."
    match = next((item for item in models if str(item.get("name") or "") == configured), None)
    if match is None:
        return "", (
            f"{configured} is not installed on {spec['label']}. "
            "Frame description stayed off and was not sent to another machine."
        )
    if not match.get("vision"):
        return "", (
            f"{configured} on {spec['label']} does not support vision. "
            "A text-only model was not used for frames."
        )
    return configured, f"Vision ready on {spec['label']} · {configured}"
