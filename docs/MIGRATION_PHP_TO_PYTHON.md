# PHP to Python Migration Plan – QuotePlan Chatbot

## 1) Findings: Why the current stack hangs/freezes (ranked)

| Rank | Cause | Explanation |
|------|--------|-------------|
| 1 | **PHP proxy buffers full response** | `chatbot-proxy.php` uses `curl` with `CURLOPT_RETURNTRANSFER` and no streaming. The entire LLM response is buffered in PHP memory and only then sent to the browser. Long RAG answers (e.g. reimbursement steps) keep the connection open with no data until the backend finishes, so the browser can show "waiting" or become unresponsive. |
| 2 | **No client disconnect propagation** | If the user closes the tab or navigates away, the PHP script keeps running and the backend keeps processing. PHP does not receive a clear "client disconnected" signal to cancel upstream work, so workers stay busy and can exhaust the pool. |
| 3 | **Missing or inconsistent timeouts** | PHP uses 180s request timeout and 20s connect timeout; frontend uses 180s fetch + 95s body read. Backend `openai_timeout_seconds` is 170s. Any hop without a hard timeout can block indefinitely (e.g. DNS, proxy, LLM). |
| 4 | **Large payloads (previous_bot_answer)** | Sending the full previous answer (or very long context) in every request increases payload size and parsing time; the frontend already truncates to 1200 chars, but the proxy still forwards and waits for the full backend response, amplifying latency. |
| 5 | **Worker exhaustion / blocking I/O** | PHP-FPM workers block on `curl_exec()` for the duration of the backend call. With limited workers, a few slow RAG requests can exhaust the pool; new requests then queue or time out, appearing as "server freeze". |
| 6 | **No concurrency limit at proxy** | The PHP proxy does not limit concurrent chat requests. A burst of users can overload both PHP and the backend. |
| 7 | **No circuit breaker** | Retries (e.g. on 502/503) can pile up when the backend is down, prolonging failure and making the UI feel stuck. |

---

## 2) PHP removal checklist

| PHP file | Purpose | Replaced in Python | Removal action |
|----------|---------|--------------------|----------------|
| `ServerUI/chatbot-proxy.php` | Proxy POST to backend `/api/chat`; timeouts, retries | FastAPI `POST /api/chat` (or `/chat_sync`) direct | **Delete** |
| `ServerUI/config.php` | Backend URL, timeouts | `python_server/settings.py` + env | **Delete** |
| `ServerUI/index.php` | HTML + inject api_url/health_url from script path | `ServerUI/index.html` (already sets `/api/...`) | **Delete** (use index.html) |
| `ServerUI/chatbot-health.php` | Proxy GET to backend `/api/health` | FastAPI `GET /api/health` direct | **Delete** |
| `ServerUI/feedback-proxy.php` | Proxy POST to `/api/feedback` | FastAPI `POST /api/feedback` direct | **Delete** |
| `ServerUI/live-qa-track.php` | GET/POST Q&A log (file `live_qa_log.json`) | FastAPI `GET/POST /api/live_qa` (optional) | **Delete** after implementing `/api/live_qa` or keep file for archive |

**Config / server**

| Item | Action |
|------|--------|
| Nginx: any `fastcgi_pass` to php-fpm, `location ~ \.php$` | **Remove** (replace with proxy_pass to FastAPI) |
| Apache: `AddHandler`/`AddType` for PHP, php-fpm | **Remove** if present |
| php-fpm service | **Disable and stop**: `sudo systemctl disable php*-fpm && sudo systemctl stop php*-fpm` |
| References in HTML/JS to `.php` | **Update** so all fetch URLs point to `/api/...` (Python) |
| `deploy/README.md` mention of `config.php` | **Update** to point to env / settings |

**Optional: delete PHP files after Python is live**

```bash
cd /home/QuoteplanAI/Quoteplan_live/ServerUI
rm -f chatbot-proxy.php config.php index.php chatbot-health.php feedback-proxy.php live-qa-track.php
```

---

## 3) New Python-only architecture summary

- **Single FastAPI app** (e.g. `python_server.main:app` or existing `backend.main:app` enhanced):
  - **GET /health** and **GET /api/health**: health check.
  - **GET /config**: returns domain/env config for UI (e.g. `{"domain":"quoteplan.ai"}`).
  - **POST /chat_sync** (or **POST /api/chat**): non-streaming chat; same as current RAG.
  - **GET /chat_stream**: SSE streaming (optional); stream tokens/chunks so UI can show typing.
  - **POST /api/feedback**: feedback (stars).
  - **POST /api/live_qa** (optional): replaces `live-qa-track.php` for Q&A logging.
- **Middleware**: `X-Request-ID` (from header or generated), structured logs with `request_id`, CORS restricted to quoteplan.ai (or config list).
- **Protections**: per-request and per-hop timeouts, request cancellation on client disconnect, concurrency limit (e.g. semaphore), bounded retries with jitter, optional circuit breaker, payload size limits.
- **Static UI**: Nginx serves `ServerUI` (or FastAPI serves it). All browser requests go to same origin; no PHP.

---

## 4) Verification checklist (no hangs)

- [ ] No `.php` in Nginx/Apache config; no php-fpm process.
- [ ] `curl -s -o /dev/null -w "%{http_code}" https://quoteplan.ai/api/health` returns 200.
- [ ] Chat from UI completes or shows timeout/error within configured time (e.g. 120s); no infinite spinner.
- [ ] Closing the tab during a request stops streaming/cancel on server (check logs for request_id and "disconnect" or "cancelled").
- [ ] Under load, server returns 429 when over concurrency limit (if implemented).
- [ ] Logs include `request_id` and `X-Request-ID` in response headers for every request.
