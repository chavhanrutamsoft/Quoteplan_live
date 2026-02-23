"""
Production FastAPI app: no PHP. Replaces ServerUI PHP proxies.
- GET /health, GET /api/health
- GET /config
- POST /chat_sync, POST /api/chat (with timeout, semaphore, disconnect)
- GET /chat_stream (SSE)
- POST /api/feedback
- Optional GET/POST /api/live_qa
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from pathlib import Path

from fastapi import FastAPI, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware

# Backend RAG and config (same as backend.main)
from backend import rag
from backend.config import get_settings as get_backend_settings
from backend import ingest

from python_server.settings import get_settings as get_server_settings
from python_server.logging_config import (
    request_id_ctx,
    setup_logging,
    get_request_id,
)

setup_logging()
logger = logging.getLogger(__name__)

app = FastAPI(title="QuotePlan Chatbot API (Python, no PHP)")

# Concurrency and timeout from server settings
_server_settings = get_server_settings()
_CHAT_SEMAPHORE = asyncio.Semaphore(_server_settings.chat_concurrency_limit)
_CHAT_TIMEOUT = _server_settings.chat_request_timeout_seconds


# ---------- Request ID middleware ----------
class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = request_id_ctx.set(rid)
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = rid
            return response
        finally:
            request_id_ctx.reset(token)


# ---------- Optional IP allowlist ----------
def _check_ip_allowlist(request: Request) -> bool:
    allowlist = (get_server_settings().ip_allowlist or "").strip()
    if not allowlist:
        return True
    client = request.client
    if not client:
        return False
    ip = client.host
    return ip in [a.strip() for a in allowlist.split(",") if a.strip()]


# ---------- CORS ----------
def _cors_origins_list() -> list[str]:
    raw = (get_server_settings().cors_origins or "").strip()
    if not raw:
        return ["https://quoteplan.ai", "https://www.quoteplan.ai"]
    if raw == "*":
        return ["*"]
    return [o.strip() for o in raw.split(",") if o.strip()]


app.add_middleware(RequestIdMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins_list(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------- Pydantic models (match backend + widget) ----------
class ChatRequest(BaseModel):
    message: str | None = None
    question: str | None = None
    previous_user_question: str | None = None
    previous_bot_answer: str | None = None
    username_chatbot: str | None = None
    model_config = {"extra": "ignore"}


class FeedbackRequest(BaseModel):
    stars: int
    session_id: str | None = None


class SourcePassage(BaseModel):
    section_path: str
    text: str
    score: float | None = None


class RelatedVideo(BaseModel):
    title: str
    url: str


class ChatResponse(BaseModel):
    answer: str
    sources: list[SourcePassage] = []
    related_videos: list[RelatedVideo] = []
    related_video_link: str | None = None
    suggested_follow_ups: list[str] = []
    success: bool = True


# Greetings (same as backend)
_GREETINGS = frozenset({
    "hi", "hello", "hey", "howdy", "hi there", "hello there",
    "good morning", "good afternoon", "good evening",
    "morning", "afternoon", "evening", "greetings",
})


def _is_greeting(message: str) -> bool:
    normalized = message.lower().strip()
    return normalized in _GREETINGS or normalized.rstrip("!?.") in _GREETINGS


def _greeting_reply(username: str | None = None) -> str:
    name = (username or "").strip()
    if not name or name.lower() in ("username_chatbot", "guest", "guest-user"):
        return "Hi, How can I help you today?"
    return f"Hi {name}, How can I help you today?"


def _error_detail(message: str) -> str:
    if (get_server_settings().environment or "").strip().lower() == "production":
        return "An error occurred. Please try again or contact support."
    return message


# ---------- Paths ----------
_BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = _BACKEND_DIR
SERVER_UI_DIR = PROJECT_ROOT / "ServerUI"
FRONTEND_DIR = PROJECT_ROOT / "frontend"


def _server_ui_path(name: str) -> Path:
    return SERVER_UI_DIR / name


# ---------- Routes ----------

@app.get("/health")
@app.get("/api/health")
def health():
    """Health check: API up."""
    return {"status": "ok", "service": "rag-chatbot"}


@app.get("/config")
def config():
    """Domain/env config for UI (replaces config.php)."""
    s = get_server_settings()
    return {"domain": s.domain, "environment": s.environment}


@app.post("/chat_sync", response_model=ChatResponse)
@app.post("/api/chat", response_model=ChatResponse)
async def chat_sync(body: ChatRequest, request: Request):
    """Non-streaming chat. Timeout + semaphore + disconnect check."""
    if not _check_ip_allowlist(request):
        raise HTTPException(status_code=403, detail="Forbidden")
    message = ((body.message or body.question) or "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="message or question is required")

    if _is_greeting(message):
        return ChatResponse(answer=_greeting_reply(body.username_chatbot))

    async def _run_rag():
        return await rag.chat_with_rag(
            message,
            previous_user_question=body.previous_user_question,
            previous_bot_answer=body.previous_bot_answer,
        )

    try:
        async with _CHAT_SEMAPHORE:
            # Hard timeout so server never hangs
            task = asyncio.create_task(_run_rag())
            try:
                result = await asyncio.wait_for(task, timeout=_CHAT_TIMEOUT)
            except asyncio.TimeoutError:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                logger.warning("chat_sync timeout request_id=%s", get_request_id())
                raise HTTPException(
                    status_code=504,
                    detail="The request took too long. Please try again or rephrase.",
                )
            except asyncio.CancelledError:
                # Client disconnected
                logger.info("chat_sync cancelled (client disconnect) request_id=%s", get_request_id())
                raise HTTPException(status_code=499, detail="Client closed request")

        answer = (result.get("answer") or "").strip()
        if not answer:
            answer = "I couldn't find an answer for that. Please try rephrasing or ask something else—I'm here to help."
        sources = result.get("sources") or []
        related_videos = result.get("related_videos") or []
        related_link = (related_videos[0].get("url")) if related_videos else None
        suggested_follow_ups = result.get("suggested_follow_ups") or []
        return ChatResponse(
            answer=answer,
            sources=[SourcePassage(**s) for s in sources],
            related_videos=[RelatedVideo(**v) for v in related_videos],
            related_video_link=related_link,
            suggested_follow_ups=suggested_follow_ups,
        )
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=_error_detail(str(e)))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=_error_detail(str(e)))
    except Exception as e:
        logger.exception("chat_sync failed request_id=%s", get_request_id())
        raise HTTPException(status_code=500, detail=_error_detail(str(e)))


@app.get("/chat_stream")
async def chat_stream(request: Request):
    """SSE streaming: query param 'message' or 'question'. Streams answer in chunks."""
    if not _check_ip_allowlist(request):
        raise HTTPException(status_code=403, detail="Forbidden")
    message = (request.query_params.get("message") or request.query_params.get("question") or "").strip()
    username_chatbot = (request.query_params.get("username_chatbot") or "").strip() or None
    if not message:
        raise HTTPException(status_code=400, detail="message or question required")

    async def generate():
        try:
            if _is_greeting(message):
                text = _greeting_reply(username_chatbot)
            else:
                async with _CHAT_SEMAPHORE:
                    result = await asyncio.wait_for(
                        rag.chat_with_rag(message),
                        timeout=_CHAT_TIMEOUT,
                    )
                text = (result.get("answer") or "").strip() or "I couldn't find an answer for that."
            # Stream in chunks so UI can show typing
            chunk_size = 3
            for i in range(0, len(text), chunk_size):
                chunk = text[i : i + chunk_size]
                yield f"data: {json.dumps({'token': chunk})}\n\n"
            yield f"data: {json.dumps({'done': True})}\n\n"
        except asyncio.TimeoutError:
            yield f"data: {json.dumps({'error': 'Request timed out.'})}\n\n"
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.exception("chat_stream failed")
            yield f"data: {json.dumps({'error': _error_detail(str(e))})}\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/feedback")
def feedback(body: FeedbackRequest):
    """Feedback (stars)."""
    if not isinstance(body.stars, int) or body.stars < 1 or body.stars > 5:
        raise HTTPException(status_code=400, detail="stars must be 1-5")
    logger.info("feedback stars=%s session_id=%s request_id=%s", body.stars, body.session_id or "", get_request_id())
    return {"status": "ok"}


# ---------- Live Q&A (replaces live-qa-track.php) ----------
LIVE_QA_LOG = get_server_settings().live_qa_log_path or str(SERVER_UI_DIR / "live_qa_log.json")
MAX_LIVE_QA_ENTRIES = 5000


def _normalize_qa_entry(e: dict) -> dict | None:
    question = (e.get("question") or "").strip()
    if not question:
        return None
    from datetime import datetime
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    date = datetime.now().strftime("%Y-%m-%d")
    return {
        "question": question,
        "answer": str(e.get("answer", "")),
        "retrieved_chunks": int(e.get("retrieved_chunks", 0)),
        "is_answered": bool(e.get("is_answered", True)),
        "timestamp": e.get("timestamp") or now,
        "date": e.get("date") or date,
        "server_timestamp": now,
        "session_id": str(e.get("session_id", "")),
        "domain_chatbot": str(e.get("domain_chatbot", "domain_chatbot")),
        "username_chatbot": str(e.get("username_chatbot", "username_chatbot")),
    }


@app.get("/api/live_qa")
def live_qa_get():
    """GET live Q&A log (optional)."""
    path = Path(LIVE_QA_LOG)
    if not path.is_file():
        return JSONResponse(content={"success": True, "data": []})
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return JSONResponse(content={"success": True, "data": data if isinstance(data, list) else []})
    except Exception:
        return JSONResponse(content={"success": True, "data": []})


@app.post("/api/live_qa")
async def live_qa_post(request: Request):
    """POST one or more Q&A entries (optional, replaces live-qa-track.php)."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    if isinstance(body, dict) and body.get("question"):
        entries = [body]
    elif isinstance(body, dict) and isinstance(body.get("data"), list):
        entries = body["data"]
    elif isinstance(body, list) and body and isinstance(body[0], dict):
        entries = body
    else:
        raise HTTPException(status_code=400, detail='Send JSON with "question" and "answer", or "data" array')
    to_append = []
    for e in entries:
        n = _normalize_qa_entry(e) if isinstance(e, dict) else None
        if n:
            to_append.append(n)
    if not to_append:
        raise HTTPException(status_code=400, detail="No valid entries (question required)")
    path = Path(LIVE_QA_LOG)
    existing = []
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(existing, list):
                existing = []
        except Exception:
            existing = []
    existing = (existing + to_append)[-MAX_LIVE_QA_ENTRIES:]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as e:
        logger.warning("live_qa write failed: %s", e)
        raise HTTPException(status_code=500, detail="Failed to write log")
    return JSONResponse(content={"success": True, "message": "Live Q&A tracked", "added": len(to_append), "total": len(existing)})


