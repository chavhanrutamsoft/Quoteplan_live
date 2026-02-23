# ServerUI – Live Chatbot Widget (Eva AI)

This folder contains the **chatbot widget UI** for QuotePlan. Served by the **Python FastAPI** backend only (no PHP).

## Python-only stack (recommended)

1. **Start the backend** (from project root):
   ```bash
   uvicorn python_server.main:app --host 0.0.0.0 --port 8000 --workers 4
   # or: ./run_production.sh (if it points to python_server.main)
   ```

2. **Widget URL:**  
   - **Same host:** `https://quoteplan.ai/` or `https://quoteplan.ai/chatbot/`  
   - **By IP:** `http://YOUR_VM_IP:8000/`

3. **API:** The widget uses same-origin `/api/chat`, `/api/health`, `/api/feedback`, `/api/live_qa` (set in `index.html`). No PHP proxy.

## Files

| File | Purpose |
|------|--------|
| `index.html` | Entry when served by FastAPI (no PHP). |
| `chatbot-script.js` | Widget logic (messages, typing, request_id, localStorage history). |
| `chatbot-style.css` | Widget styles. |

**PHP files (removed from stack; safe to delete):**  
`index.php`, `config.php`, `chatbot-proxy.php`, `chatbot-health.php`, `feedback-proxy.php`, `live-qa-track.php` — all replaced by Python endpoints.

## Backend API (FastAPI – python_server.main)

- **GET /health**, **GET /api/health** – Health check.
- **GET /config** – Domain/env config for UI.
- **POST /api/chat** (or **POST /chat_sync**) – Chat (non-streaming). Body: `{ "question" or "message": "...", "previous_user_question": "...", "previous_bot_answer": "..." }`. Response: `{ "success": true, "answer": "...", "sources": [...], "related_video_link": "..." }`.
- **GET /chat_stream** – SSE streaming (optional).
- **POST /api/feedback** – Body: `{ "stars": 1–5, "session_id": "..." }`.
- **GET/POST /api/live_qa** – Live Q&A log (replaces live-qa-track.php).
