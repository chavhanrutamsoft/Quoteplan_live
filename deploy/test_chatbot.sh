#!/usr/bin/env bash
# Quick test: backend + chatbot UI + chat API.
# Usage: ./deploy/test_chatbot.sh [BASE_URL]
#   BASE_URL defaults to http://127.0.0.1:8000 (or set PORT=8001 for local on 8001)
#   For quoteplan.ai: ./deploy/test_chatbot.sh https://quoteplan.ai

set -e
BASE_URL="${1:-http://127.0.0.1:${PORT:-8000}}"
BASE_URL="${BASE_URL%/}"

echo "Testing chatbot at: $BASE_URL"
echo ""

echo "1. Health..."
health=$(curl -s "$BASE_URL/api/health" || true)
if echo "$health" | grep -qE '"status".*"(ok|healthy)"'; then
  echo "   OK: $health"
else
  echo "   FAIL: $health"
  exit 1
fi

echo "2. Chatbot page (GET /chatbot/)..."
code=$(curl -s -o /dev/null -w "%{http_code}" "$BASE_URL/chatbot/" || echo "000")
if [ "$code" = "200" ]; then
  echo "   OK: HTTP $code"
else
  echo "   FAIL: HTTP $code"
  exit 1
fi

echo "3. Chat API (POST /api/chat with question)..."
chat=$(curl -s -X POST "$BASE_URL/api/chat" -H "Content-Type: application/json" -d '{"question":"hello"}' || true)
if echo "$chat" | grep -q '"answer"'; then
  answer=$(echo "$chat" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('answer','')[:80])" 2>/dev/null || echo "$chat" | head -c 80)
  echo "   OK: answer = ${answer}..."
else
  echo "   FAIL: $chat"
  exit 1
fi

echo ""
echo "All checks passed. Chatbot is working."
echo "Open in browser: $BASE_URL/chatbot/"
