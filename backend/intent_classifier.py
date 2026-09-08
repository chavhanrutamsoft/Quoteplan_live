from __future__ import annotations

import json
import logging
import re
from typing import Any

from openai import AsyncOpenAI
from backend.config import get_settings
from backend.quoteplan_permissions import (
    PERM_CREATE_PROJECT,
    PERM_SHOW_P_AND_L,
    PERM_VIEW_PO,
    PERM_VIEW_PO_PENDING_ITEMS,
    PERM_VIEW_PROJECT,
    PERM_VIEW_PROJECT_PNL_REPORT,
)

logger = logging.getLogger(__name__)

# ---------------- CONSTANTS ---------------- #
_ACTION_TYPES = (
    "project-create",
    "project-copy",
    "project-graph",
    "project-list",
    "project-lookup",
    "po-pending",
    "po-partial-received",
    "po-status-listing",
    "project-pnl",
    "item-catalog-projects",
    "timesheet-pto-user-wise",
    "timesheet-weekly-user-wise",
    "timesheet-weekly-project-wise",
)

_ROUTE_ACTION_TYPES = _ACTION_TYPES + ("rag",)

# Used by /api/intent and /api/chat to short-circuit unauthorized actions early.
ACTION_REQUIRED_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "project-create": (PERM_CREATE_PROJECT,),
    "project-copy": (PERM_CREATE_PROJECT,),
    "project-graph": (PERM_VIEW_PROJECT,),
    "project-list": (PERM_VIEW_PROJECT,),
    "project-lookup": (PERM_VIEW_PROJECT,),
    "po-pending": (PERM_VIEW_PO, PERM_VIEW_PO_PENDING_ITEMS),
    "po-partial-received": (PERM_VIEW_PO,),
    "po-status-listing": (PERM_VIEW_PO,),
    "project-pnl": (PERM_VIEW_PROJECT_PNL_REPORT, PERM_SHOW_P_AND_L),
    "item-catalog-projects": (PERM_VIEW_PROJECT,),
}

HIGH = 0.75
MEDIUM = 0.55
LOW = 0.35

CREATE_WORDS = r"create|new|make|banao|banaye|banvana|bana do|banana hai"
COPY_WORDS = r"copy|clone|duplicate|copy karo|copy kar do"
GRAPH_WORDS = r"graph|chart|charts|dashboard|display|show|screen|dikhao|दिखाओ"
HOW_WORDS = r"how|kaise|कैसे|kese|kayse"
COUNT_WORDS = r"how many|count|number of|no of|no fo|no\.\s*of|kitne|कितने"
PO_WORDS = r"\b(po|pos|purchase\s*orders?)\b"
PENDING_WORDS = r"\bpending\b"
PARTIAL_RECEIVED_WORDS = r"\bpartial(?:ly)?\s*(?:received|recv(?:eived)?)\b"
PO_STATUS_LISTING_WORDS = (
    r"\b(cancelled|canceled|active|complete|completed|hold)\b|"
    + PARTIAL_RECEIVED_WORDS
)
LIST_WORDS = r"\b(list|table|records?|rows?|columns?)\b"
LOOKUP_WORDS = r"\b(project\s*(number|no|id)|quotation)\b"
SHOW_WORDS = r"\b(show|display|find|lookup|search|dikhao|dikhaiye|dikhaao|batao)\b"
STATUS_WORDS = r"\b(active|quotation|quoted|complete|completed|hold|cancelled|canceled|enquiry|inquiry|lost)\b"
HELP_WORDS = r"\b(help|what can you do|what can u do|supported|capabilities|actions|commands|features)\b"
SPLIT_WORDS = r"\b(?:and|aur|also|plus|with|along with|saath|साथ)\b"

_ACTION_API_HINTS: dict[str, str] = {
    "project-create": "/api/project",
    "project-copy": "/api/project/copy",
    "project-graph": "/api/project/graphs",
    "project-list": "project_list_handler",
    "project-lookup": "project_lookup_handler",
    "po-pending": "po_operations_handler",
    "po-partial-received": "po_partial_received_handler",
    "po-status-listing": "po_status_listing_handler",
    "project-pnl": "project_pnl_handler",
    "item-catalog-projects": "item_catalog_projects_handler",
    "timesheet-pto-user-wise": "timesheet_operations_handler",
    "timesheet-weekly-user-wise": "timesheet_operations_handler",
    "timesheet-weekly-project-wise": "timesheet_operations_handler",
}

_ACTION_REQUIRED_ENTITIES: dict[str, tuple[str, ...]] = {
    "project-pnl": ("project_ref",),
    "project-lookup": ("project_ref",),
    "item-catalog-projects": ("item_code",),
}


