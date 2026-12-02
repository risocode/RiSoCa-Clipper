#!/usr/bin/env bash
# One-button start for Linux and macOS personal computers.
#   bash start.sh
# It checks this computer, installs what is missing, creates .env and the Youtube-Clip
# folder, downloads the AI model that fits this computer, then starts the dashboard.
# It never overwrites .env, deletes files, or stops another program.
# On the RunPod server use the scripts in runpod/ instead.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
ROOT="$(pwd)"
SETUP="$ROOT/shorts_generator/machine_setup.py"
OLLAMA_URL="http://127.0.0.1:11434"

say() { printf '%s\n' "$*"; }
fail() { say ""; say "$*"; exit 1; }

if [ -n "${RUNPOD_POD_ID:-}" ] || [ -d /workspace/risoca-ai/clipper-state ]; then
  fail "This looks like the RunPod server. Use the scripts in runpod/ there. This button is for personal computers."
fi

OS="$(uname -s)"
SUDO=""
if [ "$(id -u)" -ne 0 ]; then
  if command -v sudo >/dev/null 2>&1; then SUDO="sudo"; else SUDO="none"; fi
fi

as_root() {
  if [ "$SUDO" = "none" ]; then
    fail "Installing needs administrator rights, and sudo is not available. Run this as root, or install by hand: $*"
  fi
  $SUDO "$@"
}

