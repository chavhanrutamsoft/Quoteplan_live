#!/usr/bin/env bash
# Run this on the VM (172.169.233.215) to start the chatbot backend if it's not running.
# Connection refused = backend not running. Use this script or: sudo systemctl start chatbot

set -e
cd "$(dirname "$0")/.."

echo "Checking if chatbot backend is already running on port 8000..."
if command -v ss >/dev/null 2>&1; then
  if ss -tlnp 2>/dev/null | grep -q ':8000 '; then
    echo "Port 8000 is in use. Backend may already be running."
    echo "Health check: curl -s http://127.0.0.1:8000/api/health"
    exit 0
  fi
elif command -v netstat >/dev/null 2>&1; then
  if netstat -tlnp 2>/dev/null | grep -q ':8000 '; then
    echo "Port 8000 is in use. Backend may already be running."
    exit 0
  fi
fi

if systemctl is-active --quiet chatbot 2>/dev/null; then
  echo "Systemd service 'chatbot' is running."
  exit 0
fi

echo "Starting backend with run_production.sh (listens on 0.0.0.0:8000)..."
exec ./run_production.sh
