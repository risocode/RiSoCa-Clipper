#!/usr/bin/env bash
set -euo pipefail
PID_FILE=/workspace/risoca-ai/clipper-state/dashboard.pid
if [[ ! -f "$PID_FILE" ]]; then echo "No dashboard PID file; nothing was stopped."; exit 0; fi
PID="$(cat "$PID_FILE")"
if [[ ! "$PID" =~ ^[0-9]+$ ]]; then echo "Invalid dashboard PID file; left it untouched." >&2; exit 1; fi
if ! kill -0 "$PID" 2>/dev/null; then rm -f "$PID_FILE"; echo "Dashboard was already stopped."; exit 0; fi
ARGS="$(ps -p "$PID" -o args= 2>/dev/null || true)"
if [[ "$ARGS" != *"shorts_generator.dashboard"* ]]; then echo "PID does not identify the Clipper dashboard; nothing was stopped." >&2; exit 1; fi
kill "$PID"
for _ in $(seq 1 20); do
  if ! kill -0 "$PID" 2>/dev/null; then rm -f "$PID_FILE"; echo "Dashboard stopped."; exit 0; fi
  sleep 0.5
done
echo "Dashboard is still stopping; PID record was kept." >&2
exit 1