# ---------------- HELPERS ---------------- #

def _clean_json(raw: str) -> str:
    return raw.strip().replace("```json", "").replace("```", "").strip()


def _is_conceptual_information_ask(q: str) -> bool:
    """True for meaning / how-it-works asks — docs, not a live data fetch."""
    return bool(
        re.search(
            r"\b("
            r"what\s+is|what'?s|what\s+are|define|definition|describe|explain|meaning|"
            r"difference|differences|differ|versus|vs\.?|compare|comparison|compared|variance|"
            r"how\s+(?:is|are|to\s+calculate|does|do|can|should)|"
            r"which\s+(?:field|column|variable)|purpose\s+of|calculated|calculation|"
            # Common Hindi/Hinglish meaning asks
            r"kya|matlab|kaise|kese|मतलब|क्या|कैसे"
            r")\b",
            q,
        )
    )


def _has_live_data_fetch_verb(q: str) -> bool:
    return bool(
        re.search(
            r"\b("
            r"show|shown|display|list|fetch|get|give\s+me|lookup|search|"
            r"dikhao|dikhaiye|dikhaao|export|download|table|records?"
            r")\b",
            q,
        )
    )


def _is_cost_or_pnl_information_question(q: str) -> bool:
    """Live P&L API fetch — only when the user wants live numbers, not feature docs."""
    try:
        from backend.project_list import _extract_project_number_candidate

        has_ref = bool(_extract_project_number_candidate(q))
    except Exception:
        has_ref = False

    mentions_pnl = bool(re.search(r"\b(p\s*&\s*l|pnl|profit\s+and\s+loss)\b", q))
    mentions_compare_fields = bool(
        re.search(r"\b(quoted|quotation|quote|estimate|budget)\b", q)
        and re.search(r"\b(actual|realized|realised|current)\b", q)
    )
    mentions_cost_compare = bool(
        re.search(r"\b(cost|price|amount)\b", q)
        and re.search(r"\b(vs\.?|versus|compared|comparison|difference|variance)\b", q)
    )
    if not (mentions_pnl or mentions_compare_fields or mentions_cost_compare):
        return False

    # Conceptual / awkward phrasing without a project ref → documentation (RAG).
    if not has_ref and not _has_live_data_fetch_verb(q):
        return False
    if _is_conceptual_information_ask(q) and not has_ref:
        return False
    return True


def _extract_entities(message: str) -> dict[str, Any]:
    q = (message or "").strip()
    q_low = q.lower()
    entities: dict[str, Any] = {}
    try:
        from backend.project_list import _detect_date_range_from_query

        date_range = _detect_date_range_from_query(q)
        if date_range:
            entities["date_range"] = {
                "from": getattr(date_range[0], "isoformat", lambda: str(date_range[0]))(),
                "to": getattr(date_range[1], "isoformat", lambda: str(date_range[1]))(),
            }
    except Exception:
        pass

    try:
        from backend.project_list import (
            _QUOTATION_CAPTURE_FALSE_POSITIVES as _ref_token_blocklist,
            _extract_project_number_candidate,
        )

        # Same reference extraction as project list lookup. A loose combined regex used to
        # capture "name" from "what is project name … quotation no QSS…" because "project"
        # matched first and (no|number) was optional.
        ref = _extract_project_number_candidate(q)
        if ref:
            token = ref.strip()
            if token.lower() not in _ref_token_blocklist:
                entities["project_ref"] = token
    except Exception:
        pass

    m_customer = re.search(
        r"\bcustomer(?:\s+name)?\s*[:=\-]?\s*([A-Za-z0-9][A-Za-z0-9 .&_-]{1,79})\b",
        q,
        flags=re.IGNORECASE,
    )
    if m_customer:
        entities["customer_name"] = m_customer.group(1).strip(" ,.")

    status_map = {
        "active": ("active",),
        "quotation": ("quotation", "quoted", "quote"),
        "complete": ("complete", "completed"),
        "hold": ("hold", "on hold"),
        "cancelled": ("cancelled", "canceled"),
        "enquiry": ("enquiry", "inquiry"),
        "lost_order": ("lost order", "lost"),
    }
    status_hits: list[str] = []
    for canon, aliases in status_map.items():
        if any(re.search(rf"\b{re.escape(alias)}\b", q_low) for alias in aliases):
            status_hits.append(canon)
    if status_hits:
        entities["statuses"] = status_hits

    try:
        from backend.item_catalog_projects import parse_catalog_nos_from_message

        catalog_codes = parse_catalog_nos_from_message(q)
        if catalog_codes:
            entities["item_code"] = catalog_codes[0] if len(catalog_codes) == 1 else catalog_codes
    except Exception:
        pass
    if not entities.get("item_code"):
        m_item = re.search(
            r"\b(?:item|catalog|bom)\s*(?:code|no|number|id)\s*[:=\-]?\s*([A-Za-z0-9][A-Za-z0-9._\/-]{1,59})\b",
            q,
            flags=re.IGNORECASE,
        )
        if m_item:
            entities["item_code"] = m_item.group(1).strip()

    m_top = re.search(r"\btop\s+(\d{1,3})\b", q_low)
    if m_top:
        try:
            entities["top_n"] = max(1, min(100, int(m_top.group(1))))
        except Exception:
            pass
    return entities


