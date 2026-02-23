#!/usr/bin/env bash
# Stop whatever is on port 8000 and start Quoteplan_live so https://quoteplan.ai/ uses this app.
# Run from project root: ./deploy/switch_to_quoteplan_live.sh
# Then run ingest: curl -X POST http://127.0.0.1:8000/api/ingest

set -e
cd "$(dirname "$0")/.."

echo "=== Checking what is on port 8000 ==="
if ! command -v lsof &>/dev/null; then
  echo "lsof not found; trying ss..."
  ss -tlnp 2>/dev/null | grep :8000 || true
else
  lsof -i :8000 2>/dev/null || true
fi

echo ""
echo "=== Stopping existing app on 8000 ==="
# If systemd chatbot service exists and is the old app, stop it so we can run Quoteplan_live
if systemctl is-active --quiet chatbot 2>/dev/null; then
  echo "Stopping systemd service: chatbot"
  sudo systemctl stop chatbot || true
fi
# Kill any process still bound to 8000 (optional; uncomment if needed)
# PID=$(lsof -t -i :8000 2>/dev/null) && [ -n "$PID" ] && kill "$PID" 2>/dev/null && sleep 2 || true

echo ""
echo "=== Starting Quoteplan_live on port 8000 ==="
echo "Run in foreground: ./run_production.sh"
echo "Or with systemd (after installing our service): sudo systemctl start chatbot"
echo ""
echo "If you run ./run_production.sh in this terminal, it will use port 8000."
echo "In another terminal, run: curl -X POST http://127.0.0.1:8000/api/ingest"
echo ""
echo "To use systemd (starts on boot, runs in background):"
echo "  sudo cp /home/QuoteplanAI/Quoteplan_live/deploy/chatbot.service /etc/systemd/system/"
echo "  sudo systemctl daemon-reload"
echo "  sudo systemctl enable chatbot"
echo "  sudo systemctl start chatbot"
echo "  curl -X POST http://127.0.0.1:8000/api/ingest"
