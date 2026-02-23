#!/usr/bin/env bash
# Apply ServerUI changes and test quoteplan.ai
# Usage: from Quoteplan_live:  bash deploy/apply_and_test_live.sh
# Optional: LIVE_DIR=/var/www/quoteplan bash deploy/apply_and_test_live.sh  (copy files there and test)

set -e
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
LIVE_DIR="${LIVE_DIR:-$ROOT}"
BASE_URL="${BASE_URL:-https://quoteplan.ai}"

echo "=== Apply ServerUI to live ==="
echo "Source: $ROOT/ServerUI"
echo "Target: $LIVE_DIR/ServerUI (if different)"
echo ""

if [[ "$LIVE_DIR" != "$ROOT" ]]; then
  mkdir -p "$LIVE_DIR/ServerUI"
  cp -v "$ROOT/ServerUI/chatbot-script.js" "$LIVE_DIR/ServerUI/"
  cp -v "$ROOT/ServerUI/index.html" "$LIVE_DIR/ServerUI/"
  cp -v "$ROOT/ServerUI/chatbot-style.css" "$LIVE_DIR/ServerUI/" 2>/dev/null || true
  echo "Copied. Restart chatbot service if it serves from $LIVE_DIR (e.g. sudo systemctl restart chatbot)."
else
  echo "Serving from repo – no copy needed. Ensure uvicorn is running from $ROOT."
fi

echo ""
echo "=== Testing $BASE_URL ==="
echo ""

# Health
echo "1. Health check..."
code=$(curl -s -o /dev/null -w "%{http_code}" "$BASE_URL/api/health" --max-time 10)
if [[ "$code" == "200" ]]; then
  echo "   OK (HTTP $code)"
else
  echo "   FAIL (HTTP $code). Is the site up?"
  exit 1
fi

# Chat with 5 questions
questions=(
  "tracking PO delivery based on vendor confirmation"
  "lead duplicate rule"
  "how to check billable and non billable hrs of all projects"
  "Method 2: Create DC using Create DC for Multiple Task menu"
  "how to reimburse employee expense"
)

for i in "${!questions[@]}"; do
  q="${questions[$i]}"
  echo ""
  echo "2.$((i+1)) Chat: ${q:0:45}..."
  # Build JSON: {"message": "..."} with escaped quotes
  escaped_q="${q//\\/\\\\}"; escaped_q="${escaped_q//\"/\\\"}"
  code=$(curl -s -o /tmp/chat_out.json -w "%{http_code}" -X POST "$BASE_URL/api/chat" \
    -H "Content-Type: application/json" \
    -d "{\"message\": \"$escaped_q\"}" \
    --max-time 120)
  if [[ "$code" == "200" ]]; then
    len=$(python3 -c "import json; d=open('/tmp/chat_out.json').read(); print(len(json.loads(d).get('answer','')))" 2>/dev/null || echo "?")
    echo "   OK HTTP $code, answer length: $len chars"
  else
    echo "   FAIL HTTP $code. Body: $(head -c 150 /tmp/chat_out.json)"
  fi
done

echo ""
echo "=== Done. Open $BASE_URL in browser to test the chatbot UI. ==="