def _plan_graph_requests(message: str, entities: dict[str, Any]) -> list[dict[str, Any]]:
    q = (message or "").lower()
    plans: list[dict[str, Any]] = []
    generic_multi_graph = bool(
        re.search(r"\bmultiple\b", q) and re.search(r"\b(graph|graphs|chart|charts)\b", q)
    )
    want_graph = bool(re.search(r"\b(graph|graphs|chart|charts|dashboard)\b", q))
    if not want_graph:
        return plans

    if generic_multi_graph or re.search(r"\b(status\s+distribution|status\s+breakdown|by\s+status)\b", q):
        plans.append({"metric": "status_distribution", "chart": "pie_or_bar"})
    if generic_multi_graph or re.search(r"\b(month|monthly|trend|month-wise|monthwise)\b", q):
        plans.append({"metric": "trend_by_month", "chart": "line"})
    if generic_multi_graph or re.search(r"\b(quoted\s+vs\s+actual|p\s*&\s*l|pnl|profit\s+and\s+loss)\b", q):
        plans.append({"metric": "quoted_vs_actual", "chart": "bar"})
    if generic_multi_graph or re.search(r"\b(top|highest)\b.*\b(margin|profit)\b", q):
        plans.append({"metric": "top_margin_projects", "chart": "bar", "top_n": entities.get("top_n", 5)})

    if not plans:
        plans.append({"metric": "status_distribution", "chart": "pie_or_bar"})
    return plans


def _detect_multi_actions(message: str) -> list[str]:
    q = (message or "").lower()
    if not q:
        return []
    try:
        from backend.po_operations import _has_po_context
    except Exception:
        def _has_po_context(msg: str) -> bool:  # type: ignore[misc]
            m = (msg or "").lower()
            return bool(re.search(PO_WORDS, m))
    has_pnl_intent = bool(re.search(r"\b(p\s*&\s*l|pnl|profit\s+and\s+loss)\b", q))
    has_quoted_vs_actual_intent = bool(
        re.search(r"\b(quoted|quotation|quote)\b", q)
        and re.search(r"\b(actual|current|realized|realised)\b", q)
    )
    actions: list[str] = []
    if _has_po_context(message) and re.search(PARTIAL_RECEIVED_WORDS, q):
        try:
            from backend.po_operations import _looks_like_po_documentation_question

            if not _looks_like_po_documentation_question(message):
                actions.append("po-partial-received")
        except Exception:
            actions.append("po-partial-received")
    elif _has_po_context(message) and re.search(PO_STATUS_LISTING_WORDS, q):
        try:
            from backend.po_operations import _looks_like_po_documentation_question

            if not _looks_like_po_documentation_question(message):
                actions.append("po-status-listing")
        except Exception:
            actions.append("po-status-listing")
    elif _has_po_context(message) and re.search(PENDING_WORDS, q):
        try:
            from backend.po_operations import _looks_like_po_documentation_question

            if not _looks_like_po_documentation_question(message):
                actions.append("po-pending")
        except Exception:
            actions.append("po-pending")
    if re.search(r"\b(p\s*&\s*l|pnl|profit\s+and\s+loss)\b", q):
        actions.append("project-pnl")
    # For "quoted vs actual graph" keep action on project-pnl only.
    if re.search(r"\b(graph|charts?|dashboard)\b", q) and not (has_pnl_intent or has_quoted_vs_actual_intent):
        actions.append("project-graph")
    # For P&L asks, project reference should feed project-pnl handler (not lookup API).
    if (
        re.search(r"\b(project\s*(number|no|id)|quotation)\b", q)
        and re.search(SHOW_WORDS, q)
        and not (has_pnl_intent or has_quoted_vs_actual_intent)
    ):
        actions.append("project-lookup")
    if re.search(r"\bprojects?\b", q) and re.search(LIST_WORDS, q):
        actions.append("project-list")
    if re.search(CREATE_WORDS, q):
        actions.append("project-create")
    try:
        from backend.project_list import _looks_like_project_info_lookup

        if _looks_like_project_info_lookup(message):
            actions.append("project-lookup")
    except Exception:
        pass
    if re.search(COPY_WORDS, q) and "project-lookup" not in actions:
        actions.append("project-copy")
    if re.search(r"\b(item|catalog|bom)\b", q):
        actions.append("item-catalog-projects")
    # preserve order, unique
    deduped: list[str] = []
    seen: set[str] = set()
    for action in actions:
        if action in seen:
            continue
        seen.add(action)
        deduped.append(action)
    return deduped


