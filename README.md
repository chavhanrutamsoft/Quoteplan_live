# RAG Chatbot

Chatbot backed by your Word document: FastAPI + Qdrant + OpenAI. Frontend is HTML/CSS/JS.

## Setup

1. Copy `.env.example` to `.env` and set your OpenAI API key:
   ```bash
   cp .env.example .env
   # Edit .env and set OPENAI_API_KEY=sk-your-key
   ```

2. Create a virtual environment and install dependencies (from project root):
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r backend/requirements.txt
   ```

3. Place your Word document at `final_Doc (2).docx` in the project root (or set `DOC_PATH` in `.env`).

4. **Document authoring (recommended for best chatbot behaviour):**
   - **Named links:** In the Word document, use descriptive link text instead of raw URLs. For each hyperlink (e.g. video), set the "Text to display" to a name (e.g. "How to create BOM" or "Watch: Create BOM tutorial"). The chatbot will show this name; if the link shows a raw URL, it will be replaced with a section-based name or "Related video".
   - **Videos per section:** Add each video link **at the end of the section it applies to**, not in a single "Videos" section at the end. For example: at the end of "How to create BOM" add the BOM video link; at the end of "How to run reports" add the reports video link. That way the chatbot shows the relevant video for each answer.

5. **Optional – section-specific video links (legacy):** Video links are normally taken from hyperlinks inside the Word document (see step 4). Alternatively you can use a JSON file mapping section titles to video URLs and set `SECTION_VIDEOS_PATH` in `.env`; the optional `RELATED_VIDEO_URL` is a fallback when no section video is found.

## Run

1. Start the API (from project root):
   ```bash
   .venv/bin/uvicorn backend.main:app --reload
   ```

2. Index the document once:
   ```bash
   curl -X POST http://localhost:8000/api/ingest
   ```

3. Open http://localhost:8000 in your browser and ask questions.

## Production (VM / live)

Production runs with **4 workers** for concurrent requests. The local Qdrant data folder can only be opened by one process, so you must run a **Qdrant server** and set `QDRANT_URL` in `.env` (e.g. `QDRANT_URL=http://localhost:6333`). Example with Docker:
```bash
docker run -d -p 6333:6333 -v qdrant_storage:/qdrant/storage qdrant/qdrant
```
Then run ingest once so the server has the collection: `curl -X POST http://localhost:8000/api/ingest`.

To keep the app running on your VM and survive reboots:

**Option A – Run in foreground (e.g. in `screen` or `tmux`):**
```bash
./run_production.sh
```
Listens on `0.0.0.0:8000` so it’s reachable from the network. Set `PORT=8080` to use another port.

**Option B – Run as a systemd service (recommended):**
```bash
sudo cp deploy/chatbot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable chatbot   # start on boot
sudo systemctl start chatbot
```
Then: `sudo systemctl status chatbot`, `sudo journalctl -u chatbot -f` for logs.  
If your Linux user is not `QuoteplanAI`, edit the `User=` and `Group=` lines in the service file (and paths if the project lives elsewhere).

## Endpoints

- `GET /` – Chat UI
- `POST /api/ingest` – Index the Word doc into Qdrant (run once or after doc changes)
- `POST /api/chat` – Body: `{"message": "your question"}` → `{"answer": "..."}`
