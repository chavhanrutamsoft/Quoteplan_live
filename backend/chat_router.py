"""Central agent vs RAG routing for /api/chat."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from backend.intent_classifier import classify_user_intent

RouteName = Literal[
    "rag",
    "timesheet",
    "project_graph",
    "project_list",
    "project_lookup",
    "project_pnl",
    "item_catalog",
    "project_create",
    "po",
]


@dataclass(frozen=True)
class ChatRouteDecision:
    route: RouteName
    preferred_action: str | None
    reason: str
    is_doc_question: bool = False
    is_method_followup: bool = False


def _looks_like_project_count_query(message: str) -> bool:
    from backend.project_list import _mentions_live_project_entity

    q = (message or "").lower()
    return bool(
        _mentions_live_project_entity(message)
        and (
            re.search(r"\b(how\s+many|count|number\s+of|no\s+of)\b", q)
            or re.search(r"\bkitne\b|\bkitni\b|\bkitna\b", q)
            or re.search(r"\bकितने\b|\bकितनी\b|\bकितना\b", q)
        )
    )


def _is_timesheet_live_query(message: str) -> bool:
    try:
        from backend.timesheet_operations import (
            _is_pto_user_wise_query,
            _is_weekly_project_wise_query,
            _is_weekly_user_wise_query,
        )

        return bool(
            _is_pto_user_wise_query(message)
            or _is_weekly_user_wise_query(message)
            or _is_weekly_project_wise_query(message)
        )
    except Exception:
        return False


def _resolve_preferred_action(message: str, intent_action: str) -> str:
    """Map message + classifier output to a concrete agent action id."""
    preferred_action = (intent_action or "").strip().lower()
    m = message.lower()

    # Classifier/LLM sometimes labels feature-explanation P&L asks as project-pnl.
    # Keep live route only when the ask is actually a live data fetch.
    if preferred_action == "project-pnl":
        try:
            from backend.intent_classifier import _is_cost_or_pnl_information_question

            if not _is_cost_or_pnl_information_question(m):
                preferred_action = ""
        except Exception:
            pass

    try:
        from backend.timesheet_operations import (
            _is_pto_user_wise_query,
            _is_weekly_project_wise_query,
            _is_weekly_user_wise_query,
        )

        if _is_pto_user_wise_query(message):
            return "timesheet-pto-user-wise"
        if _is_weekly_user_wise_query(message):
            return "timesheet-weekly-user-wise"
        if _is_weekly_project_wise_query(message):
            return "timesheet-weekly-project-wise"
    except Exception:
        pass

    try:
        from backend.item_catalog_projects import _looks_like_item_catalog_usage_query
        from backend.project_list import _looks_like_documentation_question

        if (
            _looks_like_item_catalog_usage_query(message)
            and not _looks_like_documentation_question(message)
        ):
            return "item-catalog-projects"
    except Exception:
        pass

    try:
        from backend.po_operations import (
            _is_partial_received_po_query,
            _is_pending_po_query,
            _is_po_status_listing_query,
        )

        if _is_partial_received_po_query(message):
            return "po-partial-received"
        if _is_po_status_listing_query(message):
            return "po-status-listing"
        if _is_pending_po_query(message):
            return "po-pending"
    except Exception:
        pass

    if _looks_like_project_count_query(message):
        preferred_action = "project-graph"
    else:
        is_explicit_graph = bool(re.search(r"\b(graph|chart)\b", m) or "ग्राफ" in m)
        from backend.project_list import _mentions_live_project_entity

        looks_like_show_records = bool(
            re.search(r"\b(show|shown|display|find|lookup|search|dikhao|dikhaiye|dikhaao)\b", m)
            and _mentions_live_project_entity(message)
        )
        has_customer_or_status = bool(
            re.search(r"\bcustomer\b", m)
            or re.search(r"\b(active|quotation|quoted|complete|hold|cancelled|enquiry|lost)\b", m)
        )
        if (
            preferred_action == "project-graph"
            and looks_like_show_records
            and has_customer_or_status
            and not is_explicit_graph
        ):
            preferred_action = "project-lookup"

    if not preferred_action:
        if re.search(r"\b(po|purchase\s*orders?)\b", m) and re.search(r"\bpending\b", m):
            preferred_action = "po-pending"
        elif re.search(r"\b(po|purchase\s*orders?)\b", m) and re.search(
            r"\b(cancelled|canceled|active|complete|completed|hold)\b", m
        ):
            preferred_action = "po-status-listing"
        elif re.search(r"\bpartial(?:ly)?\s*(?:received|recv(?:eived)?)\b", m) and re.search(
            r"\b(po|pos|purchase\s*orders?|orders?)\b", m
        ):
            preferred_action = "po-partial-received"
        elif "pto" in m or re.search(r"\b(timesheet|time\s*sheet|time\s*tracking)\b", m):
            if re.search(r"\b(project[-\s]*wise|projectwise)\b", m):
                preferred_action = "timesheet-weekly-project-wise"
            elif re.search(r"\b(user[-\s]*wise|userwise|employee[-\s]*wise|employeewise)\b", m):
                preferred_action = "timesheet-weekly-user-wise"
            else:
                preferred_action = "timesheet-pto-user-wise"
        elif re.search(r"\b(p\s*&\s*l|pnl|profit\s+and\s+loss)\b", m):
            try:
                from backend.intent_classifier import _is_cost_or_pnl_information_question
                from backend.project_list import _looks_like_documentation_question

                # Only force live P&L when it is truly a live fetch (ref / show-list), not feature docs.
                if (
                    not _looks_like_documentation_question(message)
                    and _is_cost_or_pnl_information_question(m)
                ):
                    preferred_action = "project-pnl"
            except Exception:
                preferred_action = "project-pnl"
        elif re.search(r"\b(project\s*(number|no|id)|quotation\s*(?:no|number|#))\b", m) and not re.search(
            r"\b(offer\s+letter|bom|method\s*[1-9]|generate\s+(?:an?\s+)?(?:offer|quotation))\b",
            m,
        ):
            try:
                from backend.po_operations import _is_pending_po_query

                if not _is_pending_po_query(message):
                    preferred_action = "project-lookup"
            except Exception:
                preferred_action = "project-lookup"
        elif re.search(r"\bprojects?\b", m) and re.search(r"\b(list|table|records?|rows?)\b", m):
            preferred_action = "project-list"

    return preferred_action or ""


def _route_name_from_action(action: str) -> RouteName:
    if action.startswith("timesheet-"):
        return "timesheet"
    if action == "project-graph":
        return "project_graph"
    if action == "project-list":
        return "project_list"
    if action == "project-lookup":
        return "project_lookup"
    if action == "project-pnl":
        return "project_pnl"
    if action == "item-catalog-projects":
        return "item_catalog"
    if action == "project-create":
        return "project_create"
    if action in ("po-pending", "po-partial-received", "po-status-listing"):
        return "po"
    return "rag"


async def resolve_chat_route(
    message: str,
    *,
    previous_bot_answer: str | None = None,
    previous_user_question: str | None = None,
    is_agent_mode: bool = False,
) -> ChatRouteDecision:
    """Decide whether to answer from docs (RAG) or a live QuotePlan agent/API handler."""
    msg = (message or "").strip()
    if not msg:
        return ChatRouteDecision(route="rag", preferred_action=None, reason="empty")

    is_timesheet_live = _is_timesheet_live_query(msg)

    try:
        from backend.rag import looks_like_method_selection

        is_method_followup = bool(looks_like_method_selection(msg, previous_bot_answer))
    except Exception:
        is_method_followup = False

    if is_method_followup:
        return ChatRouteDecision(
            route="rag",
            preferred_action=None,
            reason="method_followup",
            is_method_followup=True,
        )

    try:
        from backend.project_list import _looks_like_documentation_question

        is_doc_question = bool(_looks_like_documentation_question(msg)) and not is_timesheet_live
    except Exception:
        is_doc_question = False

    if is_doc_question:
        return ChatRouteDecision(
            route="rag",
            preferred_action=None,
            reason="documentation",
            is_doc_question=True,
        )

    intent_result = await classify_user_intent(msg)
    preferred_action = _resolve_preferred_action(
        msg, str(intent_result.get("action_type") or "")
    )

    if is_agent_mode and preferred_action in ("", "project-create"):
        try:
            from backend.project_list import _looks_like_documentation_question

            if not _looks_like_documentation_question(msg):
                return ChatRouteDecision(
                    route="project_create",
                    preferred_action="project-create",
                    reason="agent_mode_create",
                )
        except Exception:
            return ChatRouteDecision(
                route="project_create",
                preferred_action="project-create",
                reason="agent_mode_create",
            )

    if preferred_action:
        return ChatRouteDecision(
            route=_route_name_from_action(preferred_action),
            preferred_action=preferred_action,
            reason="agent_action",
        )

    return ChatRouteDecision(route="rag", preferred_action=None, reason="default_rag")