def _task_summary(
    action_type: str,
    entities: dict[str, Any],
    confidence: float,
    graph_plan: list[dict[str, Any]],


) -> dict[str, Any]:
    required = list(_ACTION_REQUIRED_ENTITIES.get(action_type, ()))
    missing = [name for name in required if not entities.get(name)]
    return {
        "action_type": action_type,
        "api_hint": _ACTION_API_HINTS.get(action_type),
        "confidence": max(0.0, min(1.0, confidence)),
        "required_entities": required,
        "missing_entities": missing,
        "ready_to_execute": len(missing) == 0,
        "graph_plan": graph_plan if action_type in ("project-graph", "project-pnl") else [],
    }   


# ---------------- HEURISTIC ---------------- #

def _heuristic_classify(message: str) -> dict[str, Any]:
    q = (message or "").strip().lower()

    if not q:
        return {"intent": "question", "action_type": None, "confidence": 0.0, "needs_clarification": False, "clarification_question": None}

    try:
        from backend.timesheet_operations import (
            _is_pto_user_wise_query,
            _is_weekly_project_wise_query,
            _is_weekly_user_wise_query,
        )

        if _is_pto_user_wise_query(message):
            return {"intent": "action", "action_type": "timesheet-pto-user-wise", "confidence": HIGH, "needs_clarification": False, "clarification_question": None}
        if _is_weekly_user_wise_query(message):
            return {"intent": "action", "action_type": "timesheet-weekly-user-wise", "confidence": HIGH, "needs_clarification": False, "clarification_question": None}
        if _is_weekly_project_wise_query(message):
            return {"intent": "action", "action_type": "timesheet-weekly-project-wise", "confidence": HIGH, "needs_clarification": False, "clarification_question": None}
    except Exception:
        pass

    if re.search(COUNT_WORDS, q):
        return {"intent": "question", "action_type": None, "confidence": MEDIUM, "needs_clarification": False, "clarification_question": None}
    if re.search(HELP_WORDS, q):
        return {"intent": "question", "action_type": None, "confidence": HIGH, "needs_clarification": False, "clarification_question": None}
    try:
        from backend.project_list import _looks_like_documentation_question

        if _looks_like_documentation_question(message or ""):
            return {
                "intent": "question",
                "action_type": None,
                "confidence": HIGH,
                "needs_clarification": False,
                "clarification_question": None,
            }
    except Exception:
        pass
    try:
        from backend.project_list import _detect_date_range_from_query, _looks_like_project_list_request

        if _detect_date_range_from_query(message or "") and _looks_like_project_list_request(message or ""):
            return {
                "intent": "action",
                "action_type": "project-list",
                "confidence": HIGH,
                "needs_clarification": False,
                "clarification_question": None,
            }
    except Exception:
        pass
    if _is_cost_or_pnl_information_question(q):
        return {"intent": "action", "action_type": "project-pnl", "confidence": HIGH, "needs_clarification": False, "clarification_question": None}

    try:
        from backend.po_operations import _has_po_context
    except Exception:
        def _has_po_context(msg: str) -> bool:  # type: ignore[misc]
            return bool(re.search(PO_WORDS, (msg or "").lower()))

    if _has_po_context(message) and re.search(PARTIAL_RECEIVED_WORDS, q):
        try:
            from backend.po_operations import _looks_like_po_documentation_question

            if _looks_like_po_documentation_question(message):
                return {
                    "intent": "question",
                    "action_type": None,
                    "confidence": HIGH,
                    "needs_clarification": False,
                    "clarification_question": None,
                }
        except Exception:
            pass
        return {"intent": "action", "action_type": "po-partial-received", "confidence": HIGH, "needs_clarification": False, "clarification_question": None}

    if _has_po_context(message) and re.search(PO_STATUS_LISTING_WORDS, q):
        try:
            from backend.po_operations import _looks_like_po_documentation_question

            if _looks_like_po_documentation_question(message):
                return {
                    "intent": "question",
                    "action_type": None,
                    "confidence": HIGH,
                    "needs_clarification": False,
                    "clarification_question": None,
                }
        except Exception:
            pass
        return {"intent": "action", "action_type": "po-status-listing", "confidence": HIGH, "needs_clarification": False, "clarification_question": None}

    if _has_po_context(message) and re.search(PENDING_WORDS, q):
        try:
            from backend.po_operations import _looks_like_po_documentation_question

            if _looks_like_po_documentation_question(message):
                return {
                    "intent": "question",
                    "action_type": None,
                    "confidence": HIGH,
                    "needs_clarification": False,
                    "clarification_question": None,
                }
        except Exception:
            pass
        return {"intent": "action", "action_type": "po-pending", "confidence": HIGH, "needs_clarification": False, "clarification_question": None}

    try:
        from backend.item_catalog_projects import _looks_like_item_catalog_usage_query

        if _looks_like_item_catalog_usage_query(message or ""):
            return {
                "intent": "action",
                "action_type": "item-catalog-projects",
                "confidence": HIGH,
                "needs_clarification": False,
                "clarification_question": None,
            }
    except Exception:
        pass

    if re.search(LOOKUP_WORDS, q) and (re.search(r"\b(show|display|find|lookup|search|dikhao)\b", q) or re.search(r"\b[a-z]{1,12}-\d{4,}-\d{3,}\b", q)):
        return {"intent": "action", "action_type": "project-lookup", "confidence": MEDIUM, "needs_clarification": False, "clarification_question": None}

    if re.search(SHOW_WORDS, q) and re.search(r"\bprojects?\b", q) and re.search(STATUS_WORDS, q):
        return {"intent": "action", "action_type": "project-lookup", "confidence": HIGH, "needs_clarification": False, "clarification_question": None}

    try:
        from backend.project_list import _looks_like_project_bom_configuration_question

        _bom_cfg_q = bool(_looks_like_project_bom_configuration_question(message or ""))
    except Exception:
        _bom_cfg_q = False
    if (
        re.search(r"\bprojects?\b", q)
        and re.search(LIST_WORDS, q)
        and not _bom_cfg_q
    ):
        return {"intent": "action", "action_type": "project-list", "confidence": MEDIUM, "needs_clarification": False, "clarification_question": None}


    if re.search(HOW_WORDS, q):
        return {"intent": "question", "action_type": None, "confidence": HIGH, "needs_clarification": False, "clarification_question": None}

    try:
        from backend.project_list import _looks_like_project_info_lookup

        if _looks_like_project_info_lookup(message or ""):
            return {
                "intent": "action",
                "action_type": "project-lookup",
                "confidence": HIGH,
                "needs_clarification": False,
                "clarification_question": None,
            }
    except Exception:
        pass

    try:
        from backend.project_list import (
            _looks_like_material_transfer_documentation_question,
            _looks_like_project_module_documentation_question,
        )

        if _looks_like_material_transfer_documentation_question(message or ""):
            return {
                "intent": "question",
                "action_type": None,
                "confidence": HIGH,
                "needs_clarification": False,
                "clarification_question": None,
            }
        if _looks_like_project_module_documentation_question(message or ""):
            return {
                "intent": "question",
                "action_type": None,
                "confidence": HIGH,
                "needs_clarification": False,
                "clarification_question": None,
            }
    except Exception:
        pass

    if re.search(COPY_WORDS, q):
        return {"intent": "action", "action_type": "project-copy", "confidence": HIGH, "needs_clarification": False, "clarification_question": None}

    if re.search(CREATE_WORDS, q):
        return {"intent": "action", "action_type": "project-create", "confidence": HIGH, "needs_clarification": False, "clarification_question": None}

    if re.search(GRAPH_WORDS, q):
        if _is_cost_or_pnl_information_question(q):
            return {"intent": "question", "action_type": None, "confidence": HIGH, "needs_clarification": False, "clarification_question": None}
        return {"intent": "action", "action_type": "project-graph", "confidence": MEDIUM, "needs_clarification": False, "clarification_question": None}

    return {"intent": "unclear", "action_type": None, "confidence": LOW, "needs_clarification": True, "clarification_question": "Do you want information or should I perform an action?"}


