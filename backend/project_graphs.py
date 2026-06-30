"""Project Graphs: status/date filtered project counts for chatbot."""

from __future__ import annotations

from datetime import date, datetime
import json
import re
from urllib import error as urlerror
from urllib import request as urlrequest

from fastapi import HTTPException
from pydantic import BaseModel, Field

from backend.create_project import (
    API_KEY,
    Username,
    _build_qp_url,
    _error_detail,
    _get_quoteplan_auth,
    _quoteplan_project_list_url_for_page,
    _api_key,
    _instance_name,
    _username,
    require_quoteplan_permission_rest,
)
from backend.quoteplan_permissions import PERM_VIEW_PROJECT, PERMISSION_DENIED_VIEW_PROJECT
from backend.project_scope import (
    PROJECT_LIST_HISTORY_START,
    clamp_project_chatbot_date_range,
    extract_project_row_date,
    is_default_full_history_api_window,
)


def _to_int(value: object) -> int | None:
    """Safely parse integer-like values from API payloads."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    s = str(value).strip()
    if not s:
        return None
    if re.fullmatch(r"[+-]?\d+", s):
        try:
            return int(s)
        except Exception:
            return None
    return None


def _resolve_total_pages(qp_resp: dict) -> int | None:
    """Resolve total page count from QuotePlan payload with fallbacks."""
    # Primary keys seen in API responses.
    for key in ("totalPages", "total_pages", "pageCount", "pages"):
        v = _to_int(qp_resp.get(key))
        if v is not None and v > 0:
            return v

    # Fallback: derive from total records + records-per-page fields.
    total_records = _to_int(qp_resp.get("totalRecords"))
    display_records = _to_int(qp_resp.get("displayRecords"))
    if total_records is not None and display_records is not None and display_records > 0:
        return max(1, (total_records + display_records - 1) // display_records)
    return None

ALLOWED_PROJECT_STATUSES = (
    "active",
    "quotation",
    "complete",
    "lost_order",
    "hold",
    "cancelled",
    "enquiry",
)


class ProjectGraphsRequest(BaseModel):
    status: str
    date_from: str | None = None
    date_to: str | None = None
    customer_name: str | None = None
    domain_chatbot: str | None = None
    username_chatbot: str | None = None
    api_key_chatbot: str | None = None


class GraphSeriesItem(BaseModel):
    label: str
    value: int


class StatusPercentageItem(BaseModel):
    status: str
    label: str
    count: int
    percentage: float


class ProjectGraphsResponse(BaseModel):
    success: bool = True
    message: str
    status: str
    date_from: str | None = None
    date_to: str | None = None
    count: int
    total_records: int | None = None
    total_projects: int = 0
    requested_status_percentage: float = 0.0
    status_percentages: list[StatusPercentageItem] = Field(default_factory=list)
    series: list[GraphSeriesItem] = Field(default_factory=list)
    observed_date_from: str | None = None
    observed_date_to: str | None = None
    scanned_pages: int = 0
    total_pages: int = 0
    # Optional natural-language reply for the chatbot UI.
    answer: str | None = None


_PROJECT_COUNT_QUERY_HINTS = (
    "project",
    "projects",
    "status",
    "kitne",
    "kitane",
    "kitna",
    "how many",
    "count",
    "number of",
    "no of",
)
_STATUS_ALIASES: dict[str, tuple[str, ...]] = {
    "active": ("active", "running"),
    "quotation": ("quotation", "quote", "quoted"),
    "complete": ("complete", "completed", "done"),
    "lost_order": ("lost_order", "lost order", "lost"),
    "hold": ("hold", "on hold", "paused"),
    "cancelled": ("cancelled", "canceled", "cancel", "cancelled project"),
    "enquiry": ("enquiry", "inquiry", "enquire", "enquired"),
}
_STATUS_OUTPUT_LABELS: dict[str, str] = {
    "active": "active",
    "quotation": "quotation",
    "complete": "complete",
    "lost_order": "lost order",
    "hold": "hold",
    "cancelled": "cancelled",
    "enquiry": "enquiry",
}


def _normalize_status(status: str) -> str:
    return (status or "").strip().lower()


def canonical_project_status(raw: object) -> str | None:
    """Map QuotePlan status text to a canonical ALLOWED_PROJECT_STATUSES value, or None."""
    s = (str(raw or "").strip().lower())
    if not s:
        return None
    if s in ALLOWED_PROJECT_STATUSES:
        return s
    for canonical, aliases in _STATUS_ALIASES.items():
        for alias in aliases:
            a = str(alias).strip().lower()
            if s == a:
                return canonical
    return None


def _extract_project_date(row: dict) -> date | None:
    return extract_project_row_date(row)


def _extract_project_id(row: dict) -> str | None:
    """QuotePlan rows often expose a stable primary key under different names."""
    for key in ("id", "project_id", "projectId", "projectID"):
        if key in row:
            raw = row.get(key)
            if raw is None:
                continue
            s = str(raw).strip()
            if s:
                return s
    return None


def _extract_project_rows(qp_resp: dict) -> list[dict]:
    """Read project rows from QuotePlan payload across common key variants."""
    listing = qp_resp.get("project_listing")
    if isinstance(listing, list):
        return [row for row in listing if isinstance(row, dict)]
    details = qp_resp.get("projectDetails")
    if isinstance(details, list):
        return [row for row in details if isinstance(row, dict)]
    return []


def _parse_input_date(value: str | None, field_name: str) -> date | None:
    if value is None:
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{field_name} must be in YYYY-MM-DD format")


def _parse_query_date(raw: str | None) -> date | None:
    """Parse a date from user text.

    Supports:
      - YYYY-MM-DD
      - DD-MM-YYYY
      - DD/MM/YYYY
      - Common datetime strings (date part only)
    """
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    s = s.replace("Z", "").strip()
    candidates = (
        "%Y-%m-%d",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%d.%m.%Y",
    )
    for fmt in candidates:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s).date()
    except Exception:
        return None


def _detect_date_range_from_query(message: str) -> tuple[date, date] | None:
    """Delegate to project_list (single source of truth for NL date windows)."""
    from backend.project_list import _detect_date_range_from_query as _full_range

    return _full_range(message)


def _build_series(status: str, count: int) -> list[GraphSeriesItem]:
    return [GraphSeriesItem(label=status, value=count)]


def _round_pct(value: float) -> float:
    return round(value, 2)


def _build_pie_series_from_counts(counts: dict[str, int]) -> list[GraphSeriesItem]:
    items: list[GraphSeriesItem] = []
    for status in ALLOWED_PROJECT_STATUSES:
        value = int(counts.get(status, 0) or 0)
        if value < 0:
            value = 0
        label = _status_output_label(status)
        items.append(GraphSeriesItem(label=label, value=value))
    return items


def _looks_like_monthly_graph_query(message: str) -> bool:
    q = (message or "").strip().lower()
    if not q:
        return False
    # Status breakdown (pie/donut) must not be routed to month buckets; "last year"/"this year"
    # are date windows, not "chart axis = year" (bare \byear\b caused that false positive).
    if re.search(r"\b(pie|donut)\b", q):
        return False
    has_graph = bool(re.search(r"\b(graph|chart|bar)\b", q) or "ग्राफ" in q)
    has_month_axis_intent = bool(
        re.search(r"\b(month|months|monthwise|month-wise|monthly|quarter|trend)\b", q)
        or re.search(
            r"\b(yearly|year-wise|yearwise|per\s+year|by\s+year|each\s+year|year\s+on\s+year|yoy)\b",
            q,
        )
    )
    return has_graph and has_month_axis_intent


def _looks_like_stacked_monthly_query(message: str) -> bool:
    q = (message or "").strip().lower()
    if not q:
        return False
    return bool(
        re.search(r"\b(stack|stacked|status[-\s]*wise|status\s*wise|multi[-\s]*status)\b", q)
        or re.search(r"\b(active)\s*[/,]\s*(quotation|quote|quoted)\s*[/,]\s*(hold)\b", q)
    )


def _get_monthly_project_counts(
    body: ProjectGraphsRequest,
    statuses: set[str],
) -> dict[str, object]:
    """Return month-wise counts for bar-graph display."""
    statuses_norm = {_normalize_status(s) for s in statuses}
    statuses_norm = {s for s in statuses_norm if s in ALLOWED_PROJECT_STATUSES}
    if not statuses_norm:
        statuses_norm = set(ALLOWED_PROJECT_STATUSES)

    from_date = _parse_input_date(body.date_from, "date_from")
    to_date = _parse_input_date(body.date_to, "date_to")
    if (from_date is None) != (to_date is None):
        raise HTTPException(status_code=400, detail="Both date_from and date_to are required for date range filtering")
    if from_date is None:
        from_date, to_date = clamp_project_chatbot_date_range(PROJECT_LIST_HISTORY_START, date.today())
    else:
        if from_date > to_date:
            raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")
        from_date, to_date = clamp_project_chatbot_date_range(from_date, to_date)

    instance_name = _instance_name(body.domain_chatbot)
    username_header = _username(body.username_chatbot)
    api_key_header = _api_key(body.api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)
    require_quoteplan_permission_rest(auth.permissions, PERM_VIEW_PROJECT)
    token = auth.token
    customer_name_for_api = (body.customer_name or "").strip() or None
    headers = {
        "Authorization": "Bearer " + token,
        "Username": username_header or Username,
        "Key": api_key_header or API_KEY or "",
        "Accept": "application/json",
        "Api-Call": "Via_Chatbot",
    }

    monthly_counts: dict[str, int] = {}
    month_status_counts: dict[str, dict[str, int]] = {}
    observed_date_from: date | None = None
    observed_date_to: date | None = None
    scanned_pages = 0
    total_pages = 1
    page = 1

    while True:
        if page > 10000:
            raise HTTPException(status_code=502, detail=_error_detail("QuotePlan Project list pagination exceeded safe limit"))
        url = _quoteplan_project_list_url_for_page(
            page,
            instance_name=instance_name,
            date_from=from_date.isoformat(),
            date_to=to_date.isoformat(),
            customer_name=customer_name_for_api,
        )
        req = urlrequest.Request(url, data=None, method="GET", headers=headers)
        try:
            with urlrequest.urlopen(req, timeout=60) as resp:
                raw_body = resp.read().decode("utf-8")
        except urlerror.HTTPError as e:
            detail = e.read().decode("utf-8", errors="ignore") or str(e)
            raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan Project list failed: {detail}"))
        except Exception as e:
            raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan Project list error: {e}"))

        try:
            qp_resp = json.loads(raw_body) if raw_body else {}
        except json.JSONDecodeError:
            raise HTTPException(status_code=502, detail=_error_detail("QuotePlan Project list returned invalid JSON"))

        qp_status = (qp_resp.get("status") or "").lower()
        qp_code = str(qp_resp.get("code") or "")
        if qp_status != "success" or qp_code not in ("200", "201"):
            message = qp_resp.get("message") or "Failed to fetch projects."
            raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan error: {message}"))

        scanned_pages += 1
        total_pages_candidate = _resolve_total_pages(qp_resp)
        if total_pages_candidate is not None and total_pages_candidate > 0:
            total_pages = total_pages_candidate

        rows = _extract_project_rows(qp_resp)
        for row in rows:
            row_status = canonical_project_status((row or {}).get("status"))
            if not row_status or row_status not in statuses_norm:
                continue
            row_date = _extract_project_date(row)
            if row_date is None:
                continue
            if row_date < from_date or row_date > to_date:
                continue
            month_key = row_date.strftime("%Y-%m")
            monthly_counts[month_key] = int(monthly_counts.get(month_key, 0)) + 1
            bucket = month_status_counts.get(month_key)
            if not isinstance(bucket, dict):
                bucket = {}
                month_status_counts[month_key] = bucket
            bucket[row_status] = int(bucket.get(row_status, 0)) + 1
            if observed_date_from is None or row_date < observed_date_from:
                observed_date_from = row_date
            if observed_date_to is None or row_date > observed_date_to:
                observed_date_to = row_date

        if page >= total_pages:
            break
        page += 1

    month_items = []
    for mk in sorted(monthly_counts.keys()):
        y, m = mk.split("-")
        label = datetime(int(y), int(m), 1).strftime("%b %Y")
        counts_for_month = month_status_counts.get(mk) or {}
        month_items.append(
            {
                "label": label,
                "count": int(monthly_counts.get(mk, 0)),
                "status_counts": {s: int(counts_for_month.get(s, 0)) for s in sorted(statuses_norm)},
            }
        )

    return {
        "month_items": month_items,
        "statuses": sorted(statuses_norm),
        "date_from": from_date.isoformat(),
        "date_to": to_date.isoformat(),
        "observed_date_from": observed_date_from.isoformat() if observed_date_from else None,
        "observed_date_to": observed_date_to.isoformat() if observed_date_to else None,
        "scanned_pages": scanned_pages,
        "total_pages": total_pages,
        "api_customer_name": customer_name_for_api,
    }


def _build_status_percentages(counts: dict[str, int], total_projects: int) -> list[StatusPercentageItem]:
    items: list[StatusPercentageItem] = []
    for status in ALLOWED_PROJECT_STATUSES:
        count = int(counts.get(status, 0) or 0)
        percentage = _round_pct((count / total_projects) * 100.0) if total_projects > 0 else 0.0
        items.append(
            StatusPercentageItem(
                status=status,
                label=_status_output_label(status),
                count=count,
                percentage=percentage,
            )
        )
    return items


def _with_totals_and_percentages(payload: dict) -> dict:
    """Enrich project-count payload with total and status percentages."""
    if not isinstance(payload, dict):
        return payload
    items = payload.get("items") or []
    if not isinstance(items, list) or not items:
        payload["total_projects"] = 0
        payload["status_percentages"] = []
        payload["requested_status_percentage"] = 0.0
        return payload

    counts_by_status: dict[str, int] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        status = _normalize_status(str(item.get("status") or ""))
        if status not in ALLOWED_PROJECT_STATUSES:
            continue
        raw_count = item.get("count")
        try:
            count = int(raw_count)
        except Exception:
            count = 0
        counts_by_status[status] = max(0, count)

    inferred_total = sum(counts_by_status.values())
    existing_total_raw = payload.get("total_projects")
    try:
        existing_total = int(existing_total_raw) if existing_total_raw is not None else None
    except Exception:
        existing_total = None
    # Preserve externally computed total (all projects) when provided.
    total_projects = existing_total if (existing_total is not None and existing_total >= 0) else inferred_total
    status_percentages = []
    for status in ALLOWED_PROJECT_STATUSES:
        if status not in counts_by_status:
            continue
        count = counts_by_status[status]
        pct = _round_pct((count / total_projects) * 100.0) if total_projects > 0 else 0.0
        status_percentages.append(
            {
                "status": status,
                "label": _status_output_label(status),
                "count": count,
                "percentage": pct,
            }
        )
    payload["total_projects"] = total_projects
    existing_status_percentages = payload.get("status_percentages")
    if (
        isinstance(existing_status_percentages, list)
        and len(existing_status_percentages) > len(status_percentages)
    ):
        payload["status_percentages"] = existing_status_percentages
    else:
        payload["status_percentages"] = status_percentages
    if len(status_percentages) == 1:
        payload["requested_status_percentage"] = status_percentages[0]["percentage"]
    else:
        payload["requested_status_percentage"] = None
    return payload


def _normalize_for_match(text: str) -> str:
    normalized = re.sub(r"[^a-z0-9\s_]+", " ", (text or "").lower())
    return re.sub(r"\s+", " ", normalized).strip()


def _detect_status_from_query(message: str) -> str | None:
    normalized = _normalize_for_match(message)
    if not normalized:
        return None
    for canonical, aliases in _STATUS_ALIASES.items():
        for alias in aliases:
            alias_norm = _normalize_for_match(alias)
            if not alias_norm:
                continue
            if re.search(rf"\b{re.escape(alias_norm)}\b", normalized):
                return canonical
    return None


def _status_output_label(status: str) -> str:
    return _STATUS_OUTPUT_LABELS.get(status, status.replace("_", " "))


def _detect_statuses_from_query(message: str) -> set[str]:
    """Detect one-or-more project statuses from user text."""
    normalized = _normalize_for_match(message)
    statuses: set[str] = set()
    if not normalized:
        return statuses
    # "quotation no QSS000123" names a quotation document number, not the Quotation workflow status.
    normalized = re.sub(
        r"\b(?:quotation|quote|quotetion|quatation)\s+(?:no|number|#|id)\s+[a-z0-9][a-z0-9._-]{2,80}\b",
        " ",
        normalized,
        flags=re.IGNORECASE,
    )
    for canonical, aliases in _STATUS_ALIASES.items():
        for alias in aliases:
            alias_norm = _normalize_for_match(alias)
            if not alias_norm:
                continue
            if re.search(rf"\b{re.escape(alias_norm)}\b", normalized):
                statuses.add(canonical)
                break
    return statuses


def _extract_customer_name_for_api_filter(message: str) -> str | None:
    q = _normalize_for_match(message)
    if not q:
        return None
    patterns = (
        r"\bcustomer\s*[:\-]?\s*([a-z0-9][a-z0-9\s._&-]{1,80})",
        r"\bby\s+customer\s+([a-z0-9][a-z0-9\s._&-]{1,80})",
    )
    for pat in patterns:
        m = re.search(pat, q)
        if not m:
            continue
        name = (m.group(1) or "").strip(" -_.")
        name = re.split(
            r"\b(projects?|status|only|with|where|whose|between|from|to|last|this|month|year|week|details?)\b",
            name,
        )[0].strip(" -_.")
        if name:
            return name
    return None


def _get_project_status_counts(
    body: ProjectGraphsRequest,
    statuses: set[str],
) -> dict[str, object]:
    """Count projects for multiple statuses in a single QuotePlan scan.

    This prevents doing repeated full pagination scans when user asks for
    "all statuses" counts.
    """
    if not statuses:
        return {}

    # Validate / normalize once.
    statuses_norm = { _normalize_status(s) for s in statuses }
    statuses_norm = { s for s in statuses_norm if s in ALLOWED_PROJECT_STATUSES }
    if not statuses_norm:
        return { s: 0 for s in statuses }

    from_date = _parse_input_date(body.date_from, "date_from")
    to_date = _parse_input_date(body.date_to, "date_to")
    if (from_date is None) != (to_date is None):
        raise HTTPException(status_code=400, detail="Both date_from and date_to are required for date range filtering")
    if from_date is None:
        from_date, to_date = clamp_project_chatbot_date_range(PROJECT_LIST_HISTORY_START, date.today())
    else:
        if from_date > to_date:
            raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")
        from_date, to_date = clamp_project_chatbot_date_range(from_date, to_date)

    instance_name = _instance_name(body.domain_chatbot)
    username_header = _username(body.username_chatbot)
    api_key_header = _api_key(body.api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)
    require_quoteplan_permission_rest(auth.permissions, PERM_VIEW_PROJECT)
    token = auth.token
    customer_name_for_api = (body.customer_name or "").strip() or None
    headers = {
        "Authorization": "Bearer " + token,
        "Username": username_header or Username,
        "Key": api_key_header or API_KEY or "",
        "Accept": "application/json",
        "Api-Call": "Via_Chatbot",
    }

    counts: dict[str, int] = { s: 0 for s in statuses_norm }
    # Keep separate seen-project sets per status to match the behavior of
    # separate calls more closely.
    seen_project_ids_by_status: dict[str, set[str]] = { s: set() for s in statuses_norm }

    page = 1
    total_pages = 1
    total_records_val: int | None = None
    scanned_pages = 0
    observed_date_from: date | None = None
    observed_date_to: date | None = None

    while True:
        if page > 10000:
            raise HTTPException(status_code=502, detail=_error_detail("QuotePlan Project list pagination exceeded safe limit"))
        url = _quoteplan_project_list_url_for_page(
            page,
            instance_name=instance_name,
            date_from=from_date.isoformat(),
            date_to=to_date.isoformat(),
            customer_name=customer_name_for_api,
        )
        req = urlrequest.Request(url, data=None, method="GET", headers=headers)
        try:
            with urlrequest.urlopen(req, timeout=60) as resp:
                raw_body = resp.read().decode("utf-8")
        except urlerror.HTTPError as e:
            detail = e.read().decode("utf-8", errors="ignore") or str(e)
            raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan Project list failed: {detail}"))
        except Exception as e:
            raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan Project list error: {e}"))

        try:
            qp_resp = json.loads(raw_body) if raw_body else {}
        except json.JSONDecodeError:
            raise HTTPException(status_code=502, detail=_error_detail("QuotePlan Project list returned invalid JSON"))

        qp_status = (qp_resp.get("status") or "").lower()
        qp_code = str(qp_resp.get("code") or "")
        if qp_status != "success" or qp_code not in ("200", "201"):
            message = qp_resp.get("message") or "Failed to fetch projects."
            raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan error: {message}"))

        if total_records_val is None:
            total_records_candidate = _to_int(qp_resp.get("totalRecords"))
            if total_records_candidate is not None and total_records_candidate >= 0:
                total_records_val = total_records_candidate
        total_pages_candidate = _resolve_total_pages(qp_resp)
        if total_pages_candidate is not None and total_pages_candidate > 0:
            total_pages = total_pages_candidate

        scanned_pages += 1
        rows = _extract_project_rows(qp_resp)
        for row in rows:
            row_status = _normalize_status(str(row.get("status") or ""))
            if row_status not in statuses_norm:
                continue
            row_date = _extract_project_date(row)
            if from_date and to_date:
                if not row_date or row_date < from_date or row_date > to_date:
                    continue
            if row_date:
                if observed_date_from is None or row_date < observed_date_from:
                    observed_date_from = row_date
                if observed_date_to is None or row_date > observed_date_to:
                    observed_date_to = row_date
            project_id = _extract_project_id(row)
            if project_id:
                if project_id in seen_project_ids_by_status[row_status]:
                    continue
                seen_project_ids_by_status[row_status].add(project_id)
            counts[row_status] += 1

        if page >= total_pages:
            break
        page += 1

    return {
        "counts": counts,
        "total_records": total_records_val,
        "scanned_pages": scanned_pages,
        "total_pages": total_pages,
        "observed_date_from": observed_date_from.isoformat() if observed_date_from else None,
        "observed_date_to": observed_date_to.isoformat() if observed_date_to else None,
    }


def get_project_status_count_answer_from_query(
    message: str,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
) -> dict | None:
    """Return project-count data if message asks for project count, else None.

    NOTE: We return structured data (counts/items/date range) so the final
    user-facing wording can be generated dynamically (e.g., via OpenAI).
    """
    raw_msg = (message or "").strip()
    if not raw_msg:
        return None

    try:
        from backend.project_list import _looks_like_documentation_question

        if _looks_like_documentation_question(raw_msg):
            return None
    except Exception:
        pass

    normalized = _normalize_for_match(raw_msg)
    if not normalized:
        return None

    q_raw = raw_msg.lower()

    # Robust "count intent" detection (use raw text too so non-ASCII languages still work).
    count_intent = bool(
        re.search(r"\b(how\s+many|count|number\s+of|no\s+of|no\s+fo|no\.\s*of)\b", q_raw)
        or re.search(r"\bkitne\b|\bkitni\b|\bkitna\b|\bkitane\b|\bkitne\b", q_raw)
        or re.search(r"\bकितने\b|\bकितनी\b|\bकितना\b", q_raw)
    )
    graph_count_intent = bool(
        re.search(r"\b(graph|chart)\b", q_raw)
        or "ग्राफ" in q_raw
    )

    # Project term detection.
    has_project_term = bool(re.search(r"\bprojects?\b", q_raw) or re.search(r"\bprojects?\b", normalized))

    detected_statuses = _detect_statuses_from_query(raw_msg)
    customer_name_for_api = _extract_customer_name_for_api_filter(raw_msg)
    requested_statuses = set(detected_statuses)
    # "all projects" (every status), not "all active projects" (status-qualified phrase in how-to text).
    is_all_request = bool(
        re.search(r"\b(all|overall)\s+projects?\b", q_raw)
        or re.search(r"\bprojects?\s+(overall|in\s+total|total)\b", q_raw)
    ) and not re.search(
        r"\b(all|overall)\s+(active|quotation|quoted|complete|completed|hold|cancelled|canceled|enquiry|inquiry|lost)\s+projects?\b",
        q_raw,
    )
    if not requested_statuses or is_all_request:
        requested_statuses = set(ALLOWED_PROJECT_STATUSES)

    today = date.today()
    date_range = _detect_date_range_from_query(message)
    if date_range:
        raw_from, raw_to = date_range
        # Future-only created-date range should return 0 counts, not clamped "today" data.
        if raw_from > today and raw_to > today:
            items: list[dict] = []
            for s in ALLOWED_PROJECT_STATUSES:
                if s not in requested_statuses:
                    continue
                items.append({"status": s, "label": _status_output_label(s), "count": 0})
            payload = {
                "kind": "project_counts",
                "items": items,
                "date_from": raw_from.isoformat(),
                "date_to": raw_to.isoformat(),
                "observed_date_from": None,
                "observed_date_to": None,
                "scanned_pages": 0,
                "total_pages": 0,
                "total_projects": 0,
                "requested_status_percentage": 0.0,
                "status_percentages": [],
                "include_data_scope_note": False,
                "data_scope_note": None,
                "api_customer_name": customer_name_for_api,
            }
            return _with_totals_and_percentages(payload)
        date_from, date_to = clamp_project_chatbot_date_range(raw_from, raw_to)
    else:
        date_from, date_to = clamp_project_chatbot_date_range(PROJECT_LIST_HISTORY_START, today)

    # Treat month-wise graph wording as a strong signal even if date parsing misses.
    # This avoids falling back to pie-style status distribution payloads.
    monthly_graph_intent = _looks_like_monthly_graph_query(raw_msg)
    # If user asks month-wise graph for multiple statuses (e.g. active + quotation + complete),
    # default to stacked view so each status count is visible.
    stacked_monthly_intent = _looks_like_stacked_monthly_query(raw_msg) or (
        monthly_graph_intent and len(requested_statuses) > 1
    )

    # Status mix for a period (e.g. "status breakdown last month") → same count pipeline as "how many".
    explicit_status_breakdown = bool(
        date_range
        and re.search(
            r"\b(status\s+breakdown|status\s+distribution|each\s+status|per\s+status|every\s+status)\b",
            q_raw,
            flags=re.IGNORECASE,
        )
    )
    if explicit_status_breakdown:
        count_intent = True

    include_data_scope_note = False
    data_scope_note = None

    # Only proceed if it looks like user is asking for "count of projects".
    # (Avoid running counts for informational queries like "what are active projects?")
    allow_graph_query_for_specific_status = graph_count_intent and bool(detected_statuses)
    # Generic "show pie graph/chart of projects" (no status, no count word) → status-distribution
    # graph across all statuses. Keep how-to phrasing ("how to show a graph") in documentation/RAG.
    how_to_intent = bool(
        re.search(
            r"\b(how|kaise|kese|कैसे|steps?|process|procedure|guide|tutorial|explain|walk\s+me\s+through)\b",
            q_raw,
        )
    )
    allow_generic_graph_query = graph_count_intent and has_project_term and not how_to_intent
    if not has_project_term or (
        not count_intent
        and not is_all_request
        and not allow_graph_query_for_specific_status
        and not allow_generic_graph_query
    ):
        if monthly_graph_intent and has_project_term:
            pass
        else:
            # Allow "all projects" without explicit "count" words (e.g. "all projects")
            return None

    try:
        if monthly_graph_intent:
            monthly_statuses = set(requested_statuses)
            if not monthly_statuses and stacked_monthly_intent:
                monthly_statuses = {"active", "quotation", "hold"}
            month_data = _get_monthly_project_counts(
                ProjectGraphsRequest(
                    status="active",
                    date_from=date_from.isoformat(),
                    date_to=date_to.isoformat(),
                    customer_name=customer_name_for_api,
                    domain_chatbot=domain_chatbot,
                    username_chatbot=username_chatbot,
                    api_key_chatbot=api_key_chatbot,
                ),
                monthly_statuses,
            )
            month_items = month_data.get("month_items") if isinstance(month_data, dict) else []
            month_items = month_items if isinstance(month_items, list) else []
            total_count = 0
            for it in month_items:
                try:
                    total_count += int((it or {}).get("count") or 0)
                except Exception:
                    continue
            kind = "project_monthly_stacked_counts" if stacked_monthly_intent else "project_monthly_counts"
            return {
                "kind": kind,
                "title": "Month-wise Project Trend",
                "month_items": month_items,
                "statuses": month_data.get("statuses") if isinstance(month_data, dict) else [],
                "items": [{"status": "monthly", "label": "monthly", "count": total_count}],
                "date_from": month_data.get("date_from"),
                "date_to": month_data.get("date_to"),
                "observed_date_from": month_data.get("observed_date_from"),
                "observed_date_to": month_data.get("observed_date_to"),
                "scanned_pages": month_data.get("scanned_pages"),
                "total_pages": month_data.get("total_pages"),
                "api_customer_name": month_data.get("api_customer_name"),
                "answer": (
                    f"Here is your month-wise project {'stacked ' if stacked_monthly_intent else ''}bar graph "
                    f"from {month_data.get('date_from')} to {month_data.get('date_to')}."
                ),
            }

        # Fast path for single-status: reuse existing implementation.
        if len(requested_statuses) == 1:
            status = next(iter(requested_statuses))
            data = get_project_graphs(
                ProjectGraphsRequest(
                    status=status,
                    date_from=date_from.isoformat(),
                    date_to=date_to.isoformat(),
                    customer_name=customer_name_for_api,
                    domain_chatbot=domain_chatbot,
                    username_chatbot=username_chatbot,
                    api_key_chatbot=api_key_chatbot,
                )
            )
            label = _status_output_label(status)
            wants_pie_focus = bool(re.search(r"\bpie\b", q_raw))
            show_chart = bool(
                graph_count_intent
                or allow_graph_query_for_specific_status
                or allow_generic_graph_query
            )
            # Single-status graph asks (e.g. "graph for all active projects") need pie_focus
            # so the UI can render selected status vs remaining even with one items[] row.
            use_pie_focus = bool(show_chart and (wants_pie_focus or graph_count_intent))
            payload = {
                "kind": "project_counts",
                "items": [{"status": status, "label": label, "count": data.count}],
                "date_from": data.date_from,
                "date_to": data.date_to,
                "observed_date_from": data.observed_date_from,
                "observed_date_to": data.observed_date_to,
                "scanned_pages": data.scanned_pages,
                "total_pages": data.total_pages,
                "total_projects": data.total_projects,
                "requested_status_percentage": data.requested_status_percentage,
                "status_percentages": [item.model_dump() for item in data.status_percentages],
                "include_data_scope_note": include_data_scope_note,
                "data_scope_note": data_scope_note,
                "show_chart": show_chart,
                "chart_style": ("pie_focus" if use_pie_focus else "distribution") if show_chart else "",
                "status": status,
                "count": data.count,
                "series": [
                    {"label": item.label, "value": int(item.value)}
                    for item in (data.series or [])
                    if int(item.value or 0) > 0
                ],
            }
            return _with_totals_and_percentages(payload)

        counts_result = _get_project_status_counts(
            ProjectGraphsRequest(
                # status field is required by the model, but we ignore it here.
                status="active",
                date_from=date_from.isoformat(),
                date_to=date_to.isoformat(),
                customer_name=customer_name_for_api,
                domain_chatbot=domain_chatbot,
                username_chatbot=username_chatbot,
                api_key_chatbot=api_key_chatbot,
            ),
            requested_statuses,
        )
        counts = counts_result.get("counts") if isinstance(counts_result, dict) else {}
        if not isinstance(counts, dict):
            counts = {}

        items: list[dict] = []
        for s in ALLOWED_PROJECT_STATUSES:
            if s not in requested_statuses:
                continue
            label = _status_output_label(s)
            items.append({"status": s, "label": label, "count": counts.get(s, 0)})

        show_chart = bool(graph_count_intent or allow_generic_graph_query or len(items) >= 2)
        payload = {
            "kind": "project_counts",
            "items": items,
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "observed_date_from": counts_result.get("observed_date_from") if isinstance(counts_result, dict) else None,
            "observed_date_to": counts_result.get("observed_date_to") if isinstance(counts_result, dict) else None,
            "scanned_pages": counts_result.get("scanned_pages") if isinstance(counts_result, dict) else None,
            "total_pages": counts_result.get("total_pages") if isinstance(counts_result, dict) else None,
            "include_data_scope_note": include_data_scope_note,
            "data_scope_note": data_scope_note,
            "api_customer_name": customer_name_for_api,
            "show_chart": show_chart,
            "chart_style": "distribution" if show_chart else "",
            "series": [
                {"label": _status_output_label(s), "value": int(counts.get(s, 0) or 0)}
                for s in ALLOWED_PROJECT_STATUSES
                if s in requested_statuses and int(counts.get(s, 0) or 0) > 0
            ],
        }
        return _with_totals_and_percentages(payload)
    except HTTPException as e:
        if e.status_code == 403:
            return {"kind": "permission_denied", "message": PERMISSION_DENIED_VIEW_PROJECT}
        raise


def get_project_graphs(body: ProjectGraphsRequest) -> ProjectGraphsResponse:
    status = _normalize_status(body.status)
    if status not in ALLOWED_PROJECT_STATUSES:
        allowed = ", ".join(ALLOWED_PROJECT_STATUSES)
        raise HTTPException(status_code=400, detail=f"Invalid status. Allowed values: {allowed}")

    today = date.today()
    from_date = _parse_input_date(body.date_from, "date_from")
    to_date = _parse_input_date(body.date_to, "date_to")
    if (from_date is None) != (to_date is None):
        raise HTTPException(status_code=400, detail="Both date_from and date_to are required for date range filtering")
    if from_date is None:
        from_date, to_date = clamp_project_chatbot_date_range(PROJECT_LIST_HISTORY_START, today)
    else:
        if from_date > to_date:
            raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")
        if from_date > today and to_date > today:
            return ProjectGraphsResponse(
                success=True,
                message=f"Total {status} projects between {from_date.isoformat()} and {to_date.isoformat()}: 0",
                status=status,
                date_from=from_date.isoformat(),
                date_to=to_date.isoformat(),
                count=0,
                total_records=0,
                total_projects=0,
                requested_status_percentage=0.0,
                status_percentages=_build_status_percentages({s: 0 for s in ALLOWED_PROJECT_STATUSES}, 0),
                series=_build_pie_series_from_counts({s: 0 for s in ALLOWED_PROJECT_STATUSES}),
                observed_date_from=None,
                observed_date_to=None,
                scanned_pages=0,
                total_pages=0,
            )
        from_date, to_date = clamp_project_chatbot_date_range(from_date, to_date)

    instance_name = _instance_name(body.domain_chatbot)
    username_header = _username(body.username_chatbot)
    api_key_header = _api_key(body.api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)
    require_quoteplan_permission_rest(auth.permissions, PERM_VIEW_PROJECT)
    token = auth.token
    customer_name_for_api = (body.customer_name or "").strip() or None
    headers = {
        "Authorization": "Bearer " + token,
        "Username": username_header or Username,
        "Key": api_key_header or API_KEY or "",
        "Accept": "application/json",
        "Api-Call": "Via_Chatbot",
    }

    all_status_counts: dict[str, int] = {s: 0 for s in ALLOWED_PROJECT_STATUSES}
    seen_project_ids_by_status: dict[str, set[str]] = {s: set() for s in ALLOWED_PROJECT_STATUSES}
    seen_all_project_ids: set[str] = set()
    total_projects = 0
    total_records_val: int | None = None
    page = 1
    total_pages = 1
    scanned_pages = 0
    observed_date_from: date | None = None
    observed_date_to: date | None = None

    while True:
        if page > 10000:
            raise HTTPException(status_code=502, detail=_error_detail("QuotePlan Project list pagination exceeded safe limit"))
        url = _quoteplan_project_list_url_for_page(
            page,
            instance_name=instance_name,
            date_from=from_date.isoformat(),
            date_to=to_date.isoformat(),
            customer_name=customer_name_for_api,
        )
        req = urlrequest.Request(url, data=None, method="GET", headers=headers)
        try:
            with urlrequest.urlopen(req, timeout=60) as resp:
                raw_body = resp.read().decode("utf-8")
        except urlerror.HTTPError as e:
            detail = e.read().decode("utf-8", errors="ignore") or str(e)
            raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan Project list failed: {detail}"))
        except Exception as e:
            raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan Project list error: {e}"))

        try:
            qp_resp = json.loads(raw_body) if raw_body else {}
        except json.JSONDecodeError:
            raise HTTPException(status_code=502, detail=_error_detail("QuotePlan Project list returned invalid JSON"))

        qp_status = (qp_resp.get("status") or "").lower()
        qp_code = str(qp_resp.get("code") or "")
        if qp_status != "success" or qp_code not in ("200", "201"):
            message = qp_resp.get("message") or "Failed to fetch projects."
            raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan error: {message}"))

        if total_records_val is None:
            total_records_candidate = _to_int(qp_resp.get("totalRecords"))
            if total_records_candidate is not None and total_records_candidate >= 0:
                total_records_val = total_records_candidate
        total_pages_candidate = _resolve_total_pages(qp_resp)
        if total_pages_candidate is not None and total_pages_candidate > 0:
            total_pages = total_pages_candidate

        scanned_pages += 1
        rows = _extract_project_rows(qp_resp)
        for row in rows:
            row_status = _normalize_status(str(row.get("status") or ""))
            row_date = _extract_project_date(row)
            if from_date and to_date:
                if not row_date or row_date < from_date or row_date > to_date:
                    continue
            if row_date:
                if observed_date_from is None or row_date < observed_date_from:
                    observed_date_from = row_date
                if observed_date_to is None or row_date > observed_date_to:
                    observed_date_to = row_date
            project_id = _extract_project_id(row)
            if project_id:
                if project_id not in seen_all_project_ids:
                    seen_all_project_ids.add(project_id)
                    total_projects += 1
            else:
                total_projects += 1
            if row_status not in all_status_counts:
                continue
            if project_id:
                if project_id in seen_project_ids_by_status[row_status]:
                    continue
                seen_project_ids_by_status[row_status].add(project_id)
            all_status_counts[row_status] += 1

        if page >= total_pages:
            break
        page += 1

    matched_count = all_status_counts.get(status, 0)
    requested_status_percentage = (
        _round_pct((matched_count / total_projects) * 100.0) if total_projects > 0 else 0.0
    )
    date_from_out = from_date.isoformat() if from_date else None
    date_to_out = to_date.isoformat() if to_date else None
    if date_from_out and date_to_out:
        if (
            is_default_full_history_api_window(date_from_out, date_to_out)
            and observed_date_from
            and observed_date_to
        ):
            message = (
                f"Total {status} projects based on records from "
                f"{observed_date_from.isoformat()} to {observed_date_to.isoformat()}: {matched_count}"
            )
        else:
            message = (
                f"Total {status} projects between {date_from_out} and {date_to_out}: {matched_count}"
            )
    else:
        message = f"Total {status} projects: {matched_count}"

    return ProjectGraphsResponse(
        success=True,
        message=message,
        status=status,
        date_from=date_from_out,
        date_to=date_to_out,
        count=matched_count,
        total_records=total_records_val,
        total_projects=total_projects,
        requested_status_percentage=requested_status_percentage,
        status_percentages=_build_status_percentages(all_status_counts, total_projects),
        series=_build_pie_series_from_counts(all_status_counts),
        observed_date_from=observed_date_from.isoformat() if observed_date_from else None,
        observed_date_to=observed_date_to.isoformat() if observed_date_to else None,
        scanned_pages=scanned_pages,
        total_pages=total_pages,
    )