online() { curl -fsS --max-time 8 -o /dev/null https://ollama.com 2>/dev/null; }

need_internet() {
  online || fail "$1 is missing and this computer is offline. Connect to the internet and run this again."
}

python_ok() {
  command -v "$1" >/dev/null 2>&1 && "$1" -c 'import sys, venv, ensurepip; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}

find_python() {
  for candidate in python3.12 python3.13 python3.11 python3.10 python3; do
    if python_ok "$candidate"; then command -v "$candidate"; return 0; fi
  done
  return 1
}

install_packages() {
  # install_packages "<apt packages>" "<dnf packages>" "<pacman packages>" "<brew packages>"
  if [ "$OS" = "Darwin" ]; then
    command -v brew >/dev/null 2>&1 || fail "Homebrew is needed to install $4. Install it from https://brew.sh and run this again."
    # shellcheck disable=SC2086
    brew install $4
  elif command -v apt-get >/dev/null 2>&1; then
    as_root apt-get update
    # shellcheck disable=SC2086
    as_root apt-get install -y $1
  elif command -v dnf >/dev/null 2>&1; then
    # shellcheck disable=SC2086
    as_root dnf install -y $2
  elif command -v pacman >/dev/null 2>&1; then
    # shellcheck disable=SC2086
    as_root pacman -S --noconfirm $3
  else
    fail "This system's package manager is not supported. Install $4 by hand and run this again."
  fi
}

say "[1/4] Checking this computer"
PY="$(find_python || true)"
if [ -z "$PY" ]; then
  need_internet "Python"
  say "Installing Python..."
  install_packages "python3 python3-venv python3-pip" "python3 python3-pip" "python python-pip" "python@3.12"
  PY="$(find_python || true)"
fi
[ -n "$PY" ] || fail "Python 3.10 or newer (with venv) is still missing. Install it from https://www.python.org/downloads/ and run this again."

if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v ffprobe >/dev/null 2>&1; then
  need_internet "FFmpeg"
  say "Installing FFmpeg..."
  install_packages "ffmpeg" "ffmpeg" "ffmpeg" "ffmpeg"
fi
command -v ffmpeg >/dev/null 2>&1 || fail "FFmpeg is still missing. Install it and run this again."

if ! command -v ollama >/dev/null 2>&1; then
  need_internet "Ollama"
  say "Installing Ollama..."
  if [ "$OS" = "Darwin" ]; then
    command -v brew >/dev/null 2>&1 || fail "Homebrew is needed to install Ollama. Install it from https://brew.sh and run this again."
    brew install ollama
  else
    command -v curl >/dev/null 2>&1 || install_packages "curl" "curl" "curl" "curl"
    curl -fsSL https://ollama.com/install.sh | sh
  fi
fi
command -v ollama >/dev/null 2>&1 || fail "Ollama is still missing. Install it from https://ollama.com/download and run this again."

"$PY" "$SETUP" prepare

say ""
say "[2/4] Ollama"
mkdir -p "$ROOT/AI/Logs" "$ROOT/AI/Models/Ollama" "$ROOT/AI/Temp"
ollama_ready() { curl -fsS --max-time 3 -o /dev/null "$OLLAMA_URL/api/tags" 2>/dev/null; }
if ollama_ready; then
  say "Ollama is already running at $OLLAMA_URL."
else
  OLLAMA_MODELS="$ROOT/AI/Models/Ollama" OLLAMA_HOST="127.0.0.1:11434" \
    nohup ollama serve >"$ROOT/AI/Logs/ollama-local.log" 2>&1 &
  echo $! >"$ROOT/AI/Temp/clipper-ollama-local.pid"
  for _ in $(seq 1 40); do
    ollama_ready && break
    sleep 0.5
  done
  ollama_ready || fail "Ollama did not answer at $OLLAMA_URL. See AI/Logs/ollama-local.log."
  say "Ollama is ready at $OLLAMA_URL."
fi

say ""
say "[3/4] AI model"
"$PY" "$SETUP" model || fail "The AI model is not ready. Read the lines above, then run this again."

say ""
say "[4/4] Dashboard"
HOST_TAG="$(hostname -s 2>/dev/null | tr -c 'A-Za-z0-9_\n-' '_' || true)"
HOST_TAG="${HOST_TAG:-machine}"
VENV="$ROOT/.venv-$HOST_TAG"
VENV_PY="$VENV/bin/python"
if [ ! -x "$VENV_PY" ]; then
  say "Creating this computer's Python environment..."
  "$PY" -m venv "$VENV"
fi
REQUIREMENTS="$ROOT/requirements-local.txt"
if command -v sha256sum >/dev/null 2>&1; then
  REQ_HASH="$(sha256sum "$REQUIREMENTS" | cut -d' ' -f1)"
else
  REQ_HASH="$(shasum -a 256 "$REQUIREMENTS" | cut -d' ' -f1)"
fi
MARKER="$VENV/.clipper-dependencies-installed"
if [ "$(cat "$MARKER" 2>/dev/null || true)" != "$REQ_HASH" ]; then
  need_internet "Python packages"
  say "Installing Python packages. This runs again only when they change."
  "$VENV_PY" -m pip install --upgrade pip >/dev/null
  "$VENV_PY" -m pip install -r "$REQUIREMENTS" || fail "Python package setup failed. Check the network connection and run this again."
  printf '%s' "$REQ_HASH" >"$MARKER"
fi

PORT="$(grep -E '^CLIPPER_DASHBOARD_PORT=' "$ROOT/.env" 2>/dev/null | head -n1 | cut -d= -f2 | tr -d '[:space:]' || true)"
PORT="${PORT:-8765}"
URL="http://127.0.0.1:$PORT"
if curl -fsS --max-time 3 "$URL/api/status" 2>/dev/null | grep -q 'risoca-clipper-dashboard'; then
  say "RiSoCa Clipper is already running at $URL"
else
  if curl -fsS --max-time 2 -o /dev/null "$URL" 2>/dev/null; then
    fail "Port $PORT is used by another program. It was not stopped. Close it yourself and run this again."
  fi
  export CLIPPER_LOCAL_STANDALONE=1
  say "RiSoCa Clipper is starting at $URL. Press Ctrl+C in this window to stop it."
  (
    for _ in $(seq 1 60); do
      if curl -fsS --max-time 1 -o /dev/null "$URL/api/status" 2>/dev/null; then
        if command -v open >/dev/null 2>&1; then open "$URL" >/dev/null 2>&1 || true
        elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$URL" >/dev/null 2>&1 || true
        fi
        exit 0
      fi
      sleep 0.5
    done
  ) &
  exec "$VENV_PY" -m shorts_generator.dashboard
fi
