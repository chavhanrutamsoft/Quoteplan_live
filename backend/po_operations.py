"""PO Operations: pending PO items and PO listing by status for chatbot."""

from __future__ import annotations

from datetime import date, timedelta
import json
import re
from typing import Any
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

from backend.create_project import (
    API_KEY,
    Username,
    _api_key,
    _build_qp_url,
    _error_detail,
    _get_quoteplan_auth,
    _instance_name,
    _username,
    has_quoteplan_permission,
)
from backend.quoteplan_permissions import (
    PERM_VIEW_PO,
    PERM_VIEW_PO_PENDING_ITEMS,
    PERMISSION_DENIED_PO,
)
from backend.project_scope import PROJECT_LIST_HISTORY_START_ISO
from backend.project_list import _detect_date_range_from_query, _parse_query_date
from backend.project_pnl import _extract_project_name


_MAX_RETURNED_ROWS = 2000
_DEFAULT_INITIAL_DISPLAY_LIMIT = 10
_DEFAULT_LOAD_MORE_STEP = 20
_PO_PARTIAL_STATUS = "Partially_received"
_PARTIAL_RECEIVED_WORDS = re.compile(
    r"\bpartial(?:ly)?\s*(?:received|recv(?:eived)?)\b",
    flags=re.IGNORECASE,
)
# GET .../qp_api/po?status=<value> — user phrase → (api status param, answer label)
_PO_LISTING_STATUS_SPECS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"\b(?:cancelled|canceled)\b", flags=re.IGNORECASE), "cancelled", "cancelled"),
    (re.compile(r"\bactive\b", flags=re.IGNORECASE), "active", "active"),
    (re.compile(r"\b(?:complete|completed)\b", flags=re.IGNORECASE), "complete", "complete"),
    (re.compile(r"\bhold\b", flags=re.IGNORECASE), "hold", "hold"),
)
# Common user spellings for vendor filter phrases (vendor / vender / supplier).
_VENDOR_WORD = r"(?:vendor|vender|supplier)"


