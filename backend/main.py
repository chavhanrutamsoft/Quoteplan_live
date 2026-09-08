"""FastAPI app: CORS, /api/ingest, /api/chat, /api/feedback, static frontend."""

import asyncio
import json
import logging
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend import ingest
from backend import rag
from backend.chat_router import resolve_chat_route
from backend.config import get_public_chatbot_config, get_settings
from backend.intent_classifier import ACTION_REQUIRED_PERMISSIONS, classify_user_intent
from backend.create_project import (
    ProjectCreateRequest,
    ProjectCreateResponse,
    ProjectCopyCreateRequest,
    _api_key,
    _get_quoteplan_auth,
    _instance_name,
    _username,
    create_project as create_project_handler,
    get_project_create_answer_from_query,
    copy_and_create_project as copy_and_create_project_handler,
    CustomersResponse,
    get_customers as get_customers_handler,
    ProjectsResponse,
    get_projects as get_projects_handler,
    has_quoteplan_permission,
)
from backend.quoteplan_permissions import PERMISSION_DENIED_USER_MESSAGE
from backend.project_scope import is_default_full_history_api_window
from backend.project_graphs import (
    ProjectGraphsRequest,
    ProjectGraphsResponse,
    get_project_graphs as get_project_graphs_handler,
    get_project_status_count_answer_from_query,
)
from backend.project_list import (
    get_project_by_number_answer_from_query,
    get_project_list_answer_from_query,
)
from backend.po_operations import (
    get_partial_received_po_answer_from_query,
    get_pending_po_answer_from_query,
    get_po_status_listing_answer_from_query,
    is_negative_po_clarification_reply,
    resolve_po_effective_message,
)
from backend.project_pnl import get_project_pnl_quoted_vs_actual_answer_from_query
from backend.item_catalog_projects import get_item_catalog_projects_answer_from_query
from backend.timesheet_operations import (
    get_pto_user_wise_answer_from_query,
    get_weekly_project_wise_timesheet_answer_from_query,
    get_weekly_user_wise_timesheet_answer_from_query,
)

logger = logging.getLogger(__name__)

# Resolve project root early (live deploy portal import needs it)
_BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = _BACKEND_DIR.parent

app = FastAPI(title="RAG Chatbot API")

# Live deploy portal (Testing VM → Production VM). See live_deploy_portal.py in project root.
import sys

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
try:
    from live_deploy_portal import deploy_router

    app.include_router(deploy_router)
except ImportError:
    logger.warning("live_deploy_portal not loaded")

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
FRONTEND_DIR = PROJECT_ROOT / "frontend"
SERVER_UI_DIR = PROJECT_ROOT / "ServerUI"  # Widget UI (no PHP); served at /chatbot


class ChatRequest(BaseModel):
    """Accepts 'message' (backend) or 'question' (widget) so same API works for both."""
    message: str | None = None
    question: str | None = None
    previous_user_question: str | None = None  # for follow-up e.g. "method 1"
    previous_bot_answer: str | None = None
    username_chatbot: str | None = None  # for greeting e.g. "Good morning! Pramod How can I help you today😊?"
    fullname_chatbot: str | None = None
    domain_chatbot: str | None = None
    api_key_chatbot: str | None = None
    chat_mode: str | None = None
    agent_mode: bool | None = None

    model_config = {"extra": "ignore"}  # allow widget to send domain_chatbot, session_id, etc.


class FeedbackRequest(BaseModel):
    stars: int
    session_id: str | None = None


class IntentRequest(BaseModel):
    message: str
    domain_chatbot: str | None = None
    username_chatbot: str | None = None
    api_key_chatbot: str | None = None


class IntentResponse(BaseModel):
    success: bool = True
    intent: str  # "question" | "action" | "unclear"
    action_type: str | None = None
    confidence: float = 0.0
    needs_clarification: bool = False
    clarification_question: str | None = None
    permission_denied: bool = False
    denied_action: str | None = None
    message: str | None = None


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
    sources: list[SourcePassage] = Field(default_factory=list)  # all relevant passages from document search
    related_videos: list[RelatedVideo] = Field(default_factory=list)  # video links with titles (from docx, stored in DB)
    related_video_link: str | None = None  # first video URL (backward compat)
    suggested_follow_ups: list[str] = Field(default_factory=list)
    # Optional structured counts for rendering project chart under chat answer.
    project_counts: dict | None = None
    # Optional structured table data for “project list between dates”.
    project_list: dict | None = None
    # Optional structured table data for pending PO operations.
    po_list: dict | None = None
    # Optional structured table data for project P&L report.
    project_pnl: dict | None = None
    # Optional structured table data for catalog item usage across projects.
    item_catalog_projects: dict | None = None
    # Optional structured table data for timesheet/PTO reports.
    timesheet_list: dict | None = None
    needs_clarification: bool = False
    clarification_options: list[str] = Field(default_factory=list)