def _shape_for_action(action_type: str) -> str:
    if action_type == "project-list" or action_type == "project-lookup":
        return "project_table"
    if action_type == "project-graph":
        return "project_chart"
    if action_type in ("po-pending", "po-partial-received", "po-status-listing"):
        return "po_table"
    if action_type == "project-pnl":
        return "pnl_table"
    if action_type == "item-catalog-projects":
        return "item_catalog_table"
    if action_type in (
        "timesheet-pto-user-wise",
        "timesheet-weekly-user-wise",
        "timesheet-weekly-project-wise",
    ):
        return "timesheet_table"
    return "text"


def _candidate_actions_for_primary(action_type: str) -> list[str]:
    if action_type == "project-list":
        return ["project-list", "project-lookup"]
    if action_type == "project-lookup":
        return ["project-lookup", "project-list"]
    if action_type == "rag":
        return []
    return [action_type]


def _heuristic_plan_chat_route(
    message: str,
    requested_mode: str | None = None,
    agent_mode_flag: bool | None = None,
) -> dict[str, Any]:
    q = (message or "").strip()
    q_low = q.lower()
    classify = _heuristic_classify(q)
    action_type = str(classify.get("action_type") or "").strip().lower()

    mode = "agent" if bool(agent_mode_flag) or (requested_mode or "").strip().lower() == "agent" else "chat"
    if not action_type:
        action_type = "rag"

    # Strong imperative verbs should default to agent mode even without explicit flag.
    if mode != "agent" and re.search(
        r"\b(create|copy|clone|duplicate|run|execute|perform|do it|kar do|karo)\b",
        q_low,
    ):
        mode = "agent"

    # Guard: how-to / settings / BOM asks should stay in documentation flow.
    try:
        from backend.project_list import _looks_like_documentation_question

        if _looks_like_documentation_question(q) and not str(action_type or "").startswith("timesheet-"):
            action_type = "rag"
    except Exception:
        pass

    if action_type not in _ROUTE_ACTION_TYPES:
        action_type = "rag"

    confidence = float(classify.get("confidence") or 0.0)
    if action_type == "rag" and confidence < LOW:
        confidence = LOW

    return {
        "mode": mode,
        "primary_action": action_type,
        "action_candidates": _candidate_actions_for_primary(action_type),
        "response_shape": _shape_for_action(action_type),
        "confidence": max(0.0, min(1.0, confidence)),
    }


