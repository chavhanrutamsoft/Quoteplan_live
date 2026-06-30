"""Project P&L (quoted vs actual costs) for chatbot.

This module is intentionally self-contained so it can be imported later by
`backend/main.py` without modifying existing files now.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlencode

from fastapi import HTTPException
from pydantic import BaseModel, Field

from backend.create_project import (
    API_KEY,
    Username,
    _api_key,
    _error_detail,
    _get_quoteplan_auth,
    _instance_name,
    _username,
    require_quoteplan_permission_rest,
)
from backend.quoteplan_permissions import (
    PERM_SHOW_P_AND_L,
    PERM_VIEW_PROJECT_PNL_REPORT,
    PERMISSION_DENIED_PNL,
)

logger = logging.getLogger(__name__)


# QuotePlan P&L API example (user-provided):
#   https://quoteplan.net/{{instance}}/qp_api/project/project_pnl
#
# Other QuotePlan calls in this repo use quoteplan.net; to be resilient we try:
#   - quoteplan.net first
#   - then quoteplan.net as fallback
_QP_PNL_ENDPOINT = "/project/project_pnl"


def _http_exception_detail_text(e: HTTPException) -> str:
    try:
        return str(getattr(e, "detail", "") or "").strip().lower()
    except Exception:
        return ""


def _quoteplan_message_indicates_no_records(message: str) -> bool:
    msg = str(message or "").strip().lower()
    if not msg:
        return False
    return (
        "no records" in msg
        or "record not found" in msg
        or "no record found" in msg
        or "no data found" in msg
        or "not found" in msg
    )


def _is_no_records_error(e: HTTPException) -> bool:
    d = _http_exception_detail_text(e)
    return _quoteplan_message_indicates_no_records(d)


def _is_auth_error(e: HTTPException) -> bool:
    d = _http_exception_detail_text(e)
    return (
        "invalid credentials" in d
        or "unauthorized" in d
        or "authentication" in d
        or "forbidden" in d
    )


class ProjectPnlRequest(BaseModel):
    """Input for the QuotePlan project_pnl client."""

    limit: int = 50
    page: int = 1
    id: int | None = None
    status: str | None = None
    date_from: str | None = Field(default=None, alias="from")
    date_to: str | None = Field(default=None, alias="to")
    project_name: str | None = None
    customer_name: str | None = None

    # Chatbot auth context (forwarded from backend/main.py later)
    domain_chatbot: str | None = None
    username_chatbot: str | None = None
    api_key_chatbot: str | None = None


class ProjectPnlResponse(BaseModel):
    success: bool = True
    message: str
    project_details: list[dict[str, Any]] = Field(default_factory=list)
    total_pages: int | None = None
    current_page: int | None = None


_PROJECT_NUMBER_LIKE_RE = re.compile(r"\b[A-Za-z]{1,12}-\d{4,}-\d{3,}\b")

# Keys to try when matching a user-supplied reference token.
_PROJECT_REFERENCE_KEYS = (
    "project_no",
    "projectNo",
    "project_number",
    "projectNumber",
    "quotation_no",
    "quotationNo",
    "quotation_number",
    "quotationNumber",
    "id",
    "project_id",
    "projectId",
)


def _normalize_project_pnl_query_text(message: str) -> str:
    """Normalize common noisy spellings so intent/reference extraction is tolerant."""
    q = (message or "").strip()
    if not q:
        return ""
    normalized = q
    replacements: tuple[tuple[str, str], ...] = (
        # P&L / pnl variants
        (r"\bp\s+and\s+l\b", "p&l"),
        (r"\bp\s*/\s*l\b", "p&l"),
        # common typos / shorthand around project number words
        (r"\bprojectno\b", "project no"),
        (r"\bprojno\b", "proj no"),
        (r"\bprojectnumber\b", "project number"),
        (r"\bprojnumber\b", "proj number"),
        # punctuation-heavy forms users type quickly
        (r"\bproject#", "project #"),
        (r"\bproj#", "proj #"),
    )
    for src, dst in replacements:
        normalized = re.sub(src, dst, normalized, flags=re.IGNORECASE)
    return normalized


def _to_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    s = str(value).strip()
    if not s:
        return None
    if not re.fullmatch(r"[+-]?\d+", s):
        return None
    try:
        return int(s)
    except Exception:
        return None


def _safe_float(value: object) -> float | None:
    """Parse floats from strings like '0.00' or '15,418.69'."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s:
        return None
    # Remove currency symbols and thousands separators.
    s = s.replace(",", "")
    s = re.sub(r"[^0-9.+-]", "", s)
    if not s or s in (".", "-", "+"):
        return None
    try:
        return float(s)
    except Exception:
        return None


def _format_money(value: object) -> str:
    f = _safe_float(value)
    if f is None:
        return "N/A"
    return f"${f:,.2f}"


def _build_qp_url(host: str, instance_name: str, endpoint: str) -> str:
    endpoint_clean = endpoint if endpoint.startswith("/") else f"/{endpoint}"
    return f"https://{host}/{instance_name}/qp_api{endpoint_clean}"


def _loads_quoteplan_json(raw_body: str) -> Any:
    """Parse QuotePlan body; tolerate leading noise (HTML/PHP) before JSON."""
    text = (raw_body or "").strip().lstrip("\ufeff")
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        if start < 0:
            continue
        end = text.rfind(closer)
        if end > start:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                continue
    raise json.JSONDecodeError("No JSON object found in QuotePlan response", text, 0)


def _decode_pnl_response_json(raw_body: str) -> dict[str, Any]:
    try:
        parsed = _loads_quoteplan_json(raw_body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=502, detail=_error_detail("QuotePlan returned invalid JSON"))
    if isinstance(parsed, list):
        return {"status": "success", "code": "200", "project_details": [x for x in parsed if isinstance(x, dict)]}
    if isinstance(parsed, dict):
        return parsed
    return {}


def _pnl_not_found_answer(
    ident: str,
    *,
    is_quotation: bool = False,
) -> dict[str, Any]:
    label = (ident or "").strip() or "that reference"
    if is_quotation:
        return {
            "answer": (
                f"I could not find **project P&L** for quotation **{label}**. "
                "Please check that the quotation number is correct and that you have permission "
                "to view P&L for that project."
            )
        }
    return {
        "answer": (
            f"I could not find **project P&L** for **{label}**. "
            "Please verify the project or quotation number and try again."
        )
    }


