#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

PORT="${Z1_MONITOR_PORT:-8421}"
echo "Stopping any running Z1 Monitor server on port ${PORT}..."
if command -v lsof >/dev/null 2>&1; then
  PIDS="$(lsof -tiTCP:"$PORT" -sTCP:LISTEN 2>/dev/null || true)"
  if [[ -n "$PIDS" ]]; then
    kill $PIDS 2>/dev/null || true
    sleep 1
  fi
elif command -v fuser >/dev/null 2>&1; then
  fuser -k "${PORT}/tcp" 2>/dev/null || true
  sleep 1
fi

PY="${PYTHON:-python3}"
if [[ -x ".venv/bin/python" ]]; then
  PY=".venv/bin/python"
fi

echo "Starting Z1 Monitor on LAN (0.0.0.0:${PORT}, auto-reload enabled)..."
exec "$PY" run.py --host 0.0.0.0 --port "$PORT" --reload --no-browser "$@"