# ---------------- MAIN FUNCTION ---------------- #

_client: AsyncOpenAI | None = None


def _get_client():
    global _client
    if _client is None:
        settings = get_settings()
        _client = AsyncOpenAI(api_key=settings.openai_api_key, timeout=min(20.0, settings.openai_timeout_seconds))
    return _client


def _prefer_heuristic_intent(heuristic: dict[str, Any]) -> bool:
    """True when deterministic rules already resolve the ask with high confidence."""
    intent = str(heuristic.get("intent") or "").strip().lower()
    confidence = float(heuristic.get("confidence") or 0.0)
    if confidence < HIGH or heuristic.get("needs_clarification"):
        return False
    if intent == "question":
        return True
    action_type = str(heuristic.get("action_type") or "").strip()
    return intent == "action" and action_type in _ACTION_TYPES


async def classify_user_intent(message: str) -> dict[str, Any]:
    settings = get_settings()
    q = (message or "").strip()

    heuristic = _heuristic_classify(q)
    if not q:
        return heuristic

    # Prefer rule-based classification for clear list/lookup/create patterns so the
    # LLM cannot mark e.g. "active projects last 5 months" as unclear.
    if _prefer_heuristic_intent(heuristic):
        return heuristic

    if not (settings.openai_api_key or "").strip():
        return heuristic

    system_prompt = (
        "You are an intent classifier.\n"
        "Classify into: question, action, unclear.\n"
        "If action, choose one of: project-create, project-copy, project-graph, project-list, project-lookup, po-pending, po-partial-received, po-status-listing, project-pnl, item-catalog-projects, timesheet-pto-user-wise, timesheet-weekly-user-wise, timesheet-weekly-project-wise.\n"
        "Use item-catalog-projects when the user asks which projects use a BOM/catalog item (catalog number) or discount/disc price for that item.\n"
        "BOM how-to or setup (map project variables, BOM columns, spreadsheet mapping, extra fields in BOM) → question (documentation), never project-list.\n"
        "Bulk assign/link labor code, user, task, global settings, timesheet setup → question (documentation), never project-list.\n"
        "Cannot / not able / unable / error / not working in a module (e.g. select project in SO) → question (documentation), never project-list.\n"
        "Can/is/are policy or conceptual asks (e.g. can dummy items be reused across projects) → question (documentation), never project-list.\n"
        "Module workflow policy (e.g. can I create work order without selecting a project) → question (documentation), never project-list.\n"
        "Project module how-to (copy/create/delete/modify project, search/export project list, assign user/labor/task, notes, P&L, 360 view) → question (documentation), never project-create/project-copy/project-list.\n"
        "Transfer material / bulk material transfer between projects (MM) → question (documentation), never project-copy/project-create.\n"
        "Show/list/display projects with status and/or date window (e.g. active projects last 5 months) → action project-list, never unclear.\n"
        "Do not ask list-vs-details when the user already asked to show/list projects with filters.\n"
        "If message asks HOW or explanation → question.\n"
        "If message asks counts → question.\n"
        "If message asks cost comparison or PnL and needs data fetch → action project-pnl.\n"
        "Partially received orders/POs (with or without project/supplier filter) → action po-partial-received.\n"
        "Cancelled/active/complete/hold purchase orders (PO listing by status) → action po-status-listing.\n"
        "Pending orders/POs (with or without project/supplier/date filter) → action po-pending.\n"
        "Who receives / notification / email / alert / overdue report for PO → question (documentation), never po-pending.\n"
        "What is the complete flow from PO to GRN to MR / workflow explanation → question (documentation), never po-status-listing.\n"
        "If user clearly wants UI action → action.\n"
        "Use unclear only when the message is genuinely ambiguous between unrelated actions (e.g. create vs copy) with no clear signal.\n"
        "Return ONLY JSON with keys: intent, action_type, confidence, needs_clarification, clarification_question.\n"
    )

    for _ in range(2):
        try:
            client = _get_client()
            response = await client.chat.completions.create(
                model=getattr(settings, "openai_intent_model", None) or settings.openai_chat_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": q},
                ],
                temperature=0,
                max_tokens=150,
            )

            raw = response.choices[0].message.content or ""
            logger.debug(f"Intent raw response: {raw}")

            cleaned = _clean_json(raw)
            parsed = json.loads(cleaned)

            intent = parsed.get("intent", "").lower()
            action_type = parsed.get("action_type")
            confidence = float(parsed.get("confidence", 0.0))
            needs_clarification = bool(parsed.get("needs_clarification", False))
            clarification_question = parsed.get("clarification_question")

            if intent not in ("question", "action", "unclear"):
                return heuristic

            if intent != "action":
                action_type = None

            if intent == "unclear":
                # Prefer deterministic project-list/lookup over LLM "unclear".
                if _prefer_heuristic_intent(heuristic):
                    return heuristic
                needs_clarification = True
                if not clarification_question:
                    clarification_question = "Do you want information or should I perform an action?"
            else:
                clarification_question = None
                needs_clarification = False

            return {
                "intent": intent,
                "action_type": action_type,
                "confidence": max(0.0, min(1.0, confidence)),
                "needs_clarification": needs_clarification,
                "clarification_question": clarification_question,
            }

        except Exception:
            logger.exception("OpenAI failed, retrying...")

    return heuristic