# Greetings we answer with "Hi <name>, How can I help you today?" (no RAG)
_GREETINGS = frozenset({
    "hi","hi there","hii", "hello", "hey", "howdy", "hello there",
    "good morning","good morning there","good morning there","good afternoon", "good afternoon there","good afternoon there", "good evening", "good evening there","good evening there",
    "morning","morning there","morning there","afternoon", "afternoon there","afternoon there", "evening", "evening there","evening there", "greetings",
})


def _is_greeting(message: str) -> bool:
    normalized = message.lower().strip()
    return normalized in _GREETINGS or normalized.rstrip("!?.") in _GREETINGS


def _greeting_reply(username: str | None = None, fullname: str | None = None) -> str:
    name = (fullname or "").strip() or (username or "").strip()
    if not name or name.lower() in ("username_chatbot", "guest", "guest-user"):
        return "Hi, How can I help you today?"
    return f"Hi {name}, How can I help you today?"


def _looks_like_project_count_query(message: str) -> bool:
    from backend.chat_router import _looks_like_project_count_query as _router_count

    return _router_count(message)


@app.get("/api/health")
def api_health():
    """Production health check: API up, optional checks for doc/vector store."""
    return {"status": "ok", "service": "rag-chatbot"}


@app.get("/api/public-config")
def api_public_config():
    """Public URLs from .env — safe for browser embeds (no secrets)."""
    return get_public_chatbot_config()


