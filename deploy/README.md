# Chatbot deployment (systemd)

Run the **backend + widget** on one VM. **No PHP.** Python (FastAPI) only. Use domain **quoteplan.ai** with SSL; the chatbot UI is at **https://quoteplan.ai/** (root) and **https://quoteplan.ai/chatbot/**.

## One-time setup (backend VM)

Replace `Quoteplan_live` with your actual project path if different (e.g. `Chatbot`).

### 1. Install and enable the service (start on boot)

```bash
sudo cp /home/QuoteplanAI/Quoteplan_live/deploy/chatbot.service /etc/systemd/system/
# Edit the service if your path is different: WorkingDirectory, Environment, ExecStart
sudo systemctl daemon-reload
sudo systemctl enable chatbot
sudo systemctl start chatbot
```

### 2. Allow restart without root password (optional)

```bash
sudo cp /home/QuoteplanAI/Quoteplan_live/deploy/99-chatbot-nopasswd.sudoers /etc/sudoers.d/99-chatbot-nopasswd
sudo chmod 440 /etc/sudoers.d/99-chatbot-nopasswd
```

### 3. Make restart script executable

```bash
chmod +x /home/QuoteplanAI/Quoteplan_live/deploy/restart_chatbot.sh
```

---

## Quoteplan.ai domain (SSL, no proxy to PHP)

- Use **nginx** config: `sudo cp /home/QuoteplanAI/Quoteplan_live/deploy/nginx-quoteplan.ai.conf /etc/nginx/sites-available/quoteplan-ai` then enable and `sudo nginx -t && sudo systemctl reload nginx`.
- Nginx proxies **all** traffic to this app at `http://127.0.0.1:8000` (180s timeouts to avoid unresponsive page / empty response).
- Then:
  - **Root:** **https://quoteplan.ai/** → same Eva AI chatbot UI (no PHP).
  - **Chatbot:** **https://quoteplan.ai/chatbot/** → same UI.
  - **API:** **https://quoteplan.ai/api/chat**, **/api/health**, **/api/feedback**

Your home **index.html** is not used when nginx proxies to 8000; the app serves the chatbot at `/` directly.

**To test on quoteplan.ai:** Run:
```bash
./deploy/test_chatbot.sh https://quoteplan.ai
./deploy/test_two_questions.sh https://quoteplan.ai
```
If health passes but chat returns "Collection not found", run **ingest once** (with the app running): `curl -X POST http://127.0.0.1:8000/api/ingest`. To have **https://quoteplan.ai/** use this app you must run **Quoteplan_live** on port **8000**. If you get **405 Method Not Allowed** on ingest or chat, the process on 8000 is not Quoteplan_live—stop it and start this app.

**Switch to Quoteplan_live on 8000 (fix 405 on /api/ingest and /api/chat):**
1. Stop the current app on 8000. If you see **gunicorn** on 8000, it's usually the old app:
   - `sudo systemctl stop quoteplan-chatbot`   (stops gunicorn from ~/chatbot)
   - Or if your service is named differently: `lsof -i :8000` then stop that service.
2. Start Quoteplan_live on 8000:
   - **Option A (foreground):** `cd ~/Quoteplan_live && ./run_production.sh`
   - **Option B (systemd, recommended):**  
     `sudo cp ~/Quoteplan_live/deploy/chatbot.service /etc/systemd/system/`  
     `sudo systemctl daemon-reload && sudo systemctl start chatbot`
3. Run ingest once:  
   `curl -X POST http://127.0.0.1:8000/api/ingest`  
   (You should see JSON like `{"status":"ok","chunks_indexed":...}`, not HTML 405.)
4. Test: open https://quoteplan.ai/ and send "hi" or a question.

---

## After server reboot

The chatbot service starts automatically. To restart after a code change:

```bash
cd /home/QuoteplanAI/Quoteplan_live
./deploy/restart_chatbot.sh
```

Or: `sudo systemctl restart chatbot`.

---

## If you see "Connection refused" or empty responses

1. Check that the service is running: `sudo systemctl status chatbot`
2. Start it: `sudo systemctl start chatbot`
3. Logs: `sudo journalctl -u chatbot -n 100 --no-pager`
4. This stack is **Python only (no PHP)**. The app runs at port 8000; Nginx proxies to it. No `config.php` or PHP proxy.

---

## 502 Bad Gateway (nginx/1.24.0)

A **502 Bad Gateway** means **Nginx is running** but **cannot reach the backend** on `127.0.0.1:8000`. Usually the app is not running or crashed.

### Quick checks (run on the server)

```bash
# 1) Is anything listening on port 8000?
ss -tlnp | grep 8000
# or:  lsof -i :8000

# 2) Is the chatbot systemd service running?
sudo systemctl status chatbot

# 3) If not running, start it and watch logs
sudo systemctl start chatbot
sudo journalctl -u chatbot -f -n 50

# 4) Test backend directly (bypass nginx)
curl -s http://127.0.0.1:8000/api/health
# Expect JSON like {"status":"ok"} — if you get "Connection refused", the app is not listening.
```

### Fixes

| Symptom | Fix |
|--------|-----|
| **Nothing on port 8000** | Start the app: `sudo systemctl start chatbot` or `cd ~/Quoteplan_live && ./run_production.sh` |
| **Service fails to start** | Check logs: `sudo journalctl -u chatbot -n 80 --no-pager`. Common causes: missing `.env`, wrong `OPENAI_API_KEY`, Qdrant/import errors, OOM. |
| **Old app on 8000** | Stop the process using 8000 (e.g. `sudo systemctl stop quoteplan-chatbot`), then start this app (see README "Switch to Quoteplan_live on 8000"). |
| **App starts then exits** | Run manually to see traceback: `cd /home/QuoteplanAI/Quoteplan_live && .venv/bin/python -m uvicorn python_server.main:app --host 0.0.0.0 --port 8000` (single worker). Check `.env` and `QDRANT_URL` if using workers. |

### Run the diagnostic script

From the project root:

```bash
./deploy/check_502.sh
```

This checks port 8000, service status, and `curl http://127.0.0.1:8000/api/health`.
