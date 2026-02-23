#!/usr/bin/env bash
# Test the two standard questions and report performance.
# Usage: ./deploy/test_two_questions.sh [BASE_URL]
#   BASE_URL defaults to http://127.0.0.1:8000
#   For production: ./deploy/test_two_questions.sh https://quoteplan.ai

set -e
BASE_URL="${1:-http://127.0.0.1:${PORT:-8000}}"
BASE_URL="${BASE_URL%/}"

Q1="how to reimburse employee expense"
Q2="how to create PO from PO"

echo "Testing chatbot at: $BASE_URL"
echo ""

# Health
health=$(curl -s "$BASE_URL/api/health" || true)
if ! echo "$health" | grep -qE '"status".*"(ok|healthy)"'; then
  echo "FAIL: Health check failed: $health"
  exit 1
fi
echo "1. Health: OK"
echo ""

# Q1
echo "2. Q: $Q1"
start=$(date +%s.%N)
resp1=$(curl -s -X POST "$BASE_URL/api/chat" -H "Content-Type: application/json" -d "{\"question\":\"$Q1\"}" || true)
end=$(date +%s.%N)
elapsed1=$(echo "$end - $start" | bc 2>/dev/null || echo "?")
if echo "$resp1" | grep -q '"detail"'; then
  echo "   Response: $(echo "$resp1" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('detail','')[:120])" 2>/dev/null || echo "$resp1" | head -c 120)"
  echo "   (Run POST /api/ingest first if you see 'Collection not found'.)"
else
  len=$(echo "$resp1" | python3 -c "import sys,json; d=json.load(sys.stdin); print(len(d.get('answer','')))" 2>/dev/null || echo "0")
  echo "   Time: ${elapsed1}s | Answer length: ${len} chars"
  echo "   Preview: $(echo "$resp1" | python3 -c "import sys,json; d=json.load(sys.stdin); a=d.get('answer',''); print(a[:200].replace(chr(10),' '))" 2>/dev/null)"
  followups=$(echo "$resp1" | python3 -c "import sys,json; d=json.load(sys.stdin); f=d.get('suggested_follow_ups',[]); print(len(f))" 2>/dev/null || echo "0")
  video=$(echo "$resp1" | python3 -c "import sys,json; d=json.load(sys.stdin); v=d.get('related_video_link') or (d.get('related_videos') or [{}])[0].get('url') if d.get('related_videos') else None; print('yes' if v else 'no')" 2>/dev/null || echo "no")
  echo "   Related questions: $followups | Video link: $video"
fi
echo ""

# Q2
echo "3. Q: $Q2"
start=$(date +%s.%N)
resp2=$(curl -s -X POST "$BASE_URL/api/chat" -H "Content-Type: application/json" -d "{\"question\":\"$Q2\"}" || true)
end=$(date +%s.%N)
elapsed2=$(echo "$end - $start" | bc 2>/dev/null || echo "?")
if echo "$resp2" | grep -q '"detail"'; then
  echo "   Response: $(echo "$resp2" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('detail','')[:120])" 2>/dev/null || echo "$resp2" | head -c 120)"
else
  len=$(echo "$resp2" | python3 -c "import sys,json; d=json.load(sys.stdin); print(len(d.get('answer','')))" 2>/dev/null || echo "0")
  echo "   Time: ${elapsed2}s | Answer length: ${len} chars"
  echo "   Preview: $(echo "$resp2" | python3 -c "import sys,json; d=json.load(sys.stdin); a=d.get('answer',''); print(a[:200].replace(chr(10),' '))" 2>/dev/null)"
  followups=$(echo "$resp2" | python3 -c "import sys,json; d=json.load(sys.stdin); f=d.get('suggested_follow_ups',[]); print(len(f))" 2>/dev/null || echo "0")
  video=$(echo "$resp2" | python3 -c "import sys,json; d=json.load(sys.stdin); v=d.get('related_video_link') or ((d.get('related_videos') or [{}])[0].get('url') if d.get('related_videos') else None); print('yes' if v else 'no')" 2>/dev/null || echo "no")
  echo "   Related questions: $followups | Video link: $video"
fi
echo ""

echo "Done. Open in browser: $BASE_URL/  or  $BASE_URL/chatbot/"
echo "  - When the bot answers from the doc: you should see Related questions + video if available."
echo "  - When the bot does not answer (e.g. not in document): no Related questions, no video."
