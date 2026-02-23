"""FastAPI app: CORS, /api/ingest, /api/chat, /api/feedback, static frontend."""

import asyncio
import logging
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend import ingest
from backend import rag
from backend.config import get_settings

logger = logging.getLogger(__name__)

app = FastAPI(title="RAG Chatbot API")

# Limit concurrent /api/chat requests so multiple tabs or rapid questions don't overload
# RAG + OpenAI. Higher limit reduces "stuck" when several slow queries run.
_CHAT_SEMAPHORE = asyncio.Semaphore(4)


def _cors_origins_list() -> list[str]:
    raw = (get_settings().cors_origins or "*").strip()
    if not raw or raw == "*":
        return ["*"]
    return [o.strip() for o in raw.split(",") if o.strip()]


@app.on_event("startup")
async def warmup_models():
    """Pre-load embedding and reranker so first chat request does not time out or fail."""
    try:
        rag._get_embedding_model()
    except Exception:
        pass
    try:
        await asyncio.to_thread(rag._get_reranker)
    except Exception:
        pass


app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins_list(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Resolve frontend dir relative to this file so it works from any cwd
_BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = _BACKEND_DIR.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
SERVER_UI_DIR = PROJECT_ROOT / "ServerUI"  # Widget UI (no PHP); served at /chatbot


class ChatRequest(BaseModel):
    """Accepts 'message' (backend) or 'question' (widget) so same API works for both."""
    message: str | None = None
    question: str | None = None
    previous_user_question: str | None = None  # for follow-up e.g. "method 1"
    previous_bot_answer: str | None = None
    username_chatbot: str | None = None  # for greeting e.g. "Good morning! Pramod How can I help you today😊?"

    model_config = {"extra": "ignore"}  # allow widget to send domain_chatbot, session_id, etc.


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
    success: bool = True  # frontend checks this for happy path
    answer: str
    sources: list[SourcePassage] = []  # all relevant passages from document search
    related_videos: list[RelatedVideo] = []  # video links with titles (from docx, stored in DB)
    related_video_link: str | None = None  # first video URL (backward compat)
    suggested_follow_ups: list[str] = []  # 2–3 related questions to ask next (ChatGPT-style)


# Greetings we answer with "Hi <name>, How can I help you today?" (no RAG)
_GREETINGS = frozenset({
    "hi","hi there","hii", "hello", "hey", "howdy", "hello there",
    "good morning","good morning there","good morning there","good afternoon", "good afternoon there","good afternoon there", "good evening", "good evening there","good evening there",
    "morning","morning there","morning there","afternoon", "afternoon there","afternoon there", "evening", "evening there","evening there", "greetings",
})


def _is_greeting(message: str) -> bool:
    normalized = message.lower().strip()
    return normalized in _GREETINGS or normalized.rstrip("!?.") in _GREETINGS


def _greeting_reply(username: str | None = None) -> str:
    name = (username or "").strip()
    if not name or name.lower() in ("username_chatbot", "guest", "guest-user"):
        return "Hi, How can I help you today?"
    return f"Hi {name}, How can I help you today?"


@app.get("/api/health")
def api_health():
    """Production health check: API up, optional checks for doc/vector store."""
    return {"status": "ok", "service": "rag-chatbot"}


@app.post("/api/feedback")
def api_feedback(body: FeedbackRequest):
    """Accept star rating feedback from the chat UI. Log only (no persistence)."""
    stars = body.stars
    if not isinstance(stars, int) or stars < 1 or stars > 5:
        raise HTTPException(status_code=400, detail="stars must be 1-5")
    logger.info("feedback: stars=%s session_id=%s", stars, body.session_id or "")
    return {"status": "ok"}


def _error_detail(message: str) -> str:
    """In production, avoid exposing internal error messages to clients."""
    if (get_settings().environment or "").strip().lower() == "production":
        return "An error occurred. Please try again or contact support."
    return message


@app.post("/api/ingest")
def api_ingest():
    """Run document ingestion: read docx, chunk, embed, store in Qdrant."""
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


@app.post("/api/chat", response_model=ChatResponse)
async def api_chat(body: ChatRequest):
    """Answer user question using RAG over the indexed document.
    Accepts 'message' or 'question' (widget). All code paths return or raise HTTPException."""
    message = ((body.message or body.question) or "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="message or question is required")
    if _is_greeting(message):
        return ChatResponse(success=True, answer=_greeting_reply(body.username_chatbot))
    async with _CHAT_SEMAPHORE:
        try:
            result = await rag.chat_with_rag(
                message,
                previous_user_question=body.previous_user_question,
                previous_bot_answer=body.previous_bot_answer,
            )
            answer = (result.get("answer") or "").strip()
            # Never return 200 with empty answer; prevents "empty response" in UI
            if not answer:
                answer = "I couldn't find an answer for that. Please try rephrasing or ask something else—I'm here to help."
            sources = result.get("sources") or []
            related_videos = result.get("related_videos") or []
            related_link = result.get("related_video_link")
            suggested_follow_ups = result.get("suggested_follow_ups") or []
            return ChatResponse(
                success=True,
                answer=answer,
                sources=[SourcePassage(**s) for s in sources],
                related_videos=[RelatedVideo(**v) for v in related_videos],
                related_video_link=related_link or None,
                suggested_follow_ups=suggested_follow_ups,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=_error_detail(str(e)))
        except FileNotFoundError as e:
            raise HTTPException(status_code=404, detail=_error_detail(str(e)))
        except Exception as e:
            logger.exception("chat failed")
            raise HTTPException(status_code=500, detail=_error_detail(str(e)))


def _frontend_path(name: str) -> Path:
    return FRONTEND_DIR / name


def _server_ui_path(name: str) -> Path:
    return SERVER_UI_DIR / name


def _serve_widget_html():
    """Eva AI chatbot UI (same at / and /chatbot). No PHP."""
    path = _server_ui_path("index.html")
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Chatbot UI not found")
    return FileResponse(path, media_type="text/html")


# Root and /chatbot: serve QuotePlan Eva AI widget (quoteplan.ai/ and quoteplan.ai/chatbot/)
@app.get("/")
def serve_index():
    """Serve chatbot UI at root for https://quoteplan.ai (no PHP, no proxy)."""
    return _serve_widget_html()


@app.get("/chatbot")
@app.get("/chatbot/")
def serve_chatbot_index():
    """Serve same widget at /chatbot and /chatbot/."""
    return _serve_widget_html()


# Widget static assets at root so page at / loads them (no PHP)
@app.get("/chatbot-style.css")
def serve_chatbot_css():
    path = _server_ui_path("chatbot-style.css")
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="text/css")


@app.get("/chatbot-script.js")
def serve_chatbot_js():
    path = _server_ui_path("chatbot-script.js")
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="application/javascript")


@app.get("/favicon.ico")
def serve_favicon():
    path = _server_ui_path("favicon.ico") if SERVER_UI_DIR.is_dir() else _frontend_path("favicon.ico")
    if path.is_file():
        return FileResponse(path, media_type="image/x-icon")
    return Response(status_code=204)


if SERVER_UI_DIR.is_dir():
    app.mount("/chatbot/", StaticFiles(directory=str(SERVER_UI_DIR), html=True), name="chatbot")


# Optional: legacy frontend at /style.css, /script.js if needed
@app.get("/style.css")
def serve_style_css():
    path = _frontend_path("style.css")
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="text/css")


@app.get("/script.js")
def serve_script_js():
    path = _frontend_path("script.js")
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="application/javascript")


# Catch-all: frontend static files (only if not matched above)
if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