def _pnl_error_to_user_answer(
    e: HTTPException,
    *,
    quotation_no: str | None,
    ref_token: str | None,
    project_name: str | None,
) -> dict[str, Any] | str:
    """Map QuotePlan/HTTP failures to chat-friendly text (never generic invalid-response for lookups)."""
    if e.status_code == 403:
        return PERMISSION_DENIED_PNL
    if _is_no_records_error(e):
        ident = (quotation_no or ref_token or project_name or "").strip()
        return _pnl_not_found_answer(ident, is_quotation=bool(quotation_no))

    detail = _http_exception_detail_text(e)
    ident = (quotation_no or ref_token or project_name or "").strip()
    has_lookup = bool(ident)

    if _is_auth_error(e):
        return (
            "I could not fetch Project P&L due to an authentication or permission issue. "
            "Please verify your QuotePlan login and try again."
        )

    if has_lookup and (
        "invalid json" in detail
        or "invalid response" in detail
        or e.status_code in (404, 502)
    ):
        return _pnl_not_found_answer(ident, is_quotation=bool(quotation_no))

    if "timeout" in detail:
        return "The P&L request timed out. Please try again in a moment."
    if e.status_code >= 500 or e.status_code == 502:
        return "I could not fetch Project P&L right now. Please try again shortly."
    return "I could not fetch Project P&L. Please check your filters and try again."


def _try_get_json(url: str, headers: dict[str, str], timeout_seconds: int = 60) -> dict[str, Any]:
    req = urlrequest.Request(url, data=None, method="GET", headers=headers)
    try:
        with urlrequest.urlopen(req, timeout=timeout_seconds) as resp:
            raw_body = resp.read().decode("utf-8")
    except urlerror.HTTPError as e:
        detail = e.read().decode("utf-8", errors="ignore") or str(e)
        if _quoteplan_message_indicates_no_records(detail):
            raise HTTPException(status_code=404, detail=_error_detail("QuotePlan: no records found"))
        try:
            err_payload = _loads_quoteplan_json(detail)
        except json.JSONDecodeError:
            err_payload = None
        if isinstance(err_payload, dict):
            err_msg = str(
                err_payload.get("message") or err_payload.get("detail") or err_payload.get("error") or ""
            )
            if _quoteplan_message_indicates_no_records(err_msg):
                raise HTTPException(status_code=404, detail=_error_detail("QuotePlan: no records found"))
        if getattr(e, "code", None) == 404:
            raise HTTPException(status_code=404, detail=_error_detail("QuotePlan: no records found"))
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan error: {detail}"))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan error: {e}"))

    return _decode_pnl_response_json(raw_body)