async def plan_chat_route(
    message: str,
    requested_mode: str | None = None,
    agent_mode_flag: bool | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    q = (message or "").strip()
    fallback = _heuristic_plan_chat_route(q, requested_mode=requested_mode, agent_mode_flag=agent_mode_flag)
    if not q:
        return fallback
    if not (settings.openai_api_key or "").strip():
        return fallback

    system_prompt = (
        "You are a routing planner for QuotePlan chatbot.\n"
        "Return ONLY JSON with keys:\n"
        "mode, primary_action, action_candidates, response_shape, confidence.\n"
        "mode must be one of: chat, agent.\n"
        "primary_action must be one of: project-create, project-copy, project-graph, project-list, "
        "project-lookup, po-pending, po-partial-received, po-status-listing, project-pnl, item-catalog-projects, timesheet-pto-user-wise, timesheet-weekly-user-wise, timesheet-weekly-project-wise, rag.\n"
        "response_shape must be one of: text, project_table, project_chart, po_table, pnl_table, item_catalog_table, timesheet_table.\n"
        "action_candidates must be an ordered list of action names to try (0 to 3 items).\n"
        "Rules:\n"
        "- BOM setup/how-to, mapping variables, BOM columns, bulk assign/link labor or user, global settings, timesheet setup, documentation explanations -> primary_action rag, response_shape text.\n"
        "- Cannot / not able / unable / error / not working in a module (e.g. select project in SO) -> primary_action rag, response_shape text.\n"
        "- Can/is/are policy or conceptual asks (e.g. can dummy items be reused across projects) -> primary_action rag, response_shape text.\n"
        "- PTO used/taken/balance/remaining asks with user/year/date range -> timesheet-pto-user-wise.\n"
        "- weekly user-wise timesheet report asks -> timesheet-weekly-user-wise.\n"
        "- weekly project-wise timesheet report asks -> timesheet-weekly-project-wise.\n"
        "- 'how many/count' project status requests -> project-graph.\n"
        "- project/records/table/list/date-window -> project-list or project-lookup.\n"
        "- pending PO requests -> po-pending.\n"
        "- partially received PO requests -> po-partial-received.\n"
        "- cancelled/active/complete/hold PO listing -> po-status-listing.\n"
        "- quoted vs actual/profit and loss -> project-pnl.\n"
        "- catalog item usage across projects -> item-catalog-projects.\n"
        "- create/copy execution style asks -> mode agent.\n"
        "If unsure, prefer rag (do not trigger APIs unnecessarily).\n"
    )

    for _ in range(2):
        try:
            client = _get_client()
            response = await client.chat.completions.create(
                model=getattr(settings, "openai_intent_model", None) or settings.openai_chat_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "user",
                        "content": (
                            f"requested_mode={(requested_mode or '').strip().lower() or 'none'}\n"
                            f"agent_mode_flag={bool(agent_mode_flag)}\n"
                            f"message={q}"
                        ),
                    },
                ],
                temperature=0,
                max_tokens=220,
            )
            raw = response.choices[0].message.content or ""
            parsed = json.loads(_clean_json(raw))

            mode = str(parsed.get("mode") or "").strip().lower()
            primary_action = str(parsed.get("primary_action") or "").strip().lower()
            response_shape = str(parsed.get("response_shape") or "").strip().lower()
            confidence = float(parsed.get("confidence") or 0.0)
            action_candidates_raw = parsed.get("action_candidates")
            action_candidates: list[str] = []
            if isinstance(action_candidates_raw, list):
                for x in action_candidates_raw:
                    v = str(x or "").strip().lower()
                    if v in _ROUTE_ACTION_TYPES and v != "rag":
                        action_candidates.append(v)
            # De-duplicate while preserving order.
            deduped: list[str] = []
            seen: set[str] = set()
            for act in action_candidates:
                if act in seen:
                    continue
                seen.add(act)
                deduped.append(act)
            action_candidates = deduped[:3]

            if mode not in ("chat", "agent"):
                mode = fallback["mode"]
            if primary_action not in _ROUTE_ACTION_TYPES:
                primary_action = fallback["primary_action"]
            if response_shape not in (
                "text",
                "project_table",
                "project_chart",
                "po_table",
                "pnl_table",
                "item_catalog_table",
            ):
                response_shape = _shape_for_action(primary_action)
            if primary_action == "rag":
                action_candidates = []
            elif not action_candidates:
                action_candidates = _candidate_actions_for_primary(primary_action)

            return {
                "mode": mode,
                "primary_action": primary_action,
                "action_candidates": action_candidates,
                "response_shape": response_shape,
                "confidence": max(0.0, min(1.0, confidence)),
            }
        except Exception:
            logger.exception("Route planner failed, retrying with fallback...")

    return fallback