def _to_int(value: object) -> int | None:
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
    for key in ("totalPages", "total_pages", "pageCount", "pages"):
        v = _to_int(qp_resp.get(key))
        if v is not None and v > 0:
            return v
    total_records = _to_int(qp_resp.get("totalRecords"))
    display_records = _to_int(qp_resp.get("displayRecords"))
    if total_records is not None and display_records is not None and display_records > 0:
        return max(1, (total_records + display_records - 1) // display_records)
    return None


def _clamp_po_chatbot_date_range(d_from: date, d_to: date) -> tuple[date, date]:
    """Restrict PO chatbot window to end at today (no minimum start date)."""
    today = date.today()
    end = min(d_to, today)
    start = d_from if d_from <= end else end
    return (start, end)


def _pick_row_value(row: dict, *keys: str) -> Any:
    for key in keys:
        if key not in row:
            continue
        val = row.get(key)
        if val is None:
            continue
        if isinstance(val, str) and not val.strip():
            continue
        return val
    return None


def _observed_dates_from_po_rows(rows: list[dict]) -> tuple[str | None, str | None]:
    """Min/max PO row dates for display when the API window is the full-history default."""
    lo: date | None = None
    hi: date | None = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        for key in ("po_date", "date", "PO Date", "created_date", "po_date_created"):
            d = _parse_query_date(row.get(key))
            if d:
                if lo is None or d < lo:
                    lo = d
                if hi is None or d > hi:
                    hi = d
                break
    if lo and hi:
        return (lo.isoformat(), hi.isoformat())
    return (None, None)


_PO_FILTER_STOPWORDS = frozenset({
    "is", "are", "was", "were", "the", "a", "an", "no", "number", "pending", "pos", "po",
    "partial", "partially", "active", "received", "items", "item", "from", "between", "and",
    "to", "till", "until", "all", "show", "me", "list", "get", "find", "with", "in", "on",
    "by", "for", "of", "that", "this", "any", "some", "my", "our", "your", "please",
})


def _token_is_valid_po_ref(token: str, *, require_digit_for_bare: bool = False) -> bool:
    cleaned = (token or "").strip()
    if not cleaned or cleaned.lower() in _PO_FILTER_STOPWORDS:
        return False
    if require_digit_for_bare and not re.search(r"\d", cleaned):
        return False
    return True


def _po_introduces_date_range(message: str) -> bool:
    """True when PO is followed by date-range phrasing, not a PO number."""
    return bool(
        re.search(r"\bpo\s+(?:items?\s+)?(?:from|between)\b", message, flags=re.IGNORECASE)
    )


def _extract_po_no_filter(message: str) -> str | None:
    text = (message or "").strip()
    if not text:
        return None

    explicit_patterns = (
        r"\bpo[_\s-]?no\.?\s*[-:=#]\s*(?P<val>[A-Za-z0-9][A-Za-z0-9./_-]{0,80})\b",
        r"\bpo[_\s-]?no\.?\s+(?P<val>[A-Za-z0-9][A-Za-z0-9./_-]{0,80})\b",
        r"\bpo\s*#\s*(?P<val>[A-Za-z0-9][A-Za-z0-9./_-]{0,80})\b",
        r"\bpo\s+number\s*[-:=#]?\s*(?P<val>[A-Za-z0-9][A-Za-z0-9./_-]{0,80})\b",
        r"\bfor\s+po\s+(?:no\.?\s*[-:=#]?\s*|number\s*[-:=#]?\s*)?(?P<val>[A-Za-z0-9][A-Za-z0-9./_-]{1,80})\b",
    )
    for pat in explicit_patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if not m:
            continue
        token = str(m.group("val") or "").strip()
        if _token_is_valid_po_ref(token):
            return token

    # Bare "PO <ref>" only for status checks like "Is PO 4647_040926_3367 pending?"
    if not _po_introduces_date_range(text):
        m = re.search(
            r"\b(?:is\s+)?po\s+(?P<val>[A-Za-z0-9][A-Za-z0-9./_-]{1,80})"
            r"(?:\s+(?:pending|partial(?:ly)?|active|received))?\s*\??\s*$",
            text,
            flags=re.IGNORECASE,
        )
        if m:
            token = str(m.group("val") or "").strip()
            if _token_is_valid_po_ref(token, require_digit_for_bare=True):
                return token
    return None


def _extract_project_no_filter(message: str) -> str | None:
    text = (message or "").strip()
    if not text:
        return None
    patterns = (
        r"\b(?:project|proj)\.?\s*(?:no|number|#)\s*[-:=#\s]?\s*(?:is\s+)?(?P<val>[A-Za-z0-9][A-Za-z0-9._-]{1,80})\b",
        r"\b(?:by|from|to|in|for)\s+project\s+(?!name\b)(?:no\.?\s*|number\s*)?(?:is\s+)?(?P<val>[A-Za-z0-9][A-Za-z0-9._-]{1,80})\b",
        r"\bproject[_\s-]?no\.?\s*[-:=#]\s*(?P<val>[A-Za-z0-9][A-Za-z0-9._-]{1,80})\b",
        r"\bproject\s+number\s*[-:=#]?\s*(?P<val>[A-Za-z0-9][A-Za-z0-9._-]{1,80})\b",
        r"\bproject\s+(?!name\b|status\b|details?\b)(?=[A-Za-z0-9._-]*\d)(?P<val>[A-Za-z0-9][A-Za-z0-9._-]{1,80})\b",
    )
    for pat in patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if not m:
            continue
        token = str(m.group("val") or "").strip()
        if token.lower() not in {"is", "are", "the", "a", "an", "no", "number", "name", "pending"}:
            return token
    return None


def _extract_vendor_filter(message: str) -> str | None:
    text = (message or "").strip()
    if not text:
        return None

    def _clean_vendor_token(token: str) -> str | None:
        val = str(token or "").strip().rstrip(".,;?!")
        if not val:
            return None
        val = re.split(
            r"\b(?:and|or|with|between|from|to|project|po|purchase\s*order)\b",
            val,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip().rstrip(".,;?!")
        if val.lower() in {"is", "are", "the", "a", "an", "name", "no", "number"}:
            return None
        return val or None

    patterns = (
        rf"\bby\s+{_VENDOR_WORD}\s+(?:name\s+)?(?P<val>[A-Za-z0-9][A-Za-z0-9._&-]{{0,79}})\b",
        rf"\bfor\s+{_VENDOR_WORD}\s+(?:name\s+)?(?P<val>.+?)\s*\??\s*$",
        rf"\b{_VENDOR_WORD}\s+(?:name\s+)?(?P<val>[A-Za-z0-9][A-Za-z0-9._&-]{{0,79}})\b",
    )
    for pat in patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if not m:
            continue
        token = _clean_vendor_token(str(m.group("val") or ""))
        if token:
            return token
    return None


def _resolve_po_project_filters(message: str) -> tuple[str | None, str | None]:
    project_no = _extract_project_no_filter(message)
    if project_no:
        return project_no, None
    return None, _extract_project_name(message)


def _normalize_supplier_name(value: str) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _normalize_project_text(value: str) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _row_supplier_name(row: dict) -> str:
    val = _pick_row_value(row, "supplier", "supplier_name", "Supplier", "vendor_name", "vendor")
    return str(val or "").strip()


def _row_matches_supplier_filter(row: dict, supplier_filter: str | None) -> bool:
    if not supplier_filter:
        return True
    want = _normalize_supplier_name(supplier_filter)
    if not want:
        return True
    row_name = _normalize_supplier_name(_row_supplier_name(row))
    if not row_name:
        return False
    return row_name == want or want in row_name or row_name in want


def _row_project_name_texts(row: dict) -> list[str]:
    texts: list[str] = []
    for key in ("project_name", "projectName", "project_no_name", "name"):
        val = _pick_row_value(row, key)
        if val is not None:
            texts.append(_normalize_project_text(str(val)))

    comb_nos, comb_names = _parse_combined_project_texts(row)
    for nm in comb_names:
        texts.append(_normalize_project_text(nm))
    projects_flat = _pick_row_value(row, "projects", "project_list", "Projects", "Projects (No : Name)")
    if projects_flat is not None and not comb_names:
        texts.append(_normalize_project_text(str(projects_flat)))

    project_details = row.get("project_details")
    if isinstance(project_details, list):
        for item in project_details:
            if not isinstance(item, dict):
                continue
            p_name = str(item.get("project_name") or item.get("name") or "").strip()
            if p_name:
                texts.append(_normalize_project_text(p_name))

    project_map = row.get("project_name_ids")
    if isinstance(project_map, dict):
        for name in project_map.keys():
            name_s = str(name or "").strip()
            if name_s:
                texts.append(_normalize_project_text(name_s))
    return texts


def _row_matches_project_name_filter(row: dict, project_name_filter: str | None) -> bool:
    if not project_name_filter:
        return True
    want = _normalize_project_text(project_name_filter)
    if not want:
        return True
    for text in _row_project_name_texts(row):
        if not text:
            continue
        if text == want or want in text or text in want:
            return True
    return False


def _row_project_reference_values(row: dict) -> list[str]:
    values: list[str] = []
    for key in ("project_no", "projectNo", "project_number", "project_id", "Project No"):
        val = _pick_row_value(row, key)
        if val is not None:
            values.append(str(val).strip())


    comb_nos, _comb_names = _parse_combined_project_texts(row)
    values.extend(comb_nos)
    projects_flat = _pick_row_value(row, "projects", "project_list", "Projects", "Projects (No : Name)")
    if projects_flat is not None and not comb_nos:
        values.append(str(projects_flat).strip())

    project_details = row.get("project_details")
    if isinstance(project_details, list):
        for item in project_details:
            if not isinstance(item, dict):
                continue
            for key in ("project_no", "project_number", "project_id"):
                v = item.get(key)
                if v is not None:
                    s = str(v).strip()
                    if s:
                        values.append(s)

    project_map = row.get("project_name_ids")
    if isinstance(project_map, dict):
        for pid in project_map.values():
            pid_s = str(pid or "").strip()
            if pid_s:
                values.append(pid_s)
    return values


def _project_ref_token_matches(value: str, ref: str) -> bool:
    ref_raw = (ref or "").strip()
    if not ref_raw:
        return False
    ref_l = ref_raw.lower()
    s = str(value or "").strip()
    if not s:
        return False
    s_l = s.lower()
    if s_l == ref_l:
        return True

    ref_compact = re.sub(r"[^a-z0-9]+", "", ref_l)
    s_compact = re.sub(r"[^a-z0-9]+", "", s_l)
    if ref_compact and ref_compact == s_compact:
        return True

    for segment in re.split(r"[,;]", s):
        left = segment.split(":")[0].strip().lower()
        if not left:
            continue
        if left == ref_l:
            return True
        left_compact = re.sub(r"[^a-z0-9]+", "", left)
        if ref_compact and ref_compact == left_compact:
            return True

    if ref_raw.isdigit():
        ref_digits = re.sub(r"\D+", "", ref_l)
        if len(ref_digits) >= 1:
            s_digits = re.sub(r"\D+", "", s_l)
            if s_digits and ref_digits == s_digits:
                return True
        return False

    if ref_l in s_l:
        return True
    return bool(ref_compact and ref_compact in s_compact)


def _row_matches_project_no_filter(row: dict, project_no_filter: str | None) -> bool:
    if not project_no_filter:
        return True
    ref = str(project_no_filter).strip()
    if not ref:
        return True
    for val in _row_project_reference_values(row):
        if _project_ref_token_matches(val, ref):
            return True
    return False


def _has_po_partial_filters(message: str) -> bool:
    return bool(
        _detect_date_range_from_query(message)
        or _extract_po_no_filter(message)
        or _extract_project_no_filter(message)
        or _extract_project_name(message)
        or _extract_vendor_filter(message)
    )


def _extract_po_listing_status(message: str) -> tuple[str, str] | None:
    """Return (api_status_param, display_label) for /qp_api/po?status=… queries.

    Supported API filters: active, complete, cancelled, Partially_received, hold.
    """
    q = (message or "").strip()
    if not q:
        return None
    # "complete flow/process" is documentation wording, not PO status=complete.
    if re.search(
        r"\bcomplete(?:d)?\s+(?:flow|process|procedure|steps?|workflow|cycle|path)\b",
        q,
        flags=re.IGNORECASE,
    ):
        # Still allow other statuses (cancelled/active/hold) later if present alone.
        q_for_complete = re.sub(
            r"\bcomplete(?:d)?\s+(?:flow|process|procedure|steps?|workflow|cycle|path)\b",
            " ",
            q,
            flags=re.IGNORECASE,
        )
    else:
        q_for_complete = q
    if _PARTIAL_RECEIVED_WORDS.search(q):
        return (_PO_PARTIAL_STATUS, "partially received")
    for pattern, api_status, label in _PO_LISTING_STATUS_SPECS:
        hay = q_for_complete if api_status == "complete" else q
        if pattern.search(hay):
            return (api_status, label)
    return None


def _is_po_status_listing_query(message: str) -> bool:
    q = (message or "").strip()
    if not q or not _has_po_context(q):
        return False
    if _looks_like_po_documentation_question(message):
        return False
    return _extract_po_listing_status(q) is not None


def _is_partial_received_po_query(message: str) -> bool:
    if _looks_like_po_documentation_question(message):
        return False
    status = _extract_po_listing_status(message)
    if not status or status[0] != _PO_PARTIAL_STATUS:
        return False
    q = (message or "").strip()
    return _has_po_context(q) or _has_po_partial_filters(q)


def _has_po_context(message: str) -> bool:
    q = (message or "").lower()
    if re.search(r"\b(po|pos|purchase\s*orders?)\b", q):
        return True
    if re.search(r"\borders?\b", q) and re.search(
        r"\b(partial(?:ly)?\s*(?:received|recv(?:eived)?)|pending|purchase)\b",
        q,
    ):
        return True
    return bool(
        re.search(r"\bpending\b", q)
        and (
            _detect_date_range_from_query(message)
            or _extract_po_no_filter(message)
            or _extract_project_no_filter(message)
        )
    )


def _has_po_pending_filters(message: str) -> bool:
    return bool(
        _detect_date_range_from_query(message)
        or _extract_po_no_filter(message)
        or _extract_project_no_filter(message)
        or _extract_vendor_filter(message)
        or _extract_project_name(message)
    )


def _asks_for_all_po_records(message: str) -> bool:
    q = (message or "").lower()
    return bool(re.search(r"\b(all|every|complete|full|entire)\b", q))


def _is_po_yes_no_question(message: str) -> bool:
    q = (message or "").strip().lower()
    if not q:
        return False
    if q.endswith("?"):
        return True
    return bool(re.search(r"\b(is|are|does|do|kya|hai|hain)\b", q))


def _is_affirmative_reply(message: str) -> bool:
    q = (message or "").strip().lower().rstrip("!?.,")
    if not q:
        return False
    if q in {
        "yes", "y", "yep", "yeah", "ya", "ok", "okay", "sure", "correct", "right",
        "ha", "haa", "haan", "han", "ji", "s", "theek", "thik", "theek hai", "thik hai",
        "yes please", "go ahead", "proceed",
    }:
        return True
    return bool(re.fullmatch(r"(yes|ok|ha|ji|han|haan)(\s+please)?", q))


def _is_negative_reply(message: str) -> bool:
    q = (message or "").strip().lower().rstrip("!?.,")
    return q in {"no", "n", "nope", "nah", "nahi", "na", "not", "cancel", "wrong"}


def _looks_like_po_clarification_answer(previous_bot_answer: str | None) -> bool:
    ans = (previous_bot_answer or "").strip().lower()
    return bool(ans) and (
        "not sure which pending po" in ans
        or "not sure which partially received po" in ans
        or "please specify a po number" in ans
    )


def is_negative_po_clarification_reply(message: str, previous_bot_answer: str | None) -> bool:
    return _is_negative_reply(message) and _looks_like_po_clarification_answer(previous_bot_answer)


def resolve_po_effective_message(
    message: str,
    previous_user_question: str | None = None,
    previous_bot_answer: str | None = None,
) -> str:
    msg = (message or "").strip()
    if not msg:
        return msg
    if _is_affirmative_reply(msg):
        prev_q = (previous_user_question or "").strip()
        if prev_q and (
            _is_pending_po_query(prev_q)
            or _is_partial_received_po_query(prev_q)
            or _is_po_status_listing_query(prev_q)
        ):
            return prev_q
    return msg


def _extract_po_no_hint(message: str) -> str | None:
    """Looser PO ref extraction for clarification suggestions when filters are incomplete."""
    found = _extract_po_no_filter(message)
    if found:
        return found
    text = (message or "").strip()
    if not text:
        return None
    loose_patterns = (
        r"\bpo[_\s-]?no\.?\s*[-:=#\s]+(?P<val>[A-Za-z0-9][A-Za-z0-9./_-]{2,80})\b",
        r"\bfor\s+po\s+(?:no\.?\s*[-:=#\s]+|number\s*[-:=#\s]+)?(?P<val>[A-Za-z0-9][A-Za-z0-9./_-]{2,80})\b",
    )
    for pat in loose_patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if not m:
            continue
        token = str(m.group("val") or "").strip().rstrip(".,;")
        if re.search(r"\d", token) and _token_is_valid_po_ref(token):
            return token
    return None


def _pending_po_clarification_options(message: str) -> list[str]:
    """Build clickable clarification prompts from whatever the user already mentioned."""
    raw = (message or "").strip()
    options: list[str] = []
    seen: set[str] = set()

    def _add(option: str) -> None:
        cleaned = option.strip()
        if not cleaned or cleaned in seen:
            return
        seen.add(cleaned)
        options.append(cleaned)

    po_hint = _extract_po_no_hint(raw)
    if po_hint:
        _add(f"Show pending POs for PO no {po_hint}.")

    date_range = _detect_date_range_from_query(raw)
    if date_range:
        d_from, d_to = _clamp_po_chatbot_date_range(date_range[0], date_range[1])
        _add(f"Show pending POs between {d_from.isoformat()} and {d_to.isoformat()}.")

    project_hint = _extract_project_no_filter(raw)
    if project_hint:
        _add(f"Show pending POs for project no {project_hint}.")

    vendor_hint = _extract_vendor_filter(raw)
    if vendor_hint:
        _add(f"Show pending POs for vendor {vendor_hint}.")

    today = date.today()
    default_from = (today - timedelta(days=7)).isoformat()
    default_to = today.isoformat()
    fallbacks = (
        f"Show pending POs between {default_from} and {default_to}.",
        "Show pending POs for PO no PO-12345.",
        "Show pending POs for project no P-1001.",
    )
    for fallback in fallbacks:
        if len(options) >= 3:
            break
        _add(fallback)
    return options[:3]


def _partial_po_clarification_options(message: str) -> list[str]:
    raw = (message or "").strip()
    options: list[str] = []
    seen: set[str] = set()

    def _add(option: str) -> None:
        cleaned = option.strip()
        if not cleaned or cleaned in seen:
            return
        seen.add(cleaned)
        options.append(cleaned)

    project_no, _project_name = _resolve_po_project_filters(raw)
    if project_no:
        _add(f"Show partially received POs for project no {project_no}.")

    po_hint = _extract_po_no_hint(raw)
    if po_hint:
        _add(f"Show partially received POs for PO no {po_hint}.")

    vendor_hint = _extract_vendor_filter(raw)
    if vendor_hint:
        _add(f"Show partially received POs for vendor {vendor_hint}.")

    date_range = _detect_date_range_from_query(raw)
    if date_range:
        d_from, d_to = _clamp_po_chatbot_date_range(date_range[0], date_range[1])
        _add(f"Show partially received POs between {d_from.isoformat()} and {d_to.isoformat()}.")

    today = date.today()
    default_from = (today - timedelta(days=7)).isoformat()
    default_to = today.isoformat()
    fallbacks = (
        f"Show partially received POs between {default_from} and {default_to}.",
        "Show partially received POs for project no 4642.",
        "Show partially received POs for vendor Rexel.",
    )
    for fallback in fallbacks:
        if len(options) >= 3:
            break
        _add(fallback)
    return options[:3]


def _partial_po_clarification(message: str) -> dict[str, Any] | None:
    raw = (message or "").strip()
    if not _is_partial_received_po_query(raw):
        return None
    if _has_po_partial_filters(raw) or _asks_for_all_po_records(raw):
        return None

    options = _partial_po_clarification_options(raw)
    intro = (
        "I'm not sure which partially received POs you want. Please specify a project, "
        "PO number, vendor, or date range.\n\nExamples:\n"
    )
    examples = "\n".join(f"- {opt}" for opt in options)
    return {"answer": intro + examples}


def _pending_po_clarification(message: str) -> dict[str, Any] | None:
    raw = (message or "").strip()
    if not _is_pending_po_query(raw):
        return None
    if _has_po_pending_filters(raw) or _asks_for_all_po_records(raw):
        return None

    options = _pending_po_clarification_options(raw)
    intro = (
        "I'm not sure which pending POs you want. Please specify a PO number, date range, "
        "project, or vendor.\n\nExamples:\n"
    )
    examples = "\n".join(f"- {opt}" for opt in options)
    return {"answer": intro + examples}


def _looks_like_po_documentation_question(message: str) -> bool:
    """True for PO how-to / notification / policy asks (RAG), not live PO tables.

    Examples:
      - Who receives the PO Pending Report notification when a PO is overdue?
      - Will I get an email alert for overdue POs?
      - If the Status is mark as a complete in PO can we create GRN
    """
    q = (message or "").strip().lower()
    if not q:
        return False
    has_po = bool(re.search(r"\b(po|pos|purchase\s*orders?)\b", q))
    if not has_po and not re.search(r"\bpending\s+report\b", q):
        return False

    # Live listing of pending/status POs stays on the QuotePlan API.
    live_list = bool(
        re.search(
            r"\b(show|shown|display|list|find|lookup|search|give\s+me|dikhao|dikhaiye|dikhaao)\b",
            q,
        )
        and re.search(
            r"\b(pending|partial(?:ly)?\s*received|overdue|active|complete|completed|cancelled|canceled|hold)\b",
            q,
        )
        and has_po
        and not re.search(
            r"\b(can|could|if|how|whether|allowed|possible|create|creat|generat)\b",
            q,
        )
    )
    if live_list:
        return False

    # Notification / who receives / report alerts.
    if re.search(
        r"\b("
        r"notifications?|notify|notified|alerts?|reminders?|email|"
        r"who\s+(?:receives?|gets?|is\s+(?:notified|emailed)|sees?)|"
        r"pending\s+report|report\s+notification"
        r")\b",
        q,
    ):
        return True
    if re.search(r"\bpo\s+pending\s+report\b", q):
        return True

    # Policy / can-we: create GRN / receive goods when PO status is X.
    if re.search(r"\b(grn|goods?\s+receiv(?:ed|ing)?|receive\s+(?:goods?|items?))\b", q):
        if re.search(
            r"\b(can|could|if|whether|allowed|possible|create|creat|generat|make|open)\b",
            q,
        ):
            return True
        if re.search(r"\bstatus\b", q):
            return True
        # Workflow explanation: PO → GRN → MR / complete flow.
        if re.search(r"\b(flow|process|procedure|workflow|cycle|steps?|from\s+\w+\s+to)\b", q):
            return True
        if re.search(r"\b(mr|material\s+releas(?:e|es|ing)|material\s+requisit)\b", q):
            return True

    # What is / explain the PO…GRN…MR flow (even without "create").
    if re.search(
        r"\b(what\s+is|explain|describe|walk\s+(?:me\s+)?through|how\s+does)\b",
        q,
    ) and re.search(r"\b(flow|process|procedure|workflow|cycle)\b", q):
        return True
    if re.search(r"\bfrom\s+po\b", q) and re.search(r"\b(grn|mr)\b", q):
        return True
    if re.search(r"\bpo\s+to\s+grn\b", q) or re.search(r"\bgrn\s+to\s+mr\b", q):
        return True

    # Can/if status complete/active on PO — docs, not "list complete POs".
    if re.search(
        r"\b(can|could|if|whether|allowed|possible|how)\b",
        q,
    ) and re.search(r"\bstatus\b", q):
        return True
    if re.match(r"^(?:can|could|if|will|should|is|are|do|does|what)\b", q) and re.search(
        r"\b(create|creat|generat|make|open|edit|modify|delete|approve|cancel|flow|process)\b",
        q,
    ):
        return True
    return False


def _is_pending_po_query(message: str) -> bool:
    q = (message or "").lower()
    if _looks_like_po_documentation_question(message):
        return False
    if not _has_po_context(message):
        return False
    # Pending line-items API — only when no PO listing status (active/cancelled/…) is named.
    if _extract_po_listing_status(message):
        return False
    return bool(re.search(r"\bpending\b", q))


def _quoteplan_pending_po_url(
    *,
    instance_name: str,
    page: int,
    po_no: str | None,
    date_from: str | None,
    date_to: str | None,
    project_no: str | None,
    supplier: str | None = None,
) -> str:
    """GET .../qp_api/po/po_pending_items?po_no=&from=&to=&project_no=&supplier= (all optional)."""
    base = _build_qp_url(instance_name, "/po/po_pending_items")
    params: dict[str, str] = {}
    if page > 1:
        params["page"] = str(page)
        params["currentPage"] = str(page)
    if po_no:
        params["po_no"] = po_no
    if date_from:
        params["from"] = date_from
    if date_to:
        params["to"] = date_to
    if project_no:
        params["project_no"] = project_no
    if supplier:
        params["supplier"] = supplier
    if not params:
        return base
    return base + "?" + urlparse.urlencode(params)


def _quoteplan_po_listing_url(
    *,
    instance_name: str,
    page: int,
    status: str,
    date_from: str | None,
    date_to: str | None,
    project_no: str | None,
) -> str:
    """GET .../qp_api/po?status=<filter>&project_no=&from=&to= (filters optional)."""
    base = _build_qp_url(instance_name, "/po")
    params: dict[str, str] = {"status": status}
    if page > 1:
        params["page"] = str(page)
        params["currentPage"] = str(page)
    if date_from:
        params["from"] = date_from
    if date_to:
        params["to"] = date_to
    if project_no:
        params["project_no"] = project_no
    return base + "?" + urlparse.urlencode(params)


def _quoteplan_partial_received_po_url(
    *,
    instance_name: str,
    page: int,
    date_from: str | None,
    date_to: str | None,
    project_no: str | None,
) -> str:
    return _quoteplan_po_listing_url(
        instance_name=instance_name,
        page=page,
        status=_PO_PARTIAL_STATUS,
        date_from=date_from,
        date_to=date_to,
        project_no=project_no,
    )


def _extract_po_rows(qp_resp: dict) -> list[dict]:
    result = qp_resp.get("result")
    if isinstance(result, list):
        return [row for row in result if isinstance(row, dict)]

    pending = qp_resp.get("po_pending_items")
    if isinstance(pending, list):
        return [row for row in pending if isinstance(row, dict)]
    if isinstance(pending, dict):
        out: list[dict] = []
        for k, row in pending.items():
            if not isinstance(row, dict):
                continue
            merged = dict(row)
            if not _pick_row_value(merged, "po_no", "PO No", "po_number"):
                merged["po_no"] = k
            out.append(merged)
        return out

    listing = qp_resp.get("po_listing")
    if isinstance(listing, list):
        return [row for row in listing if isinstance(row, dict)]

    details = qp_resp.get("poDetails")
    if isinstance(details, list):
        return [row for row in details if isinstance(row, dict)]
    if isinstance(details, dict):
        out: list[dict] = []
        for k, row in details.items():
            if not isinstance(row, dict):
                continue
            merged = dict(row)
            if "po_no" not in merged:
                merged["po_no"] = k
            out.append(merged)
        return out
    return []


def _friendly_answer(
    *,
    count: int,
    date_from: str | None,
    date_to: str | None,
    po_no: str | None,
    project_no: str | None,
    project_name: str | None = None,
    supplier: str | None = None,
    yes_no_question: bool = False,
    po_kind: str = "pending",
    status_label: str | None = None,
) -> str:
    if status_label:
        label = status_label
    elif po_kind == "partial":
        label = "partially received"
    else:
        label = "pending"
    if yes_no_question and po_no:
        if count > 0:
            item_word = "item" if count == 1 else "items"
            return (
                f"Yes, PO no {po_no} is {label} ({count} line {item_word}). "
                "Details are in the table below."
            )
        return f"No, PO no {po_no} is not {label} — no matching line items were found."

    parts: list[str] = []
    if po_no:
        parts.append(f"for PO no {po_no}")
    if date_from and date_to:
        parts.append(f"between {date_from} and {date_to}")
    if project_no:
        parts.append(f"for project no {project_no}")
    elif project_name:
        parts.append(f"for project {project_name}")
    if supplier:
        parts.append(f"for vendor {supplier}")
    tail = (" " + " ".join(parts)) if parts else ""
    return f"Found {count} {label} PO(s){tail}. Details are in the table below."


def _parse_no_name_segment(segment: str) -> tuple[str | None, str | None]:
    """Parse ``4673 : BEMIS_...`` into separate project number and name."""
    s = str(segment or "").strip()
    if not s:
        return (None, None)
    if ":" in s:
        left, _, right = s.partition(":")
        p_no = left.strip() or None
        p_name = right.strip() or None
        return (p_no, p_name)
    return (None, s)


def _parse_combined_project_texts(row: dict) -> tuple[list[str], list[str]]:
    """Parse ``4675 : Project Name`` from pending PO combined project fields."""
    nos: list[str] = []
    names: list[str] = []
    projects_flat = _pick_row_value(
        row,
        "projects",
        "project_list",
        "Projects",
        "Projects (No : Name)",
    )
    if projects_flat is None:
        return (nos, names)
    for seg in re.split(r"[,;]", str(projects_flat)):
        seg = seg.strip()
        if not seg:
            continue
        n, nm = _parse_no_name_segment(seg)
        if n:
            nos.append(n)
        if nm:
            names.append(nm)
    return (nos, names)


def _collect_project_details_pairs(project_details: object) -> tuple[list[str], list[str]]:
    """Read project_no / project_name pairs from qp_api/po ``project_details`` items."""
    nos: list[str] = []
    names: list[str] = []
    if not isinstance(project_details, list):
        return (nos, names)
    for item in project_details:
        if not isinstance(item, dict):
            continue
        n = str(
            item.get("project_no")
            or item.get("project_number")
            or item.get("project_id")
            or ""
        ).strip()
        nm = str(item.get("project_name") or item.get("name") or "").strip()
        if n:
            nos.append(n)
        if nm:
            names.append(nm)
    return (nos, names)


def _resolve_project_display_fields(row: dict) -> tuple[str | None, str | None]:
    """Return (project_no, project_name) strings for separate PO table columns."""
    nos, names = _collect_project_details_pairs(row.get("project_details"))

    comb_nos, comb_names = _parse_combined_project_texts(row)
    if not nos and comb_nos:
        nos = comb_nos
    if not names and comb_names:
        names = comb_names

    if not nos and not names:
        project_map = row.get("project_name_ids")
        if isinstance(project_map, dict):
            for name, pid in project_map.items():
                pid_s = str(pid or "").strip()
                name_s = str(name or "").strip()
                if pid_s:
                    nos.append(pid_s)
                if name_s:
                    names.append(name_s)

    p_no = _pick_row_value(row, "project_no", "projectNo", "project_number", "Project No")
    p_name = _pick_row_value(
        row, "project_name", "projectName", "project_no_name", "Project Name"
    )
    if p_no is not None and str(p_no).strip() and not nos:
        nos = [str(p_no).strip()]
    if p_name is not None and str(p_name).strip() and not names:
        names = [str(p_name).strip()]

    return (
        ", ".join(nos) if nos else None,
        ", ".join(names) if names else None,
    )


def _project_pairs_text(row: dict) -> str:
    _, project_name = _resolve_project_display_fields(row)
    return project_name or ""


def _format_po_display_date(raw: object) -> str | None:
    """Normalize API dates like ``01-Apr-2026`` for table display."""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    parsed = _parse_query_date(s)
    if parsed:
        return parsed.isoformat()
    return s


def _format_po_report_row(row: dict) -> dict[str, Any]:
    # Field names match qp_api/po/po_pending_items (see PO Pending Report JSON).
    item_id = _pick_row_value(row, "item_id", "itemId", "PO Pending Report Item ID")
    catalog_no = _pick_row_value(row, "catalog_no", "catalogNo", "Catalog No", "catalog")
    description = _pick_row_value(row, "description", "item_description", "Description")
    make = _pick_row_value(row, "make", "brand", "Make")
    pending_qty = _pick_row_value(row, "pending_qty", "pendingQty", "Pending Qty")
    # Pass through qp_api vendor_ack_data (dict/null/str) so the chatbot table can format it.
    vendor_ack_data = None
    for _ack_key in (
        "vendor_ack_data",
        "vendor_ack_date",
        "vendor_confirmation_date",
        "Vendor Confirmation Data",
    ):
        if _ack_key in row:
            vendor_ack_data = row.get(_ack_key)
            break
    po_no = _pick_row_value(row, "po_no", "PO No", "po_number")
    po_date = _format_po_display_date(
        _pick_row_value(row, "po_date", "date", "PO Date", "po_Date")
    )
    po_status = _pick_row_value(row, "po_status", "PO Status", "status")
    po_qty = _pick_row_value(row, "po_qty", "quantity", "PO Qty")
    supplier = _pick_row_value(
        row,
        "supplier",
        "supplier_name",
        "Supplier",
        "vendor_name",
        "vendor",
    )
    due_date = _format_po_display_date(
        _pick_row_value(
            row,
            "po_item_due_date",
            "exp_del_date",
            "due_date",
            "expected_delivery_date",
            "Expected Delivery Date",
        )
    )
    po_amount = _pick_row_value(
        row,
        "po_amount",
        "purchase_price",
        "final_value",
        "po_value",
        "value",
        "total_value",
    )
    project_no, project_name = _resolve_project_display_fields(row)
    project_status = _pick_row_value(row, "project_status", "Project Status")
    out: dict[str, Any] = {
        "PO Pending Report Item ID": item_id,
        "Catalog No": catalog_no,
        "Description": description,
        "Make": make,
        "Pending Qty": pending_qty,
        "Due Date": due_date,
        "Vendor Confirmation Data": vendor_ack_data,
        "PO No": po_no,
        "PO Date": po_date,
        "PO Status": po_status,
        "PO Qty": po_qty,
        "Supplier": supplier,
        "Project No": project_no,
        "Project Name": project_name,
        "Project Status": project_status,
        "Expected Delivery Date": due_date,
    }
    if po_amount is not None and str(po_amount).strip():
        out["PO Amount"] = po_amount
    return out


def _format_partial_po_list_row(row: dict) -> dict[str, Any]:
    po_no = _pick_row_value(row, "po_no", "PO No", "po_number")
    po_date = _format_po_display_date(
        _pick_row_value(row, "po_date", "date", "PO Date", "po_Date")
    )
    supplier = _pick_row_value(
        row,
        "supplier",
        "supplier_name",
        "Supplier",
        "vendor_name",
        "vendor",
    )
    project_no, project_name = _resolve_project_display_fields(row)
    due_date = _format_po_display_date(
        _pick_row_value(
            row,
            "exp_del_date",
            "due_date",
            "expected_delivery_date",
            "Expected Delivery Date",
        )
    )
    po_value = _pick_row_value(
        row,
        "po_amount",
        "final_value",
        "po_value",
        "value",
        "total_value",
        "purchase_price",
    )
    status = _pick_row_value(row, "po_status", "PO Status", "status") or _PO_PARTIAL_STATUS
    out: dict[str, Any] = {
        "PO No": po_no,
        "PO Date": po_date,
        "Supplier": supplier,
        "Project No": project_no,
        "Project Name": project_name,
        "Expected Delivery Date": due_date,
        "Status": status,
    }
    if po_value is not None and str(po_value).strip():
        out["Value ($)"] = po_value
    return out


def _build_po_list_payload(
    *,
    report_rows: list[dict[str, Any]],
    matched_rows: list[dict],
    total_pages: int,
    current_page: int,
    date_from_s: str | None,
    date_to_s: str | None,
    display_from_s: str | None,
    display_to_s: str | None,
    requested_filters: dict[str, Any],
) -> dict[str, Any]:
    initial_display_limit = min(_DEFAULT_INITIAL_DISPLAY_LIMIT, len(report_rows))
    return {
        "status": "Success",
        "code": "200",
        "totalPages": total_pages,
        "currentPage": current_page,
        "totalRecords": len(report_rows),
        "displayRecords": initial_display_limit,
        "poDetails": report_rows[:initial_display_limit],
        "poDetailsAll": report_rows,
        "date_from": display_from_s,
        "date_to": display_to_s,
        "data_scope_from": PROJECT_LIST_HISTORY_START_ISO,
        "data_scope_to": date.today().isoformat(),
        "requested_filters": requested_filters,
        "is_all_records": False,
        "truncated": len(matched_rows) >= _MAX_RETURNED_ROWS,
        "initial_display_limit": _DEFAULT_INITIAL_DISPLAY_LIMIT,
        "load_more_step": _DEFAULT_LOAD_MORE_STEP,
    }


def _fetch_pending_po_matched_rows(
    *,
    instance_name: str,
    headers: dict[str, str],
    po_no: str | None,
    date_from_s: str | None,
    date_to_s: str | None,
    project_no_api: str | None,
    project_no_local: str | None,
    supplier_api: str | None = None,
    supplier_local: str | None = None,
) -> tuple[list[dict], int, int, int | None]:
    """Fetch pending PO rows; pass filters to API when supported and match locally."""
    supplier_local = supplier_local if supplier_local is not None else supplier_api
    page = 1
    total_pages = 1
    current_page = 1
    total_records_val: int | None = None
    matched_rows: list[dict] = []

    while True:
        if page > 10000:
            break
        url = _quoteplan_pending_po_url(
            instance_name=instance_name,
            page=page,
            po_no=po_no,
            date_from=date_from_s,
            date_to=date_to_s,
            project_no=project_no_api,
            supplier=supplier_api,
        )
        req = urlrequest.Request(url, data=None, method="GET", headers=headers)
        try:
            with urlrequest.urlopen(req, timeout=60) as resp:
                raw_body = resp.read().decode("utf-8")
        except urlerror.HTTPError as e:
            detail = e.read().decode("utf-8", errors="ignore") or str(e)
            raise ValueError(_error_detail(f"QuotePlan pending PO items failed: {detail}"))
        except Exception as e:
            raise ValueError(_error_detail(f"QuotePlan pending PO items error: {e}"))

        try:
            qp_resp = json.loads(raw_body) if raw_body else {}
        except json.JSONDecodeError:
            raise ValueError(_error_detail("QuotePlan pending PO items returned invalid JSON"))

        qp_status = (qp_resp.get("status") or "").lower()
        qp_code = str(qp_resp.get("code") or "")
        if qp_status != "success" or qp_code not in ("200", "201"):
            message_from_qp = str(qp_resp.get("message") or "Failed to fetch pending PO items.").strip()
            if "no record" in message_from_qp.lower():
                total_pages = 1
                current_page = page
                break
            raise ValueError(_error_detail(f"QuotePlan error: {message_from_qp}"))

        if total_records_val is None:
            total_records_candidate = _to_int(qp_resp.get("totalRecords"))
            if total_records_candidate is not None:
                total_records_val = total_records_candidate

        total_pages_candidate = _resolve_total_pages(qp_resp)
        if total_pages_candidate is not None and total_pages_candidate > 0:
            total_pages = total_pages_candidate

        rows = _extract_po_rows(qp_resp)
        for row in rows:
            if not isinstance(row, dict):
                continue
            if not _row_matches_supplier_filter(row, supplier_local):
                continue
            if not _row_matches_project_no_filter(row, project_no_local):
                continue
            matched_rows.append(row)
            if len(matched_rows) >= _MAX_RETURNED_ROWS:
                break

        current_page = page
        if len(matched_rows) >= _MAX_RETURNED_ROWS:
            break
        if page >= total_pages:
            break
        page += 1

    return matched_rows, total_pages, current_page, total_records_val


def get_pending_po_answer_from_query(
    message: str,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
) -> dict | None:
    raw_msg = (message or "").strip()
    if not raw_msg:
        return None
    if not _is_pending_po_query(raw_msg):
        return None

    if not _has_po_pending_filters(raw_msg) and not _asks_for_all_po_records(raw_msg):
        clarification = _pending_po_clarification(raw_msg)
        if clarification:
            return clarification

    date_range = _detect_date_range_from_query(raw_msg)
    if date_range:
        date_from, date_to = _clamp_po_chatbot_date_range(date_range[0], date_range[1])
        date_from_s: str | None = date_from.isoformat()
        date_to_s: str | None = date_to.isoformat()
    else:
        date_from_s = None
        date_to_s = None
    po_no = _extract_po_no_filter(raw_msg)
    project_no = _extract_project_no_filter(raw_msg)
    supplier = _extract_vendor_filter(raw_msg)

    instance_name = _instance_name(domain_chatbot)
    if not instance_name:
        raise ValueError("Missing QuotePlan instance/domain (domain_chatbot).")
    username_header = _username(username_chatbot)
    api_key_header = _api_key(api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)
    if not has_quoteplan_permission(auth.permissions, PERM_VIEW_PO, PERM_VIEW_PO_PENDING_ITEMS):
        empty_po: dict[str, Any] = {
            "status": "Success",
            "code": "403",
            "totalPages": 0,
            "currentPage": 1,
            "totalRecords": 0,
            "displayRecords": 0,
            "poDetails": [],
        }
        return {
            "answer": PERMISSION_DENIED_PO,
            "po_list": empty_po,
        }
    token = auth.token
    headers = {
        "Authorization": "Bearer " + token,
        "Username": username_header or Username,
        "Key": api_key_header or API_KEY or "",
        "Accept": "application/json",
        "Api-Call": "Via_Chatbot",
    }

    matched_rows, total_pages, current_page, total_records_val = _fetch_pending_po_matched_rows(
        instance_name=instance_name,
        headers=headers,
        po_no=po_no,
        date_from_s=date_from_s,
        date_to_s=date_to_s,
        project_no_api=project_no,
        project_no_local=project_no,
        supplier_api=supplier,
        supplier_local=supplier,
    )
    project_no_filter_mode: str | None = "api+local" if project_no else None
    supplier_filter_mode: str | None = "api+local" if supplier else None
    # po_pending_items may ignore project_no; retry without that API filter and match locally.
    if project_no and not matched_rows:
        matched_rows, total_pages, current_page, total_records_val = _fetch_pending_po_matched_rows(
            instance_name=instance_name,
            headers=headers,
            po_no=po_no,
            date_from_s=date_from_s,
            date_to_s=date_to_s,
            project_no_api=None,
            project_no_local=project_no,
            supplier_api=supplier,
            supplier_local=supplier,
        )
        project_no_filter_mode = "local_fallback"
    # Retry without supplier API param if needed (keep local supplier match).
    if supplier and not matched_rows:
        matched_rows, total_pages, current_page, total_records_val = _fetch_pending_po_matched_rows(
            instance_name=instance_name,
            headers=headers,
            po_no=po_no,
            date_from_s=date_from_s,
            date_to_s=date_to_s,
            project_no_api=None,
            project_no_local=project_no,
            supplier_api=None,
            supplier_local=supplier,
        )
        supplier_filter_mode = "local_fallback"

    display_from_s = date_from_s
    display_to_s = date_to_s
    if date_range is None:
        obs_po_a, obs_po_b = _observed_dates_from_po_rows(matched_rows)
        if obs_po_a and obs_po_b:
            display_from_s, display_to_s = obs_po_a, obs_po_b

    report_rows = [_format_po_report_row(row) for row in matched_rows if isinstance(row, dict)]
    initial_display_limit = min(_DEFAULT_INITIAL_DISPLAY_LIMIT, len(report_rows))
    payload: dict[str, Any] = {
        "status": "Success",
        "code": "200",
        "totalPages": total_pages,
        "currentPage": current_page,
        "totalRecords": len(report_rows),
        "displayRecords": initial_display_limit,
        "poDetails": report_rows[:initial_display_limit],
        "poDetailsAll": report_rows,
        "date_from": display_from_s,
        "date_to": display_to_s,
        "data_scope_from": PROJECT_LIST_HISTORY_START_ISO,
        "data_scope_to": date.today().isoformat(),
        "requested_filters": {
            "endpoint": "po/po_pending_items",
            "po_no": po_no,
            "from": date_from_s,
            "to": date_to_s,
            "project_no": project_no,
            "project_no_filter_mode": project_no_filter_mode,
            "supplier": supplier,
            "supplier_filter_mode": supplier_filter_mode,
        },
        "is_all_records": False,
        "truncated": len(matched_rows) >= _MAX_RETURNED_ROWS,
        "initial_display_limit": _DEFAULT_INITIAL_DISPLAY_LIMIT,
        "load_more_step": _DEFAULT_LOAD_MORE_STEP,
    }

    answer = _friendly_answer(
        count=len(matched_rows),
        date_from=display_from_s,
        date_to=display_to_s,
        po_no=po_no,
        project_no=project_no,
        supplier=supplier,
        yes_no_question=_is_po_yes_no_question(raw_msg),
    )
    return {"answer": answer, "po_list": payload}


def _get_po_listing_answer_from_query(
    message: str,
    *,
    status_api: str,
    status_label: str,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
) -> dict:
    raw_msg = (message or "").strip()
    date_range = _detect_date_range_from_query(raw_msg)
    if date_range:
        date_from, date_to = _clamp_po_chatbot_date_range(date_range[0], date_range[1])
        date_from_s: str | None = date_from.isoformat()
        date_to_s: str | None = date_to.isoformat()
    else:
        date_from_s = None
        date_to_s = None

    project_no, project_name = _resolve_po_project_filters(raw_msg)
    supplier = _extract_vendor_filter(raw_msg)

    instance_name = _instance_name(domain_chatbot)
    if not instance_name:
        raise ValueError("Missing QuotePlan instance/domain (domain_chatbot).")
    username_header = _username(username_chatbot)
    api_key_header = _api_key(api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)
    if not has_quoteplan_permission(auth.permissions, PERM_VIEW_PO):
        empty_po: dict[str, Any] = {
            "status": "Success",
            "code": "403",
            "totalPages": 0,
            "currentPage": 1,
            "totalRecords": 0,
            "displayRecords": 0,
            "poDetails": [],
        }
        return {
            "answer": PERMISSION_DENIED_PO,
            "po_list": empty_po,
        }

    headers = {
        "Authorization": "Bearer " + auth.token,
        "Username": username_header or Username,
        "Key": api_key_header or API_KEY or "",
        "Accept": "application/json",
        "Api-Call": "Via_Chatbot",
    }

    page = 1
    total_pages = 1
    current_page = 1
    matched_rows: list[dict] = []
    fetch_label = status_label.replace("_", " ")

    while True:
        if page > 10000:
            break
        url = _quoteplan_po_listing_url(
            instance_name=instance_name,
            page=page,
            status=status_api,
            date_from=date_from_s,
            date_to=date_to_s,
            project_no=project_no,
        )
        req = urlrequest.Request(url, data=None, method="GET", headers=headers)
        try:
            with urlrequest.urlopen(req, timeout=60) as resp:
                raw_body = resp.read().decode("utf-8")
        except urlerror.HTTPError as e:
            detail = e.read().decode("utf-8", errors="ignore") or str(e)
            raise ValueError(_error_detail(f"QuotePlan {fetch_label} PO listing failed: {detail}"))
        except Exception as e:
            raise ValueError(_error_detail(f"QuotePlan {fetch_label} PO listing error: {e}"))

        try:
            qp_resp = json.loads(raw_body) if raw_body else {}
        except json.JSONDecodeError:
            raise ValueError(_error_detail(f"QuotePlan {fetch_label} PO listing returned invalid JSON"))

        qp_status = (qp_resp.get("status") or "").lower()
        qp_code = str(qp_resp.get("code") or "")
        if qp_status != "success" or qp_code not in ("200", "201"):
            message_from_qp = str(
                qp_resp.get("message") or f"Failed to fetch {fetch_label} POs."
            ).strip()
            if "no record" in message_from_qp.lower():
                total_pages = 1
                current_page = page
                break
            raise ValueError(_error_detail(f"QuotePlan error: {message_from_qp}"))

        total_pages_candidate = _resolve_total_pages(qp_resp)
        if total_pages_candidate is not None and total_pages_candidate > 0:
            total_pages = total_pages_candidate

        rows = _extract_po_rows(qp_resp)
        for row in rows:
            if not isinstance(row, dict):
                continue
            if not _row_matches_supplier_filter(row, supplier):
                continue
            if not _row_matches_project_name_filter(row, project_name):
                continue
            if not _row_matches_project_no_filter(row, project_no):
                continue
            matched_rows.append(row)
            if len(matched_rows) >= _MAX_RETURNED_ROWS:
                break

        current_page = page
        if len(matched_rows) >= _MAX_RETURNED_ROWS:
            break
        if page >= total_pages:
            break
        page += 1

    display_from_s = date_from_s
    display_to_s = date_to_s
    if date_range is None:
        obs_po_a, obs_po_b = _observed_dates_from_po_rows(matched_rows)
        if obs_po_a and obs_po_b:
            display_from_s, display_to_s = obs_po_a, obs_po_b

    report_rows = [_format_partial_po_list_row(row) for row in matched_rows if isinstance(row, dict)]
    payload = _build_po_list_payload(
        report_rows=report_rows,
        matched_rows=matched_rows,
        total_pages=total_pages,
        current_page=current_page,
        date_from_s=date_from_s,
        date_to_s=date_to_s,
        display_from_s=display_from_s,
        display_to_s=display_to_s,
        requested_filters={
            "endpoint": "po",
            "status": status_api,
            "from": date_from_s,
            "to": date_to_s,
            "project_no": project_no,
            "project_name": project_name,
            "supplier": supplier,
            "supplier_filter_mode": "local" if supplier else None,
            "project_name_filter_mode": "local" if project_name else None,
            "project_no_filter_mode": "local" if project_no else None,
        },
    )

    answer = _friendly_answer(
        count=len(matched_rows),
        date_from=display_from_s,
        date_to=display_to_s,
        po_no=None,
        project_no=project_no,
        project_name=project_name,
        supplier=supplier,
        status_label=status_label,
    )
    return {"answer": answer, "po_list": payload}


def get_partial_received_po_answer_from_query(
    message: str,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
) -> dict | None:
    raw_msg = (message or "").strip()
    if not raw_msg or not _is_partial_received_po_query(raw_msg):
        return None
    return get_po_status_listing_answer_from_query(
        raw_msg,
        domain_chatbot=domain_chatbot,
        username_chatbot=username_chatbot,
        api_key_chatbot=api_key_chatbot,
    )


def get_po_status_listing_answer_from_query(
    message: str,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
) -> dict | None:
    raw_msg = (message or "").strip()
    if not raw_msg:
        return None
    if not _is_po_status_listing_query(raw_msg):
        return None

    status_info = _extract_po_listing_status(raw_msg)
    if not status_info:
        return None
    status_api, status_label = status_info

    if status_api == _PO_PARTIAL_STATUS:
        if not _has_po_partial_filters(raw_msg) and not _asks_for_all_po_records(raw_msg):
            clarification = _partial_po_clarification(raw_msg)
            if clarification:
                return clarification

    return _get_po_listing_answer_from_query(
        raw_msg,
        status_api=status_api,
        status_label=status_label,
        domain_chatbot=domain_chatbot,
        username_chatbot=username_chatbot,
        api_key_chatbot=api_key_chatbot,
    )

