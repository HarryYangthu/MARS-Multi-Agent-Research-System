#!/usr/bin/env bash
# One-command start for a source checkout (macOS / Linux).
#   ./start.sh            install on first run, then start the workbench and open the browser
#   MARS_APP_PORT=9000 ./start.sh
# First run creates .venv, installs mars-core and mars-app, and copies the example model config to local/models.yaml.
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$PWD"
PORT="${MARS_APP_PORT:-8775}"

open_browser() {
  if command -v open >/dev/null 2>&1; then open "$1"
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$1" >/dev/null 2>&1 || true
  else echo "Open $1 in your browser."; fi
}

PY=""
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then PY="$c"; break; fi
done
[ -n "$PY" ] || { echo "Python 3.11 or newer is required."; exit 1; }
command -v git >/dev/null 2>&1 || { echo "Git is required."; exit 1; }

# A different checkout may already be running on the default port.
URL="http://127.0.0.1:$PORT"
while health=$(curl -s -m 2 "$URL/api/health" 2>/dev/null); do
  if "$PY" -c 'import json, pathlib, sys
root = json.load(sys.stdin).get("core_root")
sys.exit(0 if root and pathlib.Path(root).resolve() == pathlib.Path(sys.argv[1]).resolve() else 1)' \
    "${MARS_CORE_ROOT:-$ROOT/mars-core}" <<<"$health" 2>/dev/null; then
    echo "MARS is already running at $URL"
    open_browser "$URL"; exit 0
  fi
  if [ -n "${MARS_APP_PORT:-}" ] || [ "$PORT" -ge 8785 ]; then
    echo "Port $PORT is busy. Choose a different MARS_APP_PORT."; exit 1
  fi
  PORT=$((PORT + 1))
  URL="http://127.0.0.1:$PORT"
done

if [ ! -x .venv/bin/python ]; then
  echo "First run: creating .venv with $($PY --version)"
  "$PY" -m venv .venv
fi
if ! .venv/bin/python -c 'import mars, mars_app, uvicorn' 2>/dev/null; then
  echo "Installing MARS (a few minutes on first run)"
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -e ./mars-core -e ./mars-app
fi
LOCAL_DIR="$ROOT/local"
if [ ! -d "$LOCAL_DIR" ] && [ -f ../local/models.example.yaml ] && [ -f ../local/machine.example.yaml ]; then
  LOCAL_DIR="$(cd ../local && pwd -P)"
fi
mkdir -p "$LOCAL_DIR"
if [ ! -f "$LOCAL_DIR/models.yaml" ] && [ -z "${MARS_MODELS_CONFIG:-}" ]; then
  cp mars-core/configs/models.example.yaml "$LOCAL_DIR/models.yaml"
  echo "Created $LOCAL_DIR/models.yaml. Fill in your models on the Model connection page."
fi
export MARS_MODELS_CONFIG="${MARS_MODELS_CONFIG:-$LOCAL_DIR/models.yaml}"
export MARS_APP_DATA="${MARS_APP_DATA:-$LOCAL_DIR/app-data}"

echo "Starting MARS at $URL  (Ctrl+C to stop)"
( for _ in $(seq 1 60); do sleep 1; if curl -s -m 2 -o /dev/null "$URL/api/health" 2>/dev/null; then open_browser "$URL"; break; fi; done ) &
exec .venv/bin/python -m uvicorn mars_app.main:app --app-dir mars-app/server --host 127.0.0.1 --port "$PORT"