async def analyze_user_message(
    message: str,
    classified: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """High-level smart planning:
    - query/task/mixed detection
    - multi-action extraction
    - entity extraction
    - graph planning
    """
    classified = classified if isinstance(classified, dict) else await classify_user_intent(message)
    intent = str(classified.get("intent") or "unclear").strip().lower()
    confidence = float(classified.get("confidence") or 0.0)
    action_type = str(classified.get("action_type") or "").strip().lower()
    entities = _extract_entities(message)
    graph_plan = _plan_graph_requests(message, entities)
    multi_actions = _detect_multi_actions(message)

    if action_type and action_type not in multi_actions and action_type in _ACTION_TYPES:
        multi_actions.insert(0, action_type)
    multi_actions = [a for a in multi_actions if a in _ACTION_TYPES]
    if not multi_actions and action_type in _ACTION_TYPES:
        multi_actions = [action_type]

    task_summaries = [
        _task_summary(
            a,
            entities=entities,
            confidence=max(confidence - (0.05 * idx), LOW),
            graph_plan=graph_plan,
        )
        for idx, a in enumerate(multi_actions)
    ]

    intent_type = "unclear"
    if intent == "question":
        intent_type = "query"
    elif intent == "action":
        intent_type = "task"
    if intent == "action" and len(task_summaries) > 1:
        intent_type = "mixed"

    needs_clarification = bool(classified.get("needs_clarification"))
    clarification_question = classified.get("clarification_question")
    if confidence < MEDIUM:
        needs_clarification = True
        clarification_question = "Do you want information, or should I run an action?"

    return {
        "intent": intent,
        "intent_type": intent_type,
        "confidence": max(0.0, min(1.0, confidence)),
        "needs_clarification": needs_clarification,
        "clarification_question": clarification_question,
        "primary_action": task_summaries[0]["action_type"] if task_summaries else None,
        "tasks": task_summaries,
        "entities": entities,
        "graph_plan": graph_plan,
    }
