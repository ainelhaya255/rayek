#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8080}"

# PWA installability: Chrome needs PNG icons; generate them if missing
if [ ! -f static/icon-512.png ]; then python3 scripts/generate_icons.py || true; fi

echo "Starting Rayek (رايق) on http://${HOST}:${PORT}"
echo "Open on phone (same Wi-Fi): http://<YOUR_IP>:${PORT}"
exec python3 -m uvicorn app.main:app --host "$HOST" --port "$PORT"