@app.get("/chatbot-env.js")
def serve_chatbot_env_js():
    """Inject window.CHATBOT_ENV from .env before other chatbot scripts load."""
    cfg = get_public_chatbot_config()
    body = (
        "// Generated from .env (QUOTEPLAN_* / CHATBOT_PUBLIC_URL)\n"
        "(function(){\n"
        f"  var c = {json.dumps(cfg)};\n"
        "  window.CHATBOT_ENV = c;\n"
        "  window.QUOTEPLAN_BASE_URL = c.quoteplan_base_url;\n"
        "  window.QUOTEPLAN_FALLBACK_URLS = c.quoteplan_fallback_urls || [];\n"
        "  window.QUOTEPLAN_ASSETS_BASE_URL = c.quoteplan_assets_base_url;\n"
        "  window.QUOTEPLAN_CHATBOT_PUBLIC_URL = c.chatbot_public_url;\n"
        "  if (c.quoteplan_live_qa_url) window.QUOTEPLAN_CHATBOT_LIVE_QA_URL = c.quoteplan_live_qa_url;\n"
        "})();\n"
    )
    return Response(
        content=body,
        media_type="application/javascript",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@app.get("/embed/snippet", response_class=Response)
def embed_snippet(host: str = ""):
    """HTML embed snippet for QuotePlan pages — URLs read from .env on this chatbot VM."""
    cfg = get_public_chatbot_config()
    cb = str(cfg["chatbot_public_url"]).rstrip("/")
    qa = str(cfg.get("quoteplan_live_qa_url") or "").strip()
    assets = str(cfg["quoteplan_assets_base_url"]).rstrip("/")
    live_host = (host or "quoteplan.ai").strip()
    qa_line = f'window.QUOTEPLAN_CHATBOT_LIVE_QA_URL = "{qa}";' if qa else "// Live QA URL not set in .env"
    html = f"""<!-- QuotePlan Eva AI embed — generated from chatbot VM .env -->
<link rel="stylesheet" href="{cb}/chatbot-style.css?v=27">
<script src="{cb}/chatbot-env.js"></script>
<script>
window.QUOTEPLAN_CHATBOT_API_URL = "{cb}/api/chat";
window.QUOTEPLAN_CHATBOT_INTENT_URL = "{cb}/api/intent";
window.QUOTEPLAN_CHATBOT_HEALTH_URL = "{cb}/api/health";
window.QUOTEPLAN_CHATBOT_FEEDBACK_URL = "{cb}/api/feedback";
window.QUOTEPLAN_CHATBOT_ASSETS_BASE = "{cb}/chatbot/assets/";
{qa_line}
</script>
<script src="{cb}/chatbot-script.js?v=23"></script>
<script src="{cb}/chatbot/chatbot-po.js?v=2"></script>
<script src="{cb}/chatbot/chatbot-project.js?v=8"></script>
<script src="{cb}/chatbot/chatbot-item-catalog.js?v=3"></script>
<script src="{cb}/chatbot-timesheet.js?v=2"></script>
<!-- Paste widget HTML from ServerUI/embed-quoteplan-us.html (body section). Logo: {assets}/assets/newimages/logo-quoteplan.png -->
<!-- Embed host hint: {live_host} -->
"""
    return Response(content=html, media_type="text/plain; charset=utf-8")


@app.post("/api/feedback")
def api_feedback(body: FeedbackRequest):
    """Accept star rating feedback from the chat UI. Log only (no persistence)."""
    stars = body.stars
    if not isinstance(stars, int) or stars < 1 or stars > 5:
        raise HTTPException(status_code=400, detail="stars must be 1-5")
    logger.info("feedback: stars=%s session_id=%s", stars, body.session_id or "")
    return {"status": "ok"}


@app.post("/api/intent", response_model=IntentResponse)
async def api_intent(body: IntentRequest):
    """Classify user message as a question vs action request."""
    message = (body.message or "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="message is required")
    # Reuse the same semaphore as /api/chat to avoid overloading OpenAI/Qdrant.
    async with _CHAT_SEMAPHORE:
        result = await classify_user_intent(message)
    intent = str(result.get("intent") or "question")
    action_type = result.get("action_type")
    confidence = float(result.get("confidence") or 0.0)
    needs_clarification = bool(result.get("needs_clarification"))
    clarification_question = result.get("clarification_question")
    permission_denied = False
    denied_action: str | None = None
    perm_message: str | None = None

    if intent == "action" and action_type and (body.domain_chatbot or "").strip():
        instance_name = _instance_name(body.domain_chatbot)
        if instance_name:
            try:
                auth = _get_quoteplan_auth(
                    instance_name,
                    _username(body.username_chatbot),
                    _api_key(body.api_key_chatbot),
                )
                required = ACTION_REQUIRED_PERMISSIONS.get(str(action_type), ())
                if str(action_type).startswith("timesheet-"):
                    required = ()
                if required and not has_quoteplan_permission(auth.permissions, *required):
                    permission_denied = True
                    denied_action = str(action_type)
                    intent = "question"
                    action_type = None
                    perm_message = PERMISSION_DENIED_USER_MESSAGE
            except HTTPException:
                # Auth/network failure: keep classifier result; execution paths still enforce permissions.
                pass

    return IntentResponse(
        success=True,
        intent=intent,
        action_type=action_type,
        confidence=confidence,
        needs_clarification=needs_clarification,
        clarification_question=clarification_question,
        permission_denied=permission_denied,
        denied_action=denied_action,
        message=perm_message,
    )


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


@app.post("/api/project", response_model=ProjectCreateResponse)
def api_project_create(body: ProjectCreateRequest):
    """Create Project: delegates to backend.create_project. Used by chatbot-project.js UI."""
    return create_project_handler(body)


@app.post("/api/project/copy", response_model=ProjectCreateResponse)
def api_project_copy_create(body: ProjectCopyCreateRequest):
    """Copy and Create Project: delegates to backend.create_project.copy_and_create_project."""
    return copy_and_create_project_handler(body)


@app.get("/api/customers", response_model=CustomersResponse)
def api_customers(
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
):
    """Customer dropdown options for Create Project UI."""
    return get_customers_handler(
        domain_chatbot=domain_chatbot,
        username_chatbot=username_chatbot,
        api_key_chatbot=api_key_chatbot,
    )


@app.get("/api/projects", response_model=ProjectsResponse)
def api_projects(
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
):
    """Project dropdown options for Copy and Create Project UI."""
    return get_projects_handler(
        domain_chatbot=domain_chatbot,
        username_chatbot=username_chatbot,
        api_key_chatbot=api_key_chatbot,
    )


@app.post("/api/project/graphs", response_model=ProjectGraphsResponse)
async def api_project_graphs(body: ProjectGraphsRequest):
    """Project Graphs: status/date filtered count for chatbot graph UI."""
    result = await asyncio.to_thread(get_project_graphs_handler, body)

    # Make the UI result non-static by formatting it via OpenAI.
    # (Keeps "1–2 lines, friendly tone" consistent with chat answers.)
    try:
        status = result.status
        label = (status or "").replace("_", " ").strip().lower()
        pretty_label = label[:1].upper() + label[1:] if label else "Projects"

        if (
            result.date_from
            and result.date_to
            and is_default_full_history_api_window(result.date_from, result.date_to)
            and result.observed_date_from
            and result.observed_date_to
        ):
            user_message = (
                f"How many {pretty_label} are there? "
                f"Based on records from {result.observed_date_from} to {result.observed_date_to}."
            )
        else:
            user_message = (
                f"How many {pretty_label} are there?"
                + (f" Between {result.date_from} and {result.date_to}." if result.date_from and result.date_to else "")
            )

        project_counts = {
            "kind": "project_counts",
            "items": [{"status": status, "label": pretty_label, "count": result.count}],
            "date_from": result.date_from,
            "date_to": result.date_to,
            "observed_date_from": result.observed_date_from,
            "observed_date_to": result.observed_date_to,
            "scanned_pages": result.scanned_pages,
            "total_pages": result.total_pages,
        }
        result.answer = await rag.format_project_counts_with_openai(
            user_message=user_message,
            project_counts=project_counts,
        )
    except Exception:
        # If OpenAI is unavailable, fall back to the existing message formatting.
        try:
            result.answer = str(result.message)
        except Exception:
            result.answer = None

    return result


@app.post("/api/chat", response_model=ChatResponse)
async def api_chat(body: ChatRequest):
    """Answer user question using RAG over the indexed document.
    Accepts 'message' or 'question' (widget). All code paths return or raise HTTPException."""
    message = ((body.message or body.question) or "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="message or question is required")
    requested_mode = (body.chat_mode or "").strip().lower()
    is_agent_mode = bool(body.agent_mode) or requested_mode == "agent"
    if _is_greeting(message):
        return ChatResponse(success=True, answer=_greeting_reply(body.username_chatbot, body.fullname_chatbot))
    async with _CHAT_SEMAPHORE:
        try:
            try:
                from backend.project_list import (
                    PROJECT_NAME_SEARCH_USE_NUMBER_MSG,
                    _is_project_name_based_search_query,
                    _looks_like_documentation_question,
                )

                if not _looks_like_documentation_question(message) and _is_project_name_based_search_query(message):
                    return ChatResponse(
                        success=True,
                        answer=PROJECT_NAME_SEARCH_USE_NUMBER_MSG,
                    )
            except Exception:
                pass

            route = await resolve_chat_route(
                message,
                previous_bot_answer=body.previous_bot_answer,
                previous_user_question=body.previous_user_question,
                is_agent_mode=is_agent_mode,
            )
            is_doc_question = route.is_doc_question
            is_method_followup = route.is_method_followup
            preferred_action = (route.preferred_action or "").strip().lower()

            if route.route == "rag" or is_method_followup or is_doc_question:
                result = await rag.chat_with_rag(
                    message,
                    previous_user_question=body.previous_user_question,
                    previous_bot_answer=body.previous_bot_answer,
                )
                answer = (result.get("answer") or "").strip()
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

            timesheet_answer = None
            if preferred_action in (
                "timesheet-pto-user-wise",
                "timesheet-weekly-user-wise",
                "timesheet-weekly-project-wise",
                "",
            ):
                if preferred_action in ("timesheet-pto-user-wise", ""):
                    timesheet_answer = await asyncio.to_thread(
                        get_pto_user_wise_answer_from_query,
                        message,
                        body.domain_chatbot,
                        body.username_chatbot,
                        body.api_key_chatbot,
                        body.fullname_chatbot,
                    )
                if not timesheet_answer and preferred_action in ("timesheet-weekly-user-wise", ""):
                    timesheet_answer = await asyncio.to_thread(
                        get_weekly_user_wise_timesheet_answer_from_query,
                        message,
                        body.domain_chatbot,
                        body.username_chatbot,
                        body.api_key_chatbot,
                        body.fullname_chatbot,
                    )
                if not timesheet_answer and preferred_action in ("timesheet-weekly-project-wise", ""):
                    timesheet_answer = await asyncio.to_thread(
                        get_weekly_project_wise_timesheet_answer_from_query,
                        message,
                        body.domain_chatbot,
                        body.username_chatbot,
                        body.api_key_chatbot,
                        body.fullname_chatbot,
                    )
            if timesheet_answer:
                if timesheet_answer.get("needs_clarification"):
                    options = timesheet_answer.get("clarification_options")
                    clarification_options = (
                        [str(o).strip() for o in options if str(o).strip()]
                        if isinstance(options, list)
                        else []
                    )
                    return ChatResponse(
                        success=True,
                        answer=str(timesheet_answer.get("answer") or "").strip()
                        or "Could you clarify your timesheet request?",
                        needs_clarification=True,
                        clarification_options=clarification_options,
                    )
                return ChatResponse(
                    success=True,
                    answer=str(timesheet_answer.get("answer") or "Timesheet report fetched successfully.").strip(),
                    timesheet_list=(
                        timesheet_answer.get("timesheet_list")
                        if isinstance(timesheet_answer.get("timesheet_list"), dict)
                        else None
                    ),
                )

            # Quoted vs actual P&L (QuotePlan project_pnl API) — before RAG / project list.
            pnl_answer = None
            # Keep Project/PnL endpoint strictly opt-in so project count/list/detail
            # questions stay on Project API handlers.
            if preferred_action == "project-pnl":
                pnl_answer = await asyncio.to_thread(
                    get_project_pnl_quoted_vs_actual_answer_from_query,
                    message,
                    body.domain_chatbot,
                    body.username_chatbot,
                    body.api_key_chatbot,
                )
            if pnl_answer:
                if isinstance(pnl_answer, dict):
                    return ChatResponse(
                        success=True,
                        answer=str(pnl_answer.get("answer") or "Project P&L fetched successfully.").strip(),
                        project_pnl=(pnl_answer.get("project_pnl") if isinstance(pnl_answer.get("project_pnl"), dict) else None),
                    )
                return ChatResponse(success=True, answer=str(pnl_answer).strip())

            # Projects where a catalog / BOM item appears (projectsByItemCatalogNo API).
            item_catalog_answer = None
            if preferred_action in ("item-catalog-projects", ""):
                item_catalog_answer = await asyncio.to_thread(
                    get_item_catalog_projects_answer_from_query,
                    message,
                    body.domain_chatbot,
                    body.username_chatbot,
                    body.api_key_chatbot,
                )
            if item_catalog_answer:
                return ChatResponse(
                    success=True,
                    answer=str(item_catalog_answer.get("answer") or "").strip()
                    or "Item catalog project lookup completed.",
                    item_catalog_projects=(
                        item_catalog_answer.get("item_catalog_projects")
                        if isinstance(item_catalog_answer.get("item_catalog_projects"), dict)
                        else None
                    ),
                )

            # Single project by reference (e.g. AI-1774872763-5000) → one table row.
            project_by_number_answer = None
            if preferred_action in ("project-lookup", ""):
                project_by_number_answer = await asyncio.to_thread(
                    get_project_by_number_answer_from_query,
                    message,
                    body.domain_chatbot,
                    body.username_chatbot,
                    body.api_key_chatbot,
                )
            if project_by_number_answer:
                return ChatResponse(
                    success=True,
                    answer=str(project_by_number_answer.get("answer") or "").strip()
                    or "Project lookup completed.",
                    project_list=project_by_number_answer.get("project_list") or {},
                )

            # If user asks for project records (table/list) within a date window,
            # return structured table data (and avoid the project-count flow).
            project_list_answer = None
            if preferred_action in ("project-list", ""):
                project_list_answer = await asyncio.to_thread(
                    get_project_list_answer_from_query,
                    message,
                    body.domain_chatbot,
                    body.username_chatbot,
                    body.api_key_chatbot,
                )
            if project_list_answer:
                if not project_list_answer.get("project_list"):
                    return ChatResponse(
                        success=True,
                        answer=str(project_list_answer.get("answer") or "").strip()
                        or "Could you clarify your project list request?",
                    )
                return ChatResponse(
                    success=True,
                    answer=str(project_list_answer.get("answer") or "").strip()
                    or "Project list fetched successfully.",
                    project_list=project_list_answer.get("project_list") or {},
                )

            if is_negative_po_clarification_reply(message, body.previous_bot_answer):
                return ChatResponse(
                    success=True,
                    answer=(
                        "No problem. Please tell me the PO number, date range, or project "
                        "you want to check."
                    ),
                )

            effective_po_message = resolve_po_effective_message(
                message,
                body.previous_user_question,
                body.previous_bot_answer,
            )
            if effective_po_message != message:
                try:
                    from backend.po_operations import (
                        _is_partial_received_po_query,
                        _is_pending_po_query,
                        _is_po_status_listing_query,
                    )

                    if _is_partial_received_po_query(effective_po_message):
                        preferred_action = "po-partial-received"
                    elif _is_po_status_listing_query(effective_po_message):
                        preferred_action = "po-status-listing"
                    elif _is_pending_po_query(effective_po_message):
                        preferred_action = "po-pending"
                except Exception:
                    pass

            # PO listing (qp_api/po?status=active|complete|cancelled|Partially_received|hold).
            po_partial_answer = None
            if preferred_action in ("po-partial-received", "po-status-listing", ""):
                po_partial_answer = await asyncio.to_thread(
                    get_po_status_listing_answer_from_query,
                    effective_po_message,
                    body.domain_chatbot,
                    body.username_chatbot,
                    body.api_key_chatbot,
                )
            if po_partial_answer:
                if po_partial_answer.get("needs_clarification"):
                    options = po_partial_answer.get("clarification_options")
                    clarification_options = (
                        [str(o).strip() for o in options if str(o).strip()]
                        if isinstance(options, list)
                        else []
                    )
                    return ChatResponse(
                        success=True,
                        answer=str(po_partial_answer.get("answer") or "").strip()
                        or "Could you clarify your partially received PO request?",
                        needs_clarification=True,
                        clarification_options=clarification_options,
                    )
                po_list_payload = po_partial_answer.get("po_list") or {}
                po_rows = po_list_payload.get("poDetails") if isinstance(po_list_payload, dict) else []
                po_rows = po_rows if isinstance(po_rows, list) else []
                project_like_rows: list[dict] = []
                for row in po_rows:
                    if not isinstance(row, dict):
                        continue
                    project_like_rows.append(
                        {
                            "project_no": row.get("PO No"),
                            "name": row.get("Supplier"),
                            "quotation_number": row.get("Project Name") or row.get("Projects"),
                            "customer_name": row.get("Supplier"),
                            "date_created": row.get("PO Date"),
                            "due_date": row.get("Expected Delivery Date"),
                            "actual_cost": row.get("Value ($)") or row.get("PO Amount"),
                            "quoted_price": row.get("Value ($)") or row.get("PO Amount"),
                        }
                    )
                project_list_compat = {
                    "status": po_list_payload.get("status"),
                    "code": po_list_payload.get("code"),
                    "totalPages": po_list_payload.get("totalPages"),
                    "currentPage": po_list_payload.get("currentPage"),
                    "totalRecords": po_list_payload.get("totalRecords"),
                    "displayRecords": po_list_payload.get("displayRecords"),
                    "projectDetails": project_like_rows,
                    "date_from": po_list_payload.get("date_from"),
                    "date_to": po_list_payload.get("date_to"),
                    "is_all_records": po_list_payload.get("is_all_records"),
                    "truncated": po_list_payload.get("truncated"),
                    "initial_display_limit": po_list_payload.get("initial_display_limit"),
                    "load_more_step": po_list_payload.get("load_more_step"),
                }
                return ChatResponse(
                    success=True,
                    answer=str(po_partial_answer.get("answer") or "").strip()
                    or "Partially received PO list fetched successfully.",
                    po_list=po_list_payload,
                    project_list=project_list_compat,
                )

            # Pending PO operations (po/po_pending_items: po_no, from, to, project_no, supplier).
            po_answer = None
            if preferred_action in ("po-pending", ""):
                po_answer = await asyncio.to_thread(
                    get_pending_po_answer_from_query,
                    effective_po_message,
                    body.domain_chatbot,
                    body.username_chatbot,
                    body.api_key_chatbot,
                )
            if po_answer:
                if po_answer.get("needs_clarification"):
                    options = po_answer.get("clarification_options")
                    clarification_options = (
                        [str(o).strip() for o in options if str(o).strip()]
                        if isinstance(options, list)
                        else []
                    )
                    return ChatResponse(
                        success=True,
                        answer=str(po_answer.get("answer") or "").strip()
                        or "Could you clarify your pending PO request?",
                        needs_clarification=True,
                        clarification_options=clarification_options,
                    )
                if not po_answer.get("po_list"):
                    return ChatResponse(
                        success=True,
                        answer=str(po_answer.get("answer") or "").strip()
                        or "Could you clarify your pending PO request?",
                    )
                po_list_payload = po_answer.get("po_list") or {}
                po_rows = po_list_payload.get("poDetails") if isinstance(po_list_payload, dict) else []
                po_rows = po_rows if isinstance(po_rows, list) else []

                # UI compatibility: existing chatbot table renderer expects `project_list.projectDetails`.
                # Map PO rows to table-friendly keys so PO results show in table without frontend refactor.
                project_like_rows: list[dict] = []
                for row in po_rows:
                    if not isinstance(row, dict):
                        continue
                    project_like_rows.append(
                        {
                            "project_no": row.get("PO No"),
                            "name": row.get("Supplier"),
                            "quotation_number": row.get("Project Name") or row.get("Projects"),
                            "customer_name": row.get("Supplier"),
                            "date_created": row.get("PO Date"),
                            "due_date": row.get("Expected Delivery Date"),
                            "actual_cost": row.get("PO Amount"),
                            "quoted_price": row.get("PO Amount"),
                        }
                    )

                project_list_compat = {
                    "status": po_list_payload.get("status"),
                    "code": po_list_payload.get("code"),
                    "totalPages": po_list_payload.get("totalPages"),
                    "currentPage": po_list_payload.get("currentPage"),
                    "totalRecords": po_list_payload.get("totalRecords"),
                    "displayRecords": po_list_payload.get("displayRecords"),
                    "projectDetails": project_like_rows,
                    "date_from": po_list_payload.get("date_from"),
                    "date_to": po_list_payload.get("date_to"),
                    "is_all_records": po_list_payload.get("is_all_records"),
                    "truncated": po_list_payload.get("truncated"),
                    "initial_display_limit": po_list_payload.get("initial_display_limit"),
                    "load_more_step": po_list_payload.get("load_more_step"),
                }

                return ChatResponse(
                    success=True,
                    answer=str(po_answer.get("answer") or "").strip()
                    or "PO list fetched successfully.",
                    po_list=po_list_payload,
                    project_list=project_list_compat,
                )

            # Natural-language status count (e.g. "how many active projects?")
            # This should work even when UI sends agent_mode=false.
            project_count_answer = None
            if not is_doc_question and preferred_action in ("project-graph", ""):
                project_count_answer = await asyncio.to_thread(
                    get_project_status_count_answer_from_query,
                    message,
                    body.domain_chatbot,
                    body.username_chatbot,
                    body.api_key_chatbot,
                )
            if project_count_answer:
                if (
                    isinstance(project_count_answer, dict)
                    and project_count_answer.get("kind") == "permission_denied"
                ):
                    return ChatResponse(
                        success=True,
                        answer=str(project_count_answer.get("message") or PERMISSION_DENIED_USER_MESSAGE).strip(),
                    )
                try:
                    formatted = await rag.format_project_counts_with_openai(
                        user_message=message,
                        project_counts=project_count_answer,
                    )
                except Exception:
                    formatted = rag.fallback_project_counts_answer(project_count_answer)
                return ChatResponse(
                    success=True,
                    answer=formatted,
                    project_counts=rag.normalize_project_counts_display_payload(project_count_answer),
                )

            # Agent-only fast paths: action-oriented project operations should never run in Chat mode.
            if route.route == "project_create" or is_agent_mode:
                project_create_answer = await asyncio.to_thread(
                    get_project_create_answer_from_query,
                    message,
                    body.domain_chatbot,
                    body.username_chatbot,
                    body.api_key_chatbot,
                )
                if project_create_answer:
                    return ChatResponse(success=True, answer=project_create_answer)

            result = await rag.chat_with_rag(
                (
                    "You are in Agent Mode. Give actionable, execution-focused output with clear "
                    "steps, assumptions, and concise next actions tailored to QuotePlan.\n\n"
                    + message
                )
                if is_agent_mode
                else message,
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
        except HTTPException as e:
            if e.status_code == 403:
                return ChatResponse(
                    success=True,
                    answer=str(e.detail or PERMISSION_DENIED_USER_MESSAGE).strip(),
                )
            raise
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


@app.get("/chatbot-timesheet.js")
def serve_chatbot_timesheet_js():
    path = _server_ui_path("chatbot-timesheet.js")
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
