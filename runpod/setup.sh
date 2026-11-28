#!/usr/bin/env bash
set -euo pipefail

REPO=/opt/RiSoCa-Clipper
if [[ "$(pwd -P)" != "$REPO" ]]; then
  echo "Run this from $REPO (the repository must stay on /opt)." >&2
  exit 1
fi
if [[ $EUID -ne 0 ]]; then
  echo "Run as root inside the RunPod container." >&2
  exit 1
fi

apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  ca-certificates curl ffmpeg git python3 python3-venv python3-pip \
  fonts-dejavu-core fonts-lato fonts-liberation fonts-noto-core fonts-ubuntu

if ! command -v ollama >/dev/null 2>&1; then
  echo "Installing the Ollama server binary; this does not download a model."
  curl -fsSL https://ollama.com/install.sh | sh
fi

python3 -m venv "$REPO/.venv"
"$REPO/.venv/bin/python" -m pip install --upgrade pip
"$REPO/.venv/bin/pip" install -r "$REPO/requirements-local.txt"

mkdir -p /workspace/risoca-ai/models /workspace/risoca-ai/clipper-state \
  /workspace/risoca-ai/cache /workspace/risoca-ai/output /workspace/risoca-ai/logs
if [[ ! -f "$REPO/.env.runpod" ]]; then
  cp "$REPO/.env.runpod.example" "$REPO/.env.runpod"
  echo "Created .env.runpod from the safe example. No credentials were added."
fi

echo "Setup finished. No model was pulled and existing /workspace data was left intact."
echo "Next: review .env.runpod, then run ./runpod/start-ollama.sh and ./runpod/start-dashboard.sh."
