#!/usr/bin/env bash
# Run the RAG Chatbot in production on the VM.
# Usage: ./run_production.sh   or   bash run_production.sh

set -e
cd "$(dirname "$0")"

PORT="${PORT:-8000}"
VENV="${VENV:-.venv}"

if [[ ! -d "$VENV" ]]; then
  echo "Virtual env not found at $VENV. Create it with: python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt"
  exit 1
fi

if [[ ! -f .env ]]; then
  echo "Warning: .env not found. Copy .env.example to .env and set OPENAI_API_KEY."
fi

echo "Starting chatbot on 0.0.0.0:${PORT} (production) with 4 workers"
echo "Ensure QDRANT_URL is set in .env when using multiple workers (e.g. http://localhost:6333)"
# Python only (no PHP). Use python_server.main for request_id, timeouts, /config, SSE.
# Use python -m uvicorn so it works even if venv was moved (e.g. from Chatbot to Quoteplan_live)
exec "$VENV/bin/python" -m uvicorn python_server.main:app --host 0.0.0.0 --port "$PORT" --workers 4