# ---------- Static UI (same as backend.main) ----------
@app.get("/")
def serve_index():
    path = _server_ui_path("index.html")
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Chatbot UI not found")
    r = FileResponse(path, media_type="text/html")
    r.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return r


@app.get("/chatbot")
@app.get("/chatbot/")
def serve_chatbot_index():
    path = _server_ui_path("index.html")
    if not path.is_file():
        raise HTTPException(status_code=404)
    r = FileResponse(path, media_type="text/html")
    r.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return r


@app.get("/chatbot-style.css")
def serve_css():
    path = _server_ui_path("chatbot-style.css")
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="text/css")


@app.get("/chatbot-script.js")
def serve_js():
    path = _server_ui_path("chatbot-script.js")
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="application/javascript")


@app.get("/favicon.ico")
def serve_favicon():
    path = _server_ui_path("favicon.ico") or (FRONTEND_DIR / "favicon.ico")
    if path and Path(path).is_file():
        return FileResponse(path, media_type="image/x-icon")
    return Response(status_code=204)


if SERVER_UI_DIR.is_dir():
    app.mount("/chatbot/", StaticFiles(directory=str(SERVER_UI_DIR), html=True), name="chatbot")

# Ingest (optional, for admin)
@app.post("/api/ingest")
def api_ingest():
    try:
        result = ingest.run_ingest()
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=_error_detail(str(e)))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=_error_detail(str(e)))
    except Exception as e:
        logger.exception("ingest failed")
        raise HTTPException(status_code=500, detail=_error_detail(str(e)))


# ---------- Global exception handler ----------
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    if isinstance(exc, HTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers={"X-Request-ID": get_request_id()},
        )
    logger.exception("Unhandled exception request_id=%s", get_request_id())
    return JSONResponse(
        status_code=500,
        content={"detail": _error_detail("An error occurred. Please try again.")},
        headers={"X-Request-ID": get_request_id()},
    )
