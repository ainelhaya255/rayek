#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8080}"

echo "Starting Rayek (رايق) on http://${HOST}:${PORT}"
echo "Open on phone (same Wi-Fi): http://<YOUR_IP>:${PORT}"
exec python3 -m uvicorn app.main:app --host "$HOST" --port "$PORT"
