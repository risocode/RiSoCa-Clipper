#!/usr/bin/env bash
set -euo pipefail
REPO=/opt/RiSoCa-Clipper
DATA=/workspace/risoca-ai
ENV_FILE="$REPO/.env.runpod"
if [[ "$(pwd -P)" != "$REPO" ]]; then echo "Run this from $REPO." >&2; exit 1; fi
if [[ ! -f "$ENV_FILE" ]]; then echo "Missing $ENV_FILE; run ./runpod/setup.sh first." >&2; exit 1; fi
set -a
# This is the dedicated non-secret RunPod config, not the local .env.
. "$ENV_FILE"
set +a
OLLAMA_MODELS="${OLLAMA_MODELS_DIR:-$DATA/models}"
export OLLAMA_MODELS
export OLLAMA_HOST=127.0.0.1:11434
mkdir -p "$OLLAMA_MODELS" "$DATA/logs"

if ! command -v ollama >/dev/null 2>&1; then echo "Ollama is not installed; run ./runpod/setup.sh." >&2; exit 1; fi
if curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  echo "Ollama is already responding on 127.0.0.1:11434; leaving its process untouched."
else
  nohup ollama serve >> "$DATA/logs/ollama.log" 2>&1 </dev/null &
  echo $! > "$DATA/ollama.pid"
fi
for _ in $(seq 1 60); do
  if curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
if ! curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null; then
  echo "Ollama did not start. See $DATA/logs/ollama.log" >&2; exit 1
fi

MODEL="${OLLAMA_MODEL:-qwen3:32b-q8_0}"
if ! MODEL="$MODEL" python3 -c 'import json,os,sys,urllib.request; d=json.load(urllib.request.urlopen("http://127.0.0.1:11434/api/tags",timeout=5)); names={m.get("name",m.get("model","")) for m in d.get("models",[])}; sys.exit(0 if os.environ["MODEL"] in names else 1)'; then
  echo "Ollama is running, but $MODEL is not listed in $OLLAMA_MODELS." >&2
  echo "No model was downloaded. Check the existing model backup/path before pulling anything." >&2
  exit 2
fi
echo "Ollama is ready locally with $MODEL. No public endpoint or Cloudflare Tunnel is used."
