#!/usr/bin/env bash
set -euo pipefail
REPO=/opt/RiSoCa-Clipper
DATA=/workspace/risoca-ai
ENV_FILE="$REPO/.env.runpod"
if [[ "$(pwd -P)" != "$REPO" ]]; then echo "Run this from $REPO." >&2; exit 1; fi
if [[ ! -f "$ENV_FILE" ]]; then echo "Missing $ENV_FILE; run ./runpod/setup.sh first." >&2; exit 1; fi
set -a
. "$ENV_FILE"
set +a
export PYTHON_DOTENV_DISABLED=1
mkdir -p "$DATA/clipper-state" "$DATA/cache" "$DATA/output" "$DATA/logs"
if ! curl -fsS --max-time 3 "${OLLAMA_BASE_URL:-http://127.0.0.1:11434}/api/tags" >/dev/null; then
  echo "Ollama is not reachable. Start it with ./runpod/start-ollama.sh first." >&2; exit 1
fi
PYTHON="$REPO/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then echo "Missing Python environment; run ./runpod/setup.sh first." >&2; exit 1; fi
PID_FILE="$DATA/clipper-state/dashboard.pid"
if [[ -f "$PID_FILE" ]] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
  echo "Dashboard is already running at http://127.0.0.1:${CLIPPER_DASHBOARD_PORT:-8765}."
  exit 0
fi
nohup "$PYTHON" -m shorts_generator.dashboard >> "$DATA/logs/dashboard.log" 2>&1 </dev/null &
PID=$!
echo "$PID" > "$PID_FILE"
for _ in $(seq 1 30); do
  if curl -fsS --max-time 2 "http://127.0.0.1:${CLIPPER_DASHBOARD_PORT:-8765}/api/status" >/dev/null 2>&1; then
    echo "Dashboard is ready on the server at http://127.0.0.1:${CLIPPER_DASHBOARD_PORT:-8765}."
    echo "Keep it private; connect from your PC using an SSH local port forward."
    exit 0
  fi
  if ! kill -0 "$PID" 2>/dev/null; then break; fi
  sleep 1
done
echo "Dashboard did not start. See $DATA/logs/dashboard.log" >&2
exit 1