def _extract_project_details(qp_resp: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(qp_resp, dict):
        return []
    # User example key: project_details
    details = qp_resp.get("project_details") or qp_resp.get("projectDetails") or []
    if not isinstance(details, list):
        return []
    return [d for d in details if isinstance(d, dict)]


def _extract_project_reference_token(message: str) -> str | None:
    """Extract QuotePlan project reference: dashed style (AI-…) or numeric project_no (e.g. 25182)."""
    text = _normalize_project_pnl_query_text(message)
    if not text:
        return None
    matches = list(_PROJECT_NUMBER_LIKE_RE.finditer(text))
    if matches:
        return max(matches, key=lambda m: len(m.group(0))).group(0).strip()
    # Numeric project numbers (API query: project_no=25182)
    token_patterns = (
        # project no 25182 / proj # 25182
        r"\b(?:project|proj)\.?\s*(?:no|number|#)\s*[:=\-]?\s*(?:is\s+)?([A-Za-z0-9][A-Za-z0-9_-]{1,59})\b",
        # project_no=25182
        r"\b(?:project_no|project-no)\s*[:=]\s*(?:is\s+)?([A-Za-z0-9][A-Za-z0-9_-]{1,59})\b",
        # for project 25182 / for project no 25182 (must not match "for project name …")
        r"\bfor\s+project\s+(?!name\b)(?:no\.?\s*|number\s*)?(?:is\s+)?([A-Za-z0-9][A-Za-z0-9_-]{1,59})\b",
        # P&L for 25182 / pnl of 25182 / project pnl 25182
        r"\b(?:p\s*&\s*l|pnl|profit\s+and\s+loss)\b[^.\n]{0,40}\b(?:for|of|for\s+project|project)\s*(?:is\s+)?([A-Za-z0-9][A-Za-z0-9_-]{1,59})\b",
        # plain "for 25182" (only when message clearly is about project/pnl)
        r"\bfor\s+([A-Za-z0-9][A-Za-z0-9_-]{1,59})\b",
    )
    for pat in token_patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if not m:
            continue
        candidate = str(m.group(1)).strip(" ,.;:()[]{}")
        if not candidate:
            continue
        # Avoid capturing generic words from loose "for <token>".
        if candidate.lower() in {
            "project",
            "projects",
            "pnl",
            "p&l",
            "details",
            "detail",
            "report",
            "quotation",
            "quote",
            "quotetion",
            "quatation",
            "no",
            "number",
            "name",
            "is",
            "are",
            "the",
            "a",
            "an",
        }:
            continue
        return candidate

    # "cost of project 26111", "project AB-26111 shown …" (no "no"/number keyword)
    # Exclude "project name" so name-based queries do not get misread as reference-token queries.
    m4 = re.search(
        r"\bproject\s+(?!name\b|status\b|details?\b)(?=[A-Za-z0-9_-]*\d)([A-Za-z0-9][A-Za-z0-9_-]{1,59})\b",
        text,
        flags=re.IGNORECASE,
    )
    if m4:
        return str(m4.group(1)).strip()
    return None


def _extract_quotation_number(message: str) -> str | None:
    # Best-effort: quotation numbers can be various formats. We accept:
    # - words/digits/dash with at least 3 chars
    # - preceded by quote/quotation and no/number keywords
    q = message or ""
    m = re.search(
        r"\b(?:quote|quotation|quotetion|quatation)\b\s*(?:no|number)?\s*[:#=]?\s*([A-Za-z0-9-]{3,60})\b",
        q,
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    token = str(m.group(1) or "").strip()
    return token or None


def _extract_project_name(message: str) -> str | None:
    q = message or ""
    # Explicit patterns first.
    explicit_patterns = (
        # project name: Test Project
        r"\b(?:project_name|project name)\b\s*[:=]\s*['\"]?(.+?)['\"]?(?:,|\bcustomer_name\b|\bcustomer name\b|\bcustomer\b|$)",
        # project name is Test Project
        r"\b(?:project_name|project name)\b\s+is\s+['\"]?(.+?)['\"]?(?:,|\bcustomer_name\b|\bcustomer name\b|\bcustomer\b|$)",
        # by project name Test Project
        r"\bby\s+(?:project_name|project name)\b\s*['\"]?(.+?)['\"]?(?:,|\bcustomer_name\b|\bcustomer name\b|\bcustomer\b|$)",
        # project name Test Project
        r"\b(?:project_name|project name)\b\s+['\"]?(.+?)['\"]?(?:,|\bcustomer_name\b|\bcustomer name\b|\bcustomer\b|$)",
    )
    trailing_delimiter = re.compile(
        r"\s+(?:"
        r"customer_name|customer\s+name|customer|"
        r"project_no|project-no|project\s+no|project\s+number|"
        r"quotation_no|quotation\s+no|quote\s+no|quotation\s+number|quote\s+number|"
        r"from|to|between|status|where|with"
        r")\b",
        flags=re.IGNORECASE,
    )

    for pat in explicit_patterns:
        m = re.search(pat, q, flags=re.IGNORECASE)
        if not m:
            continue
        val = str(m.group(1) or "").strip()
        if val:
            val = trailing_delimiter.split(val, maxsplit=1)[0].strip(" ,.-_")
            val = re.sub(r"^(?:is|=|:)\s+", "", val, flags=re.IGNORECASE).strip(" ,.-_")
        if val:
            return val

    # Fallback: "for project <name>" (non-greedy until a delimiter).
    m2 = re.search(
        r"\bfor\s+project\b\s+(?!no\.?\s|number\s)(.+?)(?:\bfrom\b|\bto\b|\bcustomer\b|$)",
        q,
        flags=re.IGNORECASE,
    )
    if not m2:
        return None
    val = str(m2.group(1) or "").strip()
    if val:
        val = trailing_delimiter.split(val, maxsplit=1)[0].strip(" ,.-_")
        val = re.sub(r"^(?:is|=|:)\s+", "", val, flags=re.IGNORECASE).strip(" ,.-_")
    return val or None


def _extract_customer_name(message: str) -> str | None:
    q = message or ""
    m = re.search(
        r"\b(?:customer_name|customer name)\b\s*[:=]\s*['\"]?(.+?)['\"]?(?:,|$)",
        q,
        flags=re.IGNORECASE,
    )
    if m:
        val = str(m.group(1) or "").strip()
        return val or None
    return None


def _extract_status_filter(message: str) -> str | None:
    """Extract explicit project-status filters; ignore 'quotation no/number' reference text."""
    q = (message or "").lower()
    if not q.strip():
        return None

    # "quotation no/number ..." is an identifier phrase, not a status filter.
    q_wo_quote_ref = re.sub(
        r"\b(quotation|quote|quotetion|quatation)\b\s*(?:no|number)\b",
        " ",
        q,
        flags=re.IGNORECASE,
    )

    statuses = ("active", "quotation", "complete", "lost_order", "hold", "cancelled", "enquiry")
    for s in statuses:
        token = s.replace("_", r"[_\s]")
        if re.search(rf"\bstatus\b[^.\n]{{0,20}}\b{token}\b", q_wo_quote_ref):
            return s
        if re.search(rf"\b{token}\b[^.\n]{{0,20}}\bprojects?\b", q_wo_quote_ref):
            return s
        if re.search(rf"\bprojects?\b[^.\n]{{0,20}}\b{token}\b", q_wo_quote_ref):
            return s
    return None


def _parse_date_yyyy_mm_dd(raw: str) -> date | None:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except Exception:
        return None


def _extract_from_to(message: str) -> tuple[str | None, str | None]:
    q = message or ""

    # Only implement ISO dates here (can be expanded later).
    m = re.search(r"\bfrom\b\s*(\d{4}-\d{2}-\d{2})\s*\bto\b\s*(\d{4}-\d{2}-\d{2})\b", q, flags=re.IGNORECASE)
    if not m:
        return (None, None)
    d_from = _parse_date_yyyy_mm_dd(m.group(1) or "")
    d_to = _parse_date_yyyy_mm_dd(m.group(2) or "")
    return (d_from.isoformat() if d_from else None, d_to.isoformat() if d_to else None)


def _normalize_ref(ref: str) -> str:
    ref_raw = (ref or "").strip().lower()
    # Compare compacted alnum-only forms.
    return re.sub(r"[^a-z0-9]+", "", ref_raw)


def _digits_sig(value: object) -> str:
    """Strip non-digits and leading zeros for loose quotation / doc no matching."""
    s = str(value or "").strip().lower()
    d = re.sub(r"\D+", "", s)
    return d.lstrip("0") or "0"


def _iter_scalarish_values(obj: Any, *, depth: int = 0, max_depth: int = 4, max_list_items: int = 120) -> Any:
    """Depth-first yield of leaf values (QuotePlan rows sometimes nest refs under sub-objects)."""
    if depth > max_depth or obj is None:
        return
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _iter_scalarish_values(v, depth=depth + 1, max_depth=max_depth, max_list_items=max_list_items)
        return
    if isinstance(obj, list):
        for i, it in enumerate(obj):
            if i >= max_list_items:
                break
            yield from _iter_scalarish_values(it, depth=depth + 1, max_depth=max_depth, max_list_items=max_list_items)
        return
    yield obj


def _record_matches_reference(record: dict[str, Any], ref: str) -> bool:
    ref_raw = (ref or "").strip()
    ref_l = ref_raw.lower()
    ref_compact = _normalize_ref(ref)
    if not ref_compact:
        return False
    ref_digits_sig = _digits_sig(ref_raw)
    ref_has_digits = bool(re.search(r"\d", ref_raw))

    def _value_matches(s_in: str) -> bool:
        s = (s_in or "").strip().lower()
        if not s:
            return False
        if s == ref_l:
            return True
        s_compact = re.sub(r"[^a-z0-9]+", "", s)
        if s_compact and (ref_compact == s_compact or ref_compact in s_compact or s_compact in ref_compact):
            return True
        # Match when API stores only the numeric portion (e.g. user types QSS00018323, row has 18323).
        if ref_has_digits and len(ref_digits_sig) >= 4 and ref_digits_sig == _digits_sig(s):
            return True
        return False

    for k in _PROJECT_REFERENCE_KEYS:
        if k not in record:
            continue
        v = record.get(k)
        if v is None:
            continue
        if _value_matches(str(v)):
            return True

    yielded = 0
    for v in _iter_scalarish_values(record):
        yielded += 1
        if yielded > 400:
            break
        if isinstance(v, (dict, list)):
            continue
        if _value_matches(str(v)):
            return True
    return False


def _record_matches_text(record: dict[str, Any], field_names: tuple[str, ...], query: str) -> bool:
    if not query:
        return False
    q = query.strip().lower()
    if not q:
        return False
    for fn in field_names:
        v = record.get(fn)
        if v is None:
            continue
        s = str(v).strip().lower()
        if not s:
            continue
        if q == s:
            return True
        if q in s:
            return True
    return False


def _status_matches(record: dict[str, Any], status_filter: str) -> bool:
    if not status_filter:
        return True
    v = record.get("status") or record.get("project_status") or record.get("projectStatus")
    if v is None:
        return False
    return str(v).strip().lower() == status_filter.strip().lower()


def fetch_project_pnl(
    *,
    limit: int = 50,
    page: int = 1,
    id: int | None = None,
    project_no: str | None = None,
    status: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    project_name: str | None = None,
    customer_name: str | None = None,
    quotation_no: str | None = None,
    quotation_number: str | None = None,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
    timeout_seconds: int = 60,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Fetch project P&L rows from QuotePlan P&L endpoint.

    Returns: (raw_response, project_details_rows)
    """
    instance_name = _instance_name(domain_chatbot)
    if not instance_name:
        raise HTTPException(status_code=400, detail="Missing QuotePlan instance/domain (domain_chatbot).")

    username_header = _username(username_chatbot)
    api_key_header = _api_key(api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)
    require_quoteplan_permission_rest(auth.permissions, PERM_VIEW_PROJECT_PNL_REPORT, PERM_SHOW_P_AND_L)
    token = auth.token

    headers = {
        "Authorization": "Bearer " + token,
        "Username": username_header or Username,
        "Key": api_key_header or API_KEY or "",
        "Accept": "application/json",
        "Api-Call": "Via_Chatbot",
    }

    params: dict[str, Any] = {"limit": int(limit), "page": int(page)}
    if id is not None:
        params["id"] = int(id)
    if project_no is not None and str(project_no).strip():
        params["project_no"] = str(project_no).strip()
    if status:
        params["status"] = status
    if date_from:
        params["from"] = date_from
    if date_to:
        params["to"] = date_to
    if project_name:
        params["project_name"] = project_name
    if customer_name:
        # QuotePlan examples show customer_name with quotes; typical query uses plain key.
        params["customer_name"] = customer_name
    qn = (quotation_no or "").strip()
    if qn:
        params["quotation_no"] = qn
    qnum = (quotation_number or "").strip()
    if qnum:
        params["quotation_number"] = qnum

    qp_hosts = ["quoteplan.net", "quoteplan.net"]
    no_records_error: HTTPException | None = None
    auth_error: HTTPException | None = None
    other_error: HTTPException | None = None

    raw_response: dict[str, Any] = {}
    for host in qp_hosts:
        try:
            base_url = _build_qp_url(host, instance_name, _QP_PNL_ENDPOINT)
            url = base_url + "?" + urlencode(params)
            raw_response = _try_get_json(url, headers=headers, timeout_seconds=timeout_seconds)

            qp_status = str(raw_response.get("status") or "").lower()
            qp_code = str(raw_response.get("code") or "")
            if qp_status != "success" or qp_code not in ("200", "201"):
                message = str(raw_response.get("message") or raw_response.get("detail") or "Failed to fetch project P&L.")
                if _quoteplan_message_indicates_no_records(message):
                    return raw_response, []
                raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan error: {message}"))

            details = _extract_project_details(raw_response)
            return raw_response, details
        except HTTPException as e:
            if _is_no_records_error(e) and no_records_error is None:
                no_records_error = e
            elif _is_auth_error(e) and auth_error is None:
                auth_error = e
            else:
                other_error = e
            # Try next host.
            continue

    # If both hosts fail, prefer business-no-data over host-auth fallback noise.
    if no_records_error:
        raise no_records_error
    if other_error:
        raise other_error
    if auth_error:
        raise auth_error
    raise HTTPException(status_code=502, detail=_error_detail("QuotePlan P&L fetch failed"))


def _filter_matched_records(
    rows: list[dict[str, Any]],
    *,
    ref: str | None,
    project_name: str | None,
    customer_name: str | None,
    status: str | None,
) -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        if status and not _status_matches(r, status):
            continue

        if ref:
            if _record_matches_reference(r, ref):
                matched.append(r)
            continue

        if project_name and not _record_matches_text(
            r,
            ("project_name", "name", "projectName", "project_name_display"),
            project_name,
        ):
            continue

        if customer_name and not _record_matches_text(
            r,
            ("customer_name", "customerName", "customer", "customer_display"),
            customer_name,
        ):
            continue

        if not ref:
            # If neither ref nor both project_name/customer_name exist, don't over-match.
            if not (project_name or customer_name):
                continue
            matched.append(r)
    return matched


def _select_first_non_empty(*values: object) -> str | None:
    for v in values:
        if v is None:
            continue
        s = str(v).strip()
        if s:
            return s
    return None


def _record_value_by_keys(record: dict[str, Any], keys: tuple[str, ...]) -> object | None:
    for k in keys:
        if k in record:
            v = record.get(k)
            if v is None:
                continue
            s = str(v).strip() if not isinstance(v, (int, float)) else None
            if isinstance(v, (int, float)) or (s is not None and s != ""):
                return v
    return None


def _canonical_project_identity(record: dict[str, Any]) -> str | None:
    ident = _select_first_non_empty(
        record.get("project_no"),
        record.get("projectNo"),
        record.get("project_number"),
        record.get("quotation_no"),
        record.get("quotationNo"),
        record.get("quotation_number"),
        record.get("id"),
        record.get("project_id"),
        record.get("projectId"),
    )
    if not ident:
        return None
    return _normalize_ref(str(ident))


def _latest_date_value(record: dict[str, Any]) -> date | None:
    date_keys = (
        "updated_at",
        "updatedAt",
        "modified_at",
        "modifiedAt",
        "date_updated",
        "last_updated",
        "created_at",
        "createdAt",
        "date_created",
        "project_date",
        "date",
    )
    for k in date_keys:
        raw = record.get(k)
        if raw is None:
            continue
        s = str(raw).strip()
        if not s:
            continue
        m = re.search(r"\d{4}-\d{2}-\d{2}", s)
        if not m:
            continue
        parsed = _parse_date_yyyy_mm_dd(m.group(0))
        if parsed:
            return parsed
    return None


def _dedupe_and_pick_latest_records(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    fallback_rows: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        ident = _canonical_project_identity(r)
        if not ident:
            fallback_rows.append(r)
            continue
        existing = grouped.get(ident)
        if existing is None:
            grouped[ident] = r
            continue
        current_date = _latest_date_value(r)
        existing_date = _latest_date_value(existing)
        if current_date and existing_date:
            if current_date >= existing_date:
                grouped[ident] = r
        elif current_date and not existing_date:
            grouped[ident] = r
    return list(grouped.values()) + fallback_rows


def _key_tokens(key: str) -> set[str]:
    parts = re.split(r"[^a-z0-9]+", str(key or "").strip().lower())
    return {p for p in parts if p}


def _find_metric_by_tokens(
    record: dict[str, Any],
    *,
    side_aliases: tuple[str, ...],
    section_aliases: tuple[str, ...],
    metric_aliases: tuple[str, ...],
) -> object | None:
    for k, raw_v in (record or {}).items():
        if raw_v is None:
            continue
        if "total" in str(k).lower():
            continue
        tokens = _key_tokens(str(k))
        if not tokens:
            continue
        if not any(a in tokens for a in side_aliases):
            continue
        if not any(a in tokens for a in section_aliases):
            continue
        if not any(a in tokens for a in metric_aliases):
            continue
        if isinstance(raw_v, (int, float)):
            return raw_v
        s = str(raw_v).strip()
        if s:
            return raw_v
    return None


def _map_pnl_sections(record: dict[str, Any]) -> dict[str, dict[str, dict[str, object | None]]]:
    sides = {
        "quoted": ("quoted", "quote", "quotation", "estimated", "estimate", "budget"),
        "current": ("current", "actual", "realized", "realised"),
    }
    sections = {
        "material": ("material", "materials"),
        "labor": ("labor", "labour"),
        "expense": ("expense", "expenses"),
    }
    metrics = {
        "price": ("price", "amount", "value"),
        "cost": ("cost", "amount", "value"),
        "hours": ("hrs", "hr", "hour", "hours"),
    }

    mapped: dict[str, dict[str, dict[str, object | None]]] = {}
    for section_name, section_aliases in sections.items():
        mapped[section_name] = {}
        for side_name, side_aliases in sides.items():
            side_data: dict[str, object | None] = {"price": None, "cost": None, "hours": None}

            # Explicit key candidates first (most reliable).
            for metric_name, metric_aliases in metrics.items():
                explicit_keys = (
                    f"{side_name}_{section_name}_{metric_name}",
                    f"{section_name}_{side_name}_{metric_name}",
                    f"{side_name}_{section_name}_{metric_aliases[0]}",
                    f"{section_name}_{side_name}_{metric_aliases[0]}",
                )
                v = _record_value_by_keys(record, explicit_keys)
                if v is None:
                    v = _find_metric_by_tokens(
                        record,
                        side_aliases=side_aliases,
                        section_aliases=section_aliases,
                        metric_aliases=metric_aliases,
                    )
                side_data[metric_name] = v

            mapped[section_name][side_name] = side_data
    return mapped


def _format_hours_and_money(hours: object, money: object) -> str:
    h = _safe_float(hours)
    m = _safe_float(money)
    if h is None and m is None:
        return "N/A"
    if h is None:
        return _format_money(m)
    if m is None:
        return f"{h:,.2f} Hrs"
    return f"{h:,.2f} Hrs | {_format_money(m)}"


_HOURS_COMPARE_LIMIT = 50
# Quotation lookups scan without project_no filter; older rows may sit deep in pagination.
_REFERENCE_SCAN_MAX_PAGES = 400


def _extract_hours_compare_operator(message: str) -> str | None:
    """Return normalized comparator for quoted hours vs actual/current hours."""
    q = (message or "").lower()
    if not q:
        return None

    has_hours = bool(re.search(r"\b(hrs?|hours?|labor\s*hours?|man\s*hours?)\b", q))
    has_quoted_side = bool(re.search(r"\b(quoted|quote|quotation|estimated|estimate|budget)\b", q))
    has_actual_side = bool(re.search(r"\b(actual|current|realized|realised)\b", q))
    if not (has_hours and has_quoted_side and has_actual_side):
        return None

    if re.search(r"\bquoted\b[^.\n]{0,80}<=\s*[^.\n]{0,80}\b(actual|current)\b", q):
        return "le"
    if re.search(r"\bquoted\b[^.\n]{0,80}>=\s*[^.\n]{0,80}\b(actual|current)\b", q):
        return "ge"
    if re.search(r"\bquoted\b[^.\n]{0,80}<\s*[^.\n]{0,80}\b(actual|current)\b", q):
        return "lt"
    if re.search(r"\bquoted\b[^.\n]{0,80}>\s*[^.\n]{0,80}\b(actual|current)\b", q):
        return "gt"
    if re.search(r"\b(actual|current)\b[^.\n]{0,80}<=\s*[^.\n]{0,80}\bquoted\b", q):
        return "ge"
    if re.search(r"\b(actual|current)\b[^.\n]{0,80}>=\s*[^.\n]{0,80}\bquoted\b", q):
        return "le"
    if re.search(r"\b(actual|current)\b[^.\n]{0,80}<\s*[^.\n]{0,80}\bquoted\b", q):
        return "gt"
    if re.search(r"\b(actual|current)\b[^.\n]{0,80}>\s*[^.\n]{0,80}\bquoted\b", q):
        return "lt"

    if re.search(
        r"\bquoted\b[^.\n]{0,80}\b(less\s+than|lower\s+than|kam|below|under|chhota)\b[^.\n]{0,80}\b(actual|current)\b",
        q,
    ):
        return "lt"
    if re.search(
        r"\bquoted\b[^.\n]{0,80}\b(greater\s+than|more\s+than|higher\s+than|zyada|upar|above|over)\b[^.\n]{0,80}\b(actual|current)\b",
        q,
    ):
        return "gt"
    if re.search(
        r"\b(actual|current)\b[^.\n]{0,80}\b(less\s+than|lower\s+than|kam|below|under)\b[^.\n]{0,80}\bquoted\b",
        q,
    ):
        return "gt"
    if re.search(
        r"\b(actual|current)\b[^.\n]{0,80}\b(greater\s+than|more\s+than|higher\s+than|zyada|above|over)\b[^.\n]{0,80}\bquoted\b",
        q,
    ):
        return "lt"

    return None


def _hours_compare_passes(quoted_hours: float, actual_hours: float, operator: str) -> bool:
    if operator == "lt":
        return quoted_hours < actual_hours
    if operator == "gt":
        return quoted_hours > actual_hours
    if operator == "le":
        return quoted_hours <= actual_hours
    if operator == "ge":
        return quoted_hours >= actual_hours
    return False


def _extract_hours_compare_row(record: dict[str, Any], operator: str) -> dict[str, Any] | None:
    qh = _safe_float(
        _record_value_by_keys(
            record,
            (
                "quoted_labor_hours",
                "quoted_labor_hour",
                "quoted_labor_hrs",
                "quoted_man_hours",
                "quoted_hours",
            ),
        )
    )
    ah = _safe_float(
        _record_value_by_keys(
            record,
            (
                "actual_labor_hours",
                "current_labor_hours",
                "actual_labor_hrs",
                "current_labor_hrs",
                "actual_hours",
                "current_hours",
            ),
        )
    )
    if qh is None or ah is None:
        mapped = _map_pnl_sections(record)
        labor = mapped.get("labor") or {}
        quoted = labor.get("quoted") or {}
        current = labor.get("current") or {}
        qh = qh if qh is not None else _safe_float(quoted.get("hours"))
        ah = ah if ah is not None else _safe_float(current.get("hours"))
    if qh is None or ah is None:
        return None
    if not _hours_compare_passes(qh, ah, operator):
        return None

    project_no = _select_first_non_empty(record.get("project_no"), record.get("projectNo"), record.get("project_number"))
    project_name = _select_first_non_empty(record.get("project_name"), record.get("name"), record.get("projectName"))
    customer_name = _select_first_non_empty(record.get("customer_name"), record.get("customerName"), record.get("customer"))
    status = _select_first_non_empty(record.get("status"), record.get("project_status"), record.get("projectStatus"))
    return {
        "project_no": project_no or "-",
        "project_name": project_name or "-",
        "customer_name": customer_name or "-",
        "status": status or "-",
        "quoted_hours": f"{qh:,.2f}",
        "actual_hours": f"{ah:,.2f}",
        "difference_hours": f"{(ah - qh):,.2f}",
    }


def _extract_project_hours(record: dict[str, Any]) -> tuple[float | None, float | None]:
    """Return (quoted_labor_hours, actual/current_labor_hours) for one project row."""
    qh = _safe_float(
        _record_value_by_keys(
            record,
            (
                "quoted_labor_hours",
                "quoted_labor_hour",
                "quoted_labor_hrs",
                "quoted_man_hours",
                "quoted_hours",
            ),
        )
    )
    ah = _safe_float(
        _record_value_by_keys(
            record,
            (
                "actual_labor_hours",
                "current_labor_hours",
                "actual_labor_hrs",
                "current_labor_hrs",
                "actual_hours",
                "current_hours",
            ),
        )
    )
    if qh is None or ah is None:
        mapped = _map_pnl_sections(record)
        labor = mapped.get("labor") or {}
        quoted = labor.get("quoted") or {}
        current = labor.get("current") or {}
        qh = qh if qh is not None else _safe_float(quoted.get("hours"))
        ah = ah if ah is not None else _safe_float(current.get("hours"))
    return qh, ah


def _format_hours_compare_list_answer(operator: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    op_label = {"lt": "<", "gt": ">", "le": "<=", "ge": ">="}.get(operator, "<")
    if not rows:
        return {
            "answer": f"I could not find projects where quoted labor hours are {op_label} actual labor hours.",
            "project_pnl": {
                "kind": "project_pnl_hours_compare_list",
                "operator": op_label,
                "columns": [
                    "Project No",
                    "Project Name",
                    "Customer",
                    "Status",
                    "Quoted Hrs",
                    "Actual Hrs",
                    "Difference (Actual-Quoted)",
                ],
                "rows": [],
                "total_matches": 0,
            },
        }
    return {
        "answer": (
            f"Found {len(rows)} project(s) where quoted labor hours are {op_label} actual labor hours. "
            "Details are in the table below."
        ),
        "project_pnl": {
            "kind": "project_pnl_hours_compare_list",
            "operator": op_label,
            "columns": [
                "Project No",
                "Project Name",
                "Customer",
                "Status",
                "Quoted Hrs",
                "Actual Hrs",
                "Difference (Actual-Quoted)",
            ],
            "rows": rows,
            "total_matches": len(rows),
        },
    }


def _extract_total_amounts(record: dict[str, Any]) -> tuple[object, object, object, object]:
    quoted_total_price = _record_value_by_keys(
        record,
        (
            "quoted_total_price",
            "quotation_total_price",
            "total_quoted_price",
            "quoted_price_total",
        ),
    )
    quoted_total_cost = _record_value_by_keys(
        record,
        (
            "quoted_total_cost",
            "quotation_total_cost",
            "total_quoted_cost",
            "quoted_cost_total",
        ),
    )
    # Current total price from QuotePlan project_pnl payload.
    current_total_price = _record_value_by_keys(
        record,
        (
            "total_price",
            "current_total_price",
            "total_current_price",
        ),
    )
    # Current total cost from QuotePlan project_pnl payload.
    current_total_cost = _record_value_by_keys(
        record,
        (
            "total_cost",
            "actual_total_proj_cost",
            "actual_total_user_cost",
            "actual_total_cost",
            "current_total_cost",
            "total_actual_cost",
            "total_current_cost",
        ),
    )
    return quoted_total_price, quoted_total_cost, current_total_price, current_total_cost


# QuotePlan project_pnl API field names (exact keys from QuotePlan response).
_PNL_TABLE_ROWS: tuple[tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "Material",
        ("quoted_material_price",),
        ("quoted_material_cost",),
        ("current_material_price",),
        ("current_material_cost",),
        ("actual_material_cost",),
    ),
    (
        "Labor",
        ("quoted_labor_price",),
        ("quoted_labor_cost",),
        ("current_labor_price",),
        ("current_labor_cost",),
        ("actual_labor_user_cost",),
    ),
    (
        "Expense",
        ("quoted_expense_price",),
        ("quoted_expense_cost",),
        ("current_expense_price",),
        ("current_expense_cost",),
        ("actual_expense_cost",),
    ),
)


def _pnl_format_cell_money(record: dict[str, Any], keys: tuple[str, ...]) -> str:
    v = _record_value_by_keys(record, keys)
    return _format_money(v)


def _sum_record_floats(record: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    parts: list[float] = []
    for k in keys:
        f = _safe_float(record.get(k))
        if f is not None:
            parts.append(f)
    if not parts:
        return None
    return float(sum(parts))


def _build_project_pnl_table_payload(
    *,
    record: dict[str, Any],
    ref: str | None,
    project_name: str | None,
) -> dict[str, Any]:
    (
        quoted_total_price_raw,
        quoted_total_cost_raw,
        current_total_price_raw,
        current_total_cost_raw,
    ) = _extract_total_amounts(record)
    ident = (ref or project_name or _select_first_non_empty(record.get("project_name"), record.get("name")) or "project").strip()

    rows: list[dict[str, str]] = []
    for label, k_qp, k_qc, k_cpp, k_cc, k_act in _PNL_TABLE_ROWS:
        rows.append(
            {
                "category": label,
                "quoted_price": _pnl_format_cell_money(record, k_qp),
                "quoted_cost": _pnl_format_cell_money(record, k_qc),
                "current_price": _pnl_format_cell_money(record, k_cpp),
                "current_cost": _pnl_format_cell_money(record, k_cc),
                "actual": _pnl_format_cell_money(record, k_act),
            }
        )

    current_sum = _sum_record_floats(
        record,
        (
            "current_material_cost",
            "current_labor_cost",
            "current_expense_cost",
            "materialnewcost",
            "materialnew_cost",
            "total_material_cost",
            "total_labor_cost",
            "total_expense_cost",
        ),
    )
    quoted_price_sum = _sum_record_floats(
        record,
        ("quoted_material_price", "quoted_labor_price", "quoted_expense_price"),
    )
    current_price_sum = _sum_record_floats(
        record,
        ("current_material_price", "current_labor_price", "current_expense_price"),
    )
    quoted_cost_sum = _sum_record_floats(
        record,
        ("quoted_material_cost", "quoted_labor_cost", "quoted_expense_cost"),
    )
    actual_sum = _sum_record_floats(
        record,
        ("actual_material_cost", "actual_labor_user_cost", "actual_expense_cost"),
    )

    quoted_total_price = _safe_float(quoted_total_price_raw)
    quoted_total_cost = _safe_float(quoted_total_cost_raw)
    current_total_price = _safe_float(current_total_price_raw)
    current_total_cost = _safe_float(current_total_cost_raw)

    total_quoted_price_display = quoted_total_price if quoted_total_price is not None else quoted_price_sum
    total_quoted_cost_display = quoted_total_cost if quoted_total_cost is not None else quoted_cost_sum
    total_current_display = current_total_cost if current_total_cost is not None else current_sum
    total_actual_display = actual_sum if actual_sum is not None else current_total_cost
    current_overall_graph = current_total_price if current_total_price is not None else current_price_sum
    quoted_overall_graph = total_quoted_price_display

    return {
        "kind": "project_pnl",
        "project_reference": ident,
        "columns": [
            "P&L",
            "Quoted Price",
            "Quoted Cost",
            "Current Price",
            "Current Cost",
            "Actual",
        ],
        "rows": rows,
        "totals": {
            "quoted_price": _format_money(total_quoted_price_display),
            "quoted_cost": _format_money(total_quoted_cost_display),
            "current_price": _format_money(current_overall_graph),
            "current_cost": _format_money(total_current_display),
            "actual_cost": _format_money(total_actual_display),
        },
        "graph": {
            "kind": "project_pnl_grouped_bar",
            "categories": ["Overall", "Material", "Labor", "Expense"],
            "series": [
                {
                    "label": "Quoted",
                    "values": [
                        float(quoted_overall_graph or 0.0),
                        float(_safe_float(record.get("quoted_material_cost")) or 0.0),
                        float(_safe_float(record.get("quoted_labor_cost")) or 0.0),
                        float(_safe_float(record.get("quoted_expense_cost")) or 0.0),
                    ],
                },
                {
                    "label": "Current",
                    "values": [
                        float(current_overall_graph or 0.0),
                        float(_safe_float(record.get("current_material_cost")) or 0.0),
                        float(_safe_float(record.get("current_labor_cost")) or 0.0),
                        float(_safe_float(record.get("current_expense_cost")) or 0.0),
                    ],
                },
                {
                    "label": "Actual",
                    "values": [
                        float(total_actual_display or 0.0),
                        float(_safe_float(record.get("actual_material_cost")) or 0.0),
                        float(_safe_float(record.get("actual_labor_user_cost")) or 0.0),
                        float(_safe_float(record.get("actual_expense_cost")) or 0.0),
                    ],
                },
            ],
            "notes": {
                "quoted_overall": "Overall uses total quoted price (prefers quoted_total_price from API).",
                "current_overall": "Overall uses total current price (prefers total_price from API).",
                "actual_overall": "Overall uses total actual cost (material + labor + expense).",
                "quoted_price_total": float(total_quoted_price_display or 0.0),
                "quoted_cost_total": float(total_quoted_cost_display or 0.0),
                "current_price_total": float(current_overall_graph or 0.0),
                "current_cost_total": float(total_current_display or 0.0),
            },
        },
    }


def format_project_pnl_quoted_vs_actual_answer(
    *,
    matched_records: list[dict[str, Any]],
    ref: str | None,
    project_name: str | None,
    hours_requested: bool = False,
    is_quotation: bool = False,
) -> dict[str, Any]:
    unique_records = _dedupe_and_pick_latest_records(matched_records)

    if not unique_records:
        ident = (ref or project_name or "").strip()
        if not ident:
            return {
                "answer": (
                    "I need a **project number**, **quotation number**, or **project name** to show P&L "
                    "(for example: *P&L for project 25182* or *show P&L for project AI-1774872763-5000*)."
                )
            }
        return _pnl_not_found_answer(ident, is_quotation=is_quotation)

    if len(unique_records) > 1:
        # Product behavior: when multiple rows match, show the first record directly.
        # This avoids blocking the user on an extra disambiguation step.
        first = unique_records[0] or {}
        ident = (
            ref
            or project_name
            or _select_first_non_empty(first.get("project_name"), first.get("name"), first.get("project_no"), first.get("id"))
            or "project"
        ).strip()
        payload = _build_project_pnl_table_payload(record=first, ref=ref, project_name=project_name)
        hours_text = ""
        if hours_requested:
            qh, ah = _extract_project_hours(first)
            if qh is not None and ah is not None:
                hours_text = f" Quoted labor hours: **{qh:,.2f}**, actual labor hours: **{ah:,.2f}**."
        return {
            "answer": (
                f"Project P&L for **{ident}** "
                f"(showing first match out of {len(unique_records)} records)."
                f"{hours_text}"
            ),
            "project_pnl": payload,
        }

    r = unique_records[0] or {}
    ident = (ref or project_name or _select_first_non_empty(r.get("project_name"), r.get("name")) or "project").strip()
    payload = _build_project_pnl_table_payload(record=r, ref=ref, project_name=project_name)
    answer = f"Project P&L for **{ident}**"
    if hours_requested:
        qh, ah = _extract_project_hours(r)
        if qh is not None and ah is not None:
            answer = (
                f"{answer}. Quoted labor hours: **{qh:,.2f}**, "
                f"actual labor hours: **{ah:,.2f}**."
            )
    return {"answer": answer, "project_pnl": payload}


def _looks_like_hours_detail_query(message: str) -> bool:
    q = _normalize_project_pnl_query_text(message).lower()
    if not q:
        return False
    has_hours = bool(re.search(r"\b(hrs?|hours?|labor\s*hours?|man\s*hours?)\b", q))
    has_quoted_side = bool(re.search(r"\b(quoted|quote|quotation|estimated|estimate|budget)\b", q))
    has_actual_side = bool(re.search(r"\b(actual|current|realized|realised)\b", q))
    has_scope = bool(re.search(r"\b(project|projects|quotation|quotes|quote)\b", q))
    return bool(has_scope and has_hours and has_quoted_side and has_actual_side)


def _looks_like_quoted_vs_actual_question(message: str) -> bool:
    """True for quoted/estimated vs actual cost questions (many word orders and synonyms)."""
    q = _normalize_project_pnl_query_text(message).lower()
    if not q:
        return False

    # Theory/definition questions should be answered by knowledge/RAG path, not
    # forced into project-level P&L API lookups that require a project reference.
    if re.search(
        r"\b(what\s+is|what'?s|define|definition|describe|explain|meaning|variables?|fields?|columns?)\b",
        q,
    ):
        if re.search(r"\b(p\s*&\s*l|pnl|profit\s+and\s+loss)\b", q):
            return False

    has_scope = bool(
        re.search(r"\b(project|projects|quotation|quotes|quote)\b", q)
    )
    if not has_scope:
        return False

    quoted_side = bool(
        re.search(r"\b(quoted|quotation|quote|estimate|estimated|budget|bid)\b", q)
    )
    actual_side = bool(re.search(r"\b(actual|realized|realised)\b", q)) or ("actual cost" in q)
    # Classic: both keywords (any order: "actual vs quoted", "quoted vs actual", …)
    if quoted_side and actual_side:
        return True
    # Same idea without "quoted" substring: "quotation cost vs actual"
    if ("quoted" in q or "quotation" in q) and "actual" in q:
        return True
    # P&L / profitability wording → same API as Postman project_pnl
    pnl_hint = bool(
        re.search(r"\b(p\s*&\s*l|pnl|profit\s+and\s+loss)\b", q)
        or (
            re.search(r"\b(variance|margin)\b", q)
            and re.search(r"\b(cost|costs)\b", q)
        )
    )
    if pnl_hint:
        return True
    return False


def get_project_pnl_quoted_vs_actual_answer_from_query(
    message: str,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
    *,
    max_pages_to_scan: int = 5,
    limit_per_page: int = 50,
) -> dict[str, Any] | str | None:
    """Parse user message, fetch QuotePlan P&L, and format answer.

    Returns None when the message doesn't look like the intended question.
    """
    if not _looks_like_quoted_vs_actual_question(message):
        return None

    ref_token = _extract_project_reference_token(message)
    quotation_no = _extract_quotation_number(message)
    project_name = _extract_project_name(message)
    try:
        return _get_project_pnl_quoted_vs_actual_answer_from_query_impl(
            message,
            domain_chatbot=domain_chatbot,
            username_chatbot=username_chatbot,
            api_key_chatbot=api_key_chatbot,
            max_pages_to_scan=max_pages_to_scan,
            limit_per_page=limit_per_page,
        )
    except HTTPException as e:
        mapped = _pnl_error_to_user_answer(
            e,
            quotation_no=quotation_no,
            ref_token=ref_token,
            project_name=project_name,
        )
        if isinstance(mapped, dict):
            return mapped
        return mapped


def _get_project_pnl_quoted_vs_actual_answer_from_query_impl(
    message: str,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
    *,
    max_pages_to_scan: int = 5,
    limit_per_page: int = 50,
) -> dict[str, Any] | str | None:
    ref_token = _extract_project_reference_token(message)
    quotation_no = _extract_quotation_number(message)
    # When quotation number is explicitly present, it is the strongest reference.
    effective_ref = quotation_no or ref_token
    project_name = _extract_project_name(message)
    customer_name = _extract_customer_name(message)
    date_from, date_to = _extract_from_to(message)
    hours_compare_op = _extract_hours_compare_operator(message)
    hours_detail_requested = bool(
        _looks_like_hours_detail_query(message) and not hours_compare_op
    )

    # The "id" filter is numeric in the API; parse if user explicitly asks.
    id_match = re.search(r"\b(?:project_id|project id|id)\b\s*[:=]?\s*(\d{1,20})\b", message or "", flags=re.IGNORECASE)
    parsed_id = _to_int(id_match.group(1)) if id_match else None
    # QuotePlan P&L endpoint's project_no filter is reliable for numeric refs.
    # For alpha-numeric refs (e.g., P45652, 24AFA15), fetch broader rows and match locally,
    # otherwise endpoint-level filtering can miss valid records.
    parsed_project_no: str | None = None
    candidate_project_no = (effective_ref or "").strip()
    if candidate_project_no and candidate_project_no.isdigit():
        parsed_project_no = candidate_project_no

    instance_status = _extract_status_filter(message)

    # Fetch first page; for exact reference lookups, keep scanning deeper (up to safe cap)
    # because matching projects can be on later pages.
    pages = [1]
    has_reference_lookup = bool(effective_ref)
    if has_reference_lookup and parsed_project_no is None:
        pages = list(range(1, _REFERENCE_SCAN_MAX_PAGES + 1))
    elif effective_ref or project_name or customer_name:
        pages = list(range(1, max_pages_to_scan + 1))
    elif hours_compare_op:
        pages = list(range(1, max_pages_to_scan + 1))

    collected: list[dict[str, Any]] = []
    compared_rows: list[dict[str, Any]] = []
    raw_total_pages: int | None = None
    quotation_api_token = (
        str(quotation_no).strip()
        if (quotation_no and str(quotation_no).strip() and not parsed_project_no)
        else ""
    )
    for p in pages:
        use_quotation_query = bool(quotation_api_token) and p == 1
        try:
            raw, rows = fetch_project_pnl(
                limit=limit_per_page,
                page=p,
                id=parsed_id if parsed_project_no is None else None,
                project_no=parsed_project_no,
                status=instance_status,
                date_from=date_from,
                date_to=date_to,
                project_name=project_name if not parsed_project_no else None,
                customer_name=customer_name,
                quotation_no=quotation_api_token if use_quotation_query else None,
                quotation_number=quotation_api_token if use_quotation_query else None,
                domain_chatbot=domain_chatbot,
                username_chatbot=username_chatbot,
                api_key_chatbot=api_key_chatbot,
            )
        except HTTPException as e:
            # Page 1 may include quotation_* filters; some instances reject unknown params or
            # return no rows for that filter even when the project exists on a later page.
            if use_quotation_query and p == 1:
                try:
                    raw, rows = fetch_project_pnl(
                        limit=limit_per_page,
                        page=p,
                        id=parsed_id if parsed_project_no is None else None,
                        project_no=parsed_project_no,
                        status=instance_status,
                        date_from=date_from,
                        date_to=date_to,
                        project_name=project_name if not parsed_project_no else None,
                        customer_name=customer_name,
                        domain_chatbot=domain_chatbot,
                        username_chatbot=username_chatbot,
                        api_key_chatbot=api_key_chatbot,
                    )
                except HTTPException as retry_e:
                    if _is_no_records_error(retry_e) and has_reference_lookup:
                        raw, rows = {}, []
                    else:
                        raise retry_e from e
            elif (
                _is_no_records_error(e)
                and project_name
                and not parsed_project_no
            ):
                raw, rows = fetch_project_pnl(
                    limit=limit_per_page,
                    page=p,
                    id=parsed_id if parsed_project_no is None else None,
                    project_no=parsed_project_no,
                    status=instance_status,
                    date_from=date_from,
                    date_to=date_to,
                    project_name=None,
                    customer_name=customer_name,
                    domain_chatbot=domain_chatbot,
                    username_chatbot=username_chatbot,
                    api_key_chatbot=api_key_chatbot,
                )
            else:
                raise
        if raw_total_pages is None:
            tp = _to_int(raw.get("totalPages") or raw.get("total_pages"))
            raw_total_pages = tp
        collected.extend(rows)

        if hours_compare_op and not (effective_ref or project_name or customer_name):
            for row in rows:
                if len(compared_rows) >= _HOURS_COMPARE_LIMIT:
                    break
                matched_row = _extract_hours_compare_row(row, hours_compare_op)
                if matched_row:
                    compared_rows.append(matched_row)
            if len(compared_rows) >= _HOURS_COMPARE_LIMIT:
                break

        # Early exit when a reference token is present and we can match exactly.
        if effective_ref:
            ref_to_use = effective_ref
            matched = _filter_matched_records(
                rows,
                ref=ref_to_use,
                project_name=None,
                customer_name=None,
                status=None,
            )
            if matched:
                return format_project_pnl_quoted_vs_actual_answer(
                    matched_records=matched,
                    ref=ref_to_use,
                    project_name=None,
                    hours_requested=hours_detail_requested,
                    is_quotation=bool(quotation_no),
                )

        # Stop when we've reached total pages (if present).
        if raw_total_pages is not None and p >= raw_total_pages:
            break

    if hours_compare_op and not (effective_ref or project_name or customer_name):
        return _format_hours_compare_list_answer(hours_compare_op, compared_rows)

    # Final matching across collected pages.
    ref_final = effective_ref
    matched_final = _filter_matched_records(
        collected,
        ref=ref_final,
        project_name=project_name if not ref_final else None,
        customer_name=customer_name if not ref_final else None,
        status=instance_status,
    )

    return format_project_pnl_quoted_vs_actual_answer(
        matched_records=matched_final,
        ref=ref_final,
        project_name=project_name,
        hours_requested=hours_detail_requested,
        is_quotation=bool(quotation_no),
    )

