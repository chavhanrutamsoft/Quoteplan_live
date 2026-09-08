"""Project list (table) between dates: QuotePlan Project/ listing integration.

This module is used by the chatbot `/api/chat` flow to return structured tabular
data (count + records) for a user-selected date window, and single-project lookup
by project / quotation style reference (e.g. AI-1774872763-5000).
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
import json
import logging
import re
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest

from backend.create_project import (
    API_KEY,
    Username,
    _error_detail,
    _get_quoteplan_auth,
    _quoteplan_project_list_url_for_page,
    _api_key,
    _instance_name,
    _username,
    has_quoteplan_permission,
)
from backend.quoteplan_permissions import PERM_VIEW_PROJECT, PERMISSION_DENIED_VIEW_PROJECT
from backend.project_graphs import (
    _STATUS_ALIASES,
    _detect_statuses_from_query,
    canonical_project_status,
)
from backend.project_scope import (
    CHATBOT_PROJECT_TABLE_FULL_LIST_NOTE_EN,
    CHATBOT_PROJECT_TABLE_FULL_LIST_NOTE_HI,
    PROJECT_LIST_HISTORY_START,
    PROJECT_LIST_HISTORY_START_ISO,
    clamp_project_chatbot_date_range,
    extract_project_row_date,
    parse_project_row_value,
)

logger = logging.getLogger(__name__)


_MONTH_NAME_TOKEN_RE = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
    r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
    r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_DATE_TOKEN_RE = (
    r"(?:\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}[-/]\d{1,2}[-/]\d{4}"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH_NAME_TOKEN_RE}\s+\d{{4}}"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?[-/]\s*{_MONTH_NAME_TOKEN_RE}\s*[-/]\d{{4}}"
    rf"|{_MONTH_NAME_TOKEN_RE}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,\s*|\s+)\d{{4}})"
)

# Keys that commonly represent actual costs in varied QuotePlan payloads.
_ACTUAL_COST_KEY_RE = re.compile(
    r"(actual[\s_-]*cost|actualcost|actual.*cost|actual[\s_-]*total|actual[\s_-]*proj[\s_-]*cost)",
    flags=re.IGNORECASE,
)
_QUOTED_PRICE_KEY_RE = re.compile(
    r"(quoted[\s_-]*(price|cost|amount|total)|quotation[\s_-]*(price|amount|total|cost)|quote[\s_-]*(price|amount|total|cost))",
    flags=re.IGNORECASE,
)
_CURRENT_BOM_COST_KEY_RE = re.compile(
    r"(current[\s_-]*bom[\s_-]*cost|currentbomcost|bom[\s_-]*cost|current[\s_-]*cost|current[\s_-]*total[\s_-]*cost|total[\s_-]*cost)",
    flags=re.IGNORECASE,
)

# Keep chat responses bounded even if QuotePlan has thousands of rows.
_MAX_ALL_RECORDS_RETURNED = 2000
# Chatbot project table: at most this many rows in the API payload (10 + 10 via Load more).
_CHATBOT_PROJECT_TABLE_MAX_ROWS = 20
_INITIAL_DISPLAY_LIMIT_DEFAULT = 10
_LOAD_MORE_STEP_DEFAULT = 10
# QuotePlan chatbot-generated style: letter(s)-timestamp-random (see create_project.py).
_PROJECT_NUMBER_LIKE_RE = re.compile(r"\b[A-Za-z]{1,12}-\d{4,}-\d{3,}\b")
# Word-boundary-safe: do not treat "quote" inside "quoteplan" as a quotation reference.
_QUOTE_TOKEN_RE = r"(?:quotation|quote|quotetion|quatation)(?!\w)"

# Row fields to match against a user-supplied project / quotation reference (exact, case-insensitive).
_PROJECT_REFERENCE_KEYS = (
    "project_no",
    "projectNo",
    "project_number",
    "projectNumber",
    "quotation_no",
    "quotationNo",
    "quotation_number",
    "quotationNumber",
    "barcode",
    "invoice_no",
    "invoiceNo",
    "id",
    "project_id",
    "projectId",
)

_LOOKUP_TEXT_KEYS = (
    "project_no",
    "projectNo",
    "name",
    "project_name",
    "quotation_number",
    "quotationNumber",
    "quotation_no",
    "quotationNo",
    "customer_name",
    "customerName",
    "date_created",
    "dateCreated",
    "created_at",
    "createdAt",
    "quotation_send_date",
    "quotationSendDate",
    "quotation_date",
    "quotationDate",
    "due_date",
    "dueDate",
    "status",
)

_LOOKUP_STOPWORDS = {
    "show", "shown", "me", "please", "plz", "project", "projects", "record", "records",
    "this", "that", "the", "for", "of", "with", "and", "or", "only", "all", "list", "table",
    "customer", "status", "ke", "ki", "ka", "me", "mujhe", "dikhao", "dikhaiye", "dikhaao",
    "find", "search", "lookup", "is", "are", "from", "to", "between", "last", "month", "what",
    "name", "named", "detail", "details", "info", "information",
    "quoteplan", "modules", "module",
    # Structural wording in "quotation no …" / "quote number …" lookups, not row text filters.
    "quotation", "quote", "quotes", "quoted", "number",
}

# Tokens that must never be sent as quotation_no / quotation_number from loose
# "(quotation|quote) … <token>" regexes — e.g. "quotation projects for Boeing" would
# otherwise capture "projects" and return zero rows from the API.
_QUOTATION_CAPTURE_FALSE_POSITIVES = frozenset(
    {
        "project",
        "projects",
        "status",
        "statuses",
        "stage",
        "stages",
        "phase",
        "phases",
        "for",
        "by",
        "with",
        "from",
        "to",
        "between",
        "during",
        "list",
        "table",
        "records",
        "record",
        "rows",
        "row",
        "show",
        "shown",
        "display",
        "find",
        "search",
        "lookup",
        "which",
        "whose",
        "where",
        "customer",
        "date",
        "dates",
        "created",
        "due",
        "manager",
        "active",
        "complete",
        "completed",
        "hold",
        "cancelled",
        "canceled",
        "enquiry",
        "inquiry",
        "lost",
        "quotation",
        "quote",
        "quoted",
        "details",
        "detail",
        "information",
        "info",
        "summary",
        "summaries",
        # Relative / calendar phrases after the word "quotation" (status), not a ref token.
        "last",
        "this",
        "next",
        "previous",
        "prior",
        "year",
        "years",
        "month",
        "months",
        "week",
        "weeks",
        "quarter",
        "quarters",
        "today",
        "quoteplan",
        "modules",
        "module",
        "yesterday",
        "tomorrow",
        # Chart asks: "quotation trend …" must not capture the next word as quotation_no.
        "trend",
        "trends",
        "chart",
        "charts",
        "graph",
        "graphs",
        "dashboard",
        "breakdown",
        "pie",
        "donut",
        "bar",
        "line",
        # Status comparisons: "quotation vs active vs complete".
        "vs",
        "versus",
        "and",
        "or",
        "among",
    }
)


def _is_plausible_quotation_number_token(value: str) -> bool:
    v = (value or "").strip().lower()
    if not v:
        return False
    if v in _QUOTATION_CAPTURE_FALSE_POSITIVES:
        return False
    return True


def _normalize_lookup_query_text(message: str) -> str:
    """Normalize common misspellings so parsing is more tolerant."""
    q = (message or "").lower()
    replacements = {
        "coustomer": "customer",
        "custmer": "customer",
        "costomer": "customer",
        "stusatus": "status",
        "staus": "status",
        "statsu": "status",
        "shwon": "shown",
    }
    for src, dst in replacements.items():
        q = q.replace(src, dst)
    return q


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


def _normalize_date(d: date | None) -> str | None:
    if not d:
        return None
    return d.isoformat()


def _parse_query_date(raw: str | None) -> date | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    s = s.replace("Z", "").strip()
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s, flags=re.IGNORECASE)
    # Support textual dates typed with separators, e.g. 13-May-2026.
    s = re.sub(r"(\d{1,2})[-/]([A-Za-z]+)[-/](\d{4})", r"\1 \2 \3", s)
    s = re.sub(r"([A-Za-z]+)[-/](\d{1,2})[-/](\d{4})", r"\1 \2 \3", s)
    s = re.sub(r",", " ", s)
    s = re.sub(r"\s+", " ", s).strip()

    candidates = (
        "%Y-%m-%d",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%d.%m.%Y",
        "%d %b %Y",
        "%d %B %Y",
        "%b %d %Y",
        "%B %d %Y",
    )
    # Clamp impossible days (e.g. 2026-02-31 → 2026-02-28) so from/to ranges
    # do not collapse to the first valid date only.
    iso_m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", s)
    if iso_m:
        year, month, day = (int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3)))
        if 1 <= month <= 12:
            last_day = calendar.monthrange(year, month)[1]
            return date(year, month, min(max(day, 1), last_day))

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
    """Detect date ranges from user text.

    Supported examples:
      - "between 2026-01-01 and 2026-01-31"
      - "from 01/01/2026 to 31/01/2026"
      - "last 30 days" / "next 30 days"
      - "next week" / "next N weeks"
      - "today", "yesterday"
      - "this month", "last month"
      - "this week", "last week" (calendar Mon–Sun for last week; this week = Mon–today)
      - "January 2026" / "Jan 2026" / "2026 January"
      - "Q1 2026", "first quarter 2026"
    """
    q = (message or "").strip().lower()
    if not q:
        return None
    # Tolerate common typo variants like "yearr", "yeaar", etc.
    q = re.sub(r"\byea+r+\b", "year", q)

    today = date.today()
    due_date_token = _DATE_TOKEN_RE

    # Explicit "between/from <date1> to/and <date2>" must win over due-by parsing.
    # Example: "projects due date between 30 march 2026 to 31 march 2026"
    # should remain a bounded window (30->31), not get collapsed to history->30.
    explicit_between = re.search(
        rf"(?:between|from|(?:for\s+)?(?:dates?|period|range))\s*({due_date_token})\s*(?:and|to|till|-)\s*({due_date_token})",
        q,
        flags=re.IGNORECASE,
    )
    if explicit_between:
        d1 = _parse_query_date(explicit_between.group(1))
        d2 = _parse_query_date(explicit_between.group(2))
        if d1 and d2:
            return (d1, d2) if d1 <= d2 else (d2, d1)

    bare_date_range = re.search(
        rf"({due_date_token})\s*(?:and|to|till|-)\s*({due_date_token})",
        q,
        flags=re.IGNORECASE,
    )
    if bare_date_range:
        d1 = _parse_query_date(bare_date_range.group(1))
        d2 = _parse_query_date(bare_date_range.group(2))
        if d1 and d2:
            return (d1, d2) if d1 <= d2 else (d2, d1)

    # "between 1 April to 15 April 2026" — year only on the end date.
    shared_year_end = re.search(
        rf"(?:between|from)\s+"
        rf"(\d{{1,2}}(?:st|nd|rd|th)?)\s+({_MONTH_NAME_TOKEN_RE})\s+"
        rf"(?:and|to|till|-)\s+"
        rf"(\d{{1,2}}(?:st|nd|rd|th)?)\s+({_MONTH_NAME_TOKEN_RE})\s+"
        rf"(\d{{4}})\b",
        q,
        flags=re.IGNORECASE,
    )
    if shared_year_end:
        year = shared_year_end.group(5)
        d1 = _parse_query_date(f"{shared_year_end.group(1)} {shared_year_end.group(2)} {year}")
        d2 = _parse_query_date(f"{shared_year_end.group(3)} {shared_year_end.group(4)} {year}")
        if d1 and d2:
            return (d1, d2) if d1 <= d2 else (d2, d1)

    # "between 1 April 2026 to 15 April" — year only on the start date.
    shared_year_start = re.search(
        rf"(?:between|from)\s+"
        rf"(\d{{1,2}}(?:st|nd|rd|th)?)\s+({_MONTH_NAME_TOKEN_RE})\s+(\d{{4}})\s+"
        rf"(?:and|to|till|-)\s+"
        rf"(\d{{1,2}}(?:st|nd|rd|th)?)\s+({_MONTH_NAME_TOKEN_RE})\b",
        q,
        flags=re.IGNORECASE,
    )
    if shared_year_start:
        year = shared_year_start.group(3)
        d1 = _parse_query_date(f"{shared_year_start.group(1)} {shared_year_start.group(2)} {year}")
        d2 = _parse_query_date(f"{shared_year_start.group(4)} {shared_year_start.group(5)} {year}")
        if d1 and d2:
            return (d1, d2) if d1 <= d2 else (d2, d1)

    # "between 1/4 to 15/4/2026" — year only on the end date (slash format).
    slash_shared_year = re.search(
        r"(?:between|from)\s+"
        r"(\d{1,2}/\d{1,2})\s+"
        r"(?:and|to|till|-)\s+"
        r"(\d{1,2}/\d{1,2}/\d{4})\b",
        q,
        flags=re.IGNORECASE,
    )
    if slash_shared_year:
        end = slash_shared_year.group(2)
        year = end.rsplit("/", 1)[-1]
        d1 = _parse_query_date(f"{slash_shared_year.group(1)}/{year}")
        d2 = _parse_query_date(end)
        if d1 and d2:
            return (d1, d2) if d1 <= d2 else (d2, d1)

    # Explicit single-date asks (e.g. "date created 8 April 2026") should resolve to
    # one day, not to the whole month via the later "Month YYYY" matcher.
    m_single = re.search(_DATE_TOKEN_RE, q)
    if m_single:
        d = _parse_query_date(m_single.group(0))
        if d:
            return (d, d)

    # Due-date based queries:
    # Example: "which projects are due by 2026-01-31"
    # Example: "projects due before 31/01/2026"
    # For "due on <date>" we treat it as a single-day window.
    due_pat = re.search(
        rf"\b(due|expected\s+delivery|exp_del_date)\b\s*(?:(by|before|upto|till|on)\s*)?({due_date_token})",
        q,
        flags=re.IGNORECASE,
    )
    if due_pat:
        comparator = (due_pat.group(2) or "").strip().lower()
        target_raw = (due_pat.group(3) or "").strip()
        target_date = _parse_query_date(target_raw)
        if target_date:
            if comparator == "on":
                return (target_date, target_date)
            return (PROJECT_LIST_HISTORY_START, target_date)

    # today / aaj
    if re.search(r"\b(aaj|today)\b", q):
        return (today, today)

    # yesterday / kal
    if re.search(r"\b(yesterday|kal)\b", q):
        d = today - timedelta(days=1)
        return (d, d)

    # last N days
    m = re.search(r"\blast\s+(\d{1,4})\s*days?\b", q)
    if m:
        n = int(m.group(1))
        if n <= 0:
            return None
        return (today - timedelta(days=n), today)
    # past/previous N days
    m = re.search(r"\b(past|previous|prev)\s+(\d{1,4})\s*days?\b", q)
    if m:
        n = int(m.group(2))
        if n <= 0:
            return None
        return (today - timedelta(days=n), today)

    # next N days (inclusive window starting today)
    m = re.search(r"\bnext\s+(\d{1,4})\s*days?\b", q)
    if m:
        n = int(m.group(1))
        if n <= 0:
            return None
        return (today, today + timedelta(days=n))

    # next week (rolling 7 days forward; distinct from calendar "this week")
    if re.search(r"\bnext\s+week\b", q):
        return (today, today + timedelta(days=7))

    def _shift_month(year: int, month: int, delta_months: int) -> tuple[int, int]:
        """Shift (year, month) by delta_months and return (new_year, new_month)."""
        idx = year * 12 + (month - 1) + delta_months
        new_year = idx // 12
        new_month = (idx % 12) + 1
        return new_year, new_month

    # last month / this month (singular or plural; tolerate "curent" typo)
    if re.search(
        r"\b(last\s+months?|pichle\s*mah|last\s+mahina|pichla\s*mahina)\b",
        q,
    ):
        first_of_this_month = today.replace(day=1)
        last_of_last_month = first_of_this_month - timedelta(days=1)
        first_of_last_month = last_of_last_month.replace(day=1)
        return (first_of_last_month, last_of_last_month)

    if re.search(
        r"\b("
        r"this\s+months?|iss\s+months?|is\s+months?|"
        r"current\s+months?|cur[ei]?nt\s+months?|curent\s+months?|"
        r"is\s+mahina|current\s+mahina|yeh\s+mahina"
        r")\b",
        q,
    ):
        first = today.replace(day=1)
        if today.month == 12:
            first_next = date(today.year + 1, 1, 1)
        else:
            first_next = date(today.year, today.month + 1, 1)
        last = first_next - timedelta(days=1)
        return (first, last)

    def _monday_of(d: date) -> date:
        return d - timedelta(days=d.weekday())

    # This week (calendar week, Monday through today).
    if re.search(r"\b(this\s+week|current\s+week|is\s+hafte|iss\s+hafte)\b", q):
        start = _monday_of(today)
        return (start, today)

    # Last / previous calendar week (Monday–Sunday), not rolling 7 days (use "last 7 days" for that).
    if re.search(r"\b(last\s+week|previous\s+week|past\s+week|pichle\s+hafte|pichla\s+hafta)\b", q):
        this_monday = _monday_of(today)
        last_sunday = this_monday - timedelta(days=1)
        last_monday = last_sunday - timedelta(days=6)
        return (last_monday, last_sunday)

    # last N weeks
    m = re.search(r"\blast\s+(\d{1,4})\s*weeks?\b", q)
    if m:
        n = int(m.group(1))
        if n <= 0:
            return None
        return (today - timedelta(days=n * 7), today)

    # next N weeks (rolling, from today)
    m = re.search(r"\bnext\s+(\d{1,4})\s*weeks?\b", q)
    if m:
        n = int(m.group(1))
        if n <= 0:
            return None
        return (today, today + timedelta(days=n * 7))

    # Last N complete calendar years (e.g. "last 2 years").
    m = re.search(r"\b(last|past|previous|prev)\s+(\d{1,2})\s*years?\b", q)
    if m:
        n = int(m.group(2))
        if n <= 0:
            return None
        return (date(today.year - n, 1, 1), date(today.year - 1, 12, 31))

    # last year / this year (tolerate "last years" and possessive "last year's")
    if re.search(r"\blast\s+year(?:'?s)?\b", q):
        last_year = today.year - 1
        return (date(last_year, 1, 1), date(last_year, 12, 31))

    if re.search(r"\bthis\s+year(?:'?s)?\b|current\s+year|ytd\b", q):
        return (date(today.year, 1, 1), today)
    if re.search(r"\bthis\s+quarter\b|\bcurrent\s+quarter\b", q):
        qn = ((today.month - 1) // 3) + 1
        start_month = (qn - 1) * 3 + 1
        start = date(today.year, start_month, 1)
        end_month = start_month + 2
        _, end_day = calendar.monthrange(today.year, end_month)
        return (start, date(today.year, end_month, end_day))
    fy = re.search(r"\bfy\s*(\d{4})\s*[-/]\s*(\d{2,4})\b", q)
    if fy:
        y1 = int(fy.group(1))
        y2_raw = fy.group(2)
        y2 = int(y2_raw) if len(y2_raw) == 4 else int(str(y1)[:2] + y2_raw)
        # India-style FY assumed: Apr-1 to Mar-31
        return (date(y1, 4, 1), date(y2, 3, 31))

    _MONTH_NAME_TO_NUM: dict[str, int] = {
        "january": 1,
        "jan": 1,
        "february": 2,
        "feb": 2,
        "march": 3,
        "mar": 3,
        "april": 4,
        "apr": 4,
        "may": 5,
        "june": 6,
        "jun": 6,
        "july": 7,
        "jul": 7,
        "august": 8,
        "aug": 8,
        "september": 9,
        "sep": 9,
        "sept": 9,
        "october": 10,
        "oct": 10,
        "november": 11,
        "nov": 11,
        "december": 12,
        "dec": 12,
    }
    _month_names_alt = "|".join(sorted(_MONTH_NAME_TO_NUM.keys(), key=len, reverse=True))

    def _month_range(year: int, month: int) -> tuple[date, date] | None:
        if not (1 <= month <= 12):
            return None
        _, last_d = calendar.monthrange(year, month)
        return (date(year, month, 1), date(year, month, last_d))

    # Explicit between/from+to ranges must run before bare "Month YYYY" (mq), otherwise
    # "between 1 jan 2025 to 1 dec 2025" matches \bjan\s+2025\b and becomes all of January only.
    m_explicit_range = re.search(
        rf"(?:between|from)\s*({_DATE_TOKEN_RE})\s*(?:and|to|till|-)\s*({_DATE_TOKEN_RE})",
        q,
    )
    if m_explicit_range:
        d1 = _parse_query_date(m_explicit_range.group(1))
        d2 = _parse_query_date(m_explicit_range.group(2))
        if d1 and d2:
            return (d1, d2) if d1 <= d2 else (d2, d1)

    mq = re.search(rf"\b({_month_names_alt})\s+(\d{{4}})\b", q)
    if mq:
        mnum = _MONTH_NAME_TO_NUM.get(mq.group(1), 0)
        if mnum:
            y = int(mq.group(2))
            r = _month_range(y, mnum)
            if r:
                return r

    mq2 = re.search(rf"\b(\d{{4}})\s+({_month_names_alt})\b", q)
    if mq2:
        y = int(mq2.group(1))
        mnum = _MONTH_NAME_TO_NUM.get(mq2.group(2), 0)
        if mnum:
            r = _month_range(y, mnum)
            if r:
                return r

    # Quarters: Q1 2026, first quarter 2026, 2026 Q2
    _Q_MAP = {
        "1": (1, 3),
        "2": (4, 6),
        "3": (7, 9),
        "4": (10, 12),
        "one": (1, 3),
        "two": (4, 6),
        "three": (7, 9),
        "four": (10, 12),
        "first": (1, 3),
        "second": (4, 6),
        "third": (7, 9),
        "fourth": (10, 12),
    }
    qq = re.search(
        r"\bq\s*([1-4])\s+(\d{4})\b|\b(first|second|third|fourth)\s+quarter\s+(\d{4})\b",
        q,
    )
    if qq:
        if qq.group(1) and qq.group(2):
            qn, yr_s = qq.group(1), qq.group(2)
        else:
            qn = qq.group(3) or ""
            yr_s = qq.group(4) or ""
        span = _Q_MAP.get(qn.lower(), (0, 0))
        if span[0] and yr_s:
            y = int(yr_s)
            r = _month_range(y, span[0])
            r2 = _month_range(y, span[1])
            if r and r2:
                return (r[0], r2[1])

    qq2 = re.search(r"\b(\d{4})\s+q\s*([1-4])\b", q)
    if qq2:
        y = int(qq2.group(1))
        qn = qq2.group(2)
        span = _Q_MAP.get(qn, (0, 0))
        if span[0]:
            r = _month_range(y, span[0])
            r2 = _month_range(y, span[1])
            if r and r2:
                return (r[0], r2[1])

    def _last_n_full_months_range(n: int) -> tuple[date, date] | None:
        """Last N complete calendar months ending at end of previous month (vs today)."""
        if n <= 0:
            return None
        first_of_this_month = today.replace(day=1)
        last_of_previous_month = first_of_this_month - timedelta(days=1)
        base_start = last_of_previous_month.replace(day=1)
        new_year, new_month = _shift_month(base_start.year, base_start.month, -(n - 1))
        date_from = date(new_year, new_month, 1)
        date_to = last_of_previous_month
        return (date_from, date_to)

    _WORD_TO_MONTH_COUNT = {
        "one": 1,
        "two": 2,
        "three": 3,
        "four": 4,
        "five": 5,
        "six": 6,
        "seven": 7,
        "eight": 8,
        "nine": 9,
        "ten": 10,
        "eleven": 11,
        "twelve": 12,
    }

    # last N months (full months, ending at end of previous month)
    # Examples: "last 3 month project", "last three months projects"
    # "past 3 months" / "previous 2 months" (same window as last N full months)
    m = re.search(r"\b(past|previous|prev)\s+(\d{1,3})\s*months?\b", q)
    if m:
        n = int(m.group(2))
        r = _last_n_full_months_range(n)
        if r:
            return r

    m = re.search(r"\blast\s+(\d{1,3})\s*months?\b", q)
    if m:
        n = int(m.group(1))
        r = _last_n_full_months_range(n)
        if r:
            return r

    m = re.search(
        r"\b(past|previous|prev)\s+(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+months?\b",
        q,
    )
    if m:
        n = _WORD_TO_MONTH_COUNT.get(m.group(2), 0)
        r = _last_n_full_months_range(n)
        if r:
            return r

    m = re.search(
        r"\blast\s+(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+months?\b",
        q,
    )
    if m:
        n = _WORD_TO_MONTH_COUNT.get(m.group(1), 0)
        r = _last_n_full_months_range(n)
        if r:
            return r

    # Hindi-ish: "last 3 mahina/mahine" (best-effort)
    m = re.search(r"\blast\s+(\d{1,3})\s*mahine?s?\b", q)
    if m:
        n = int(m.group(1))
        r = _last_n_full_months_range(n)
        if r:
            return r

    # Hindi-ish: "pichle 3 mahine" / "pichla 2 mahina" (no English "last")
    m = re.search(r"\b(pichle|pichla)\s+(\d{1,3})\s*mahine?s?\b", q)
    if m:
        n = int(m.group(2))
        r = _last_n_full_months_range(n)
        if r:
            return r

    _HINDI_WORD_MONTHS = {
        "ek": 1,
        "do": 2,
        "teen": 3,
        "char": 4,
        "chaar": 4,
        "paanch": 5,
        "chhah": 6,
        "saat": 7,
        "aath": 8,
        "nau": 9,
        "das": 10,
    }
    m = re.search(
        r"\b(pichle|pichla)\s+(ek|do|teen|char|chaar|paanch|chhah|saat|aath|nau|das)\s*mahine?s?\b",
        q,
    )
    if m:
        n = _HINDI_WORD_MONTHS.get(m.group(2), 0)
        r = _last_n_full_months_range(n)
        if r:
            return r

    # Implicit window: "projects by date" / "project status by date" / Hinglish "date ke hisaab se"
    # without naming a range → current calendar month (same as explicit "this month").
    if re.search(
        r"\b("
        r"projects?\s+(by|according\s+to)\s+date|"
        r"date\s+wise\s+projects?|"
        r"project\s+status\s+(by\s+date|according\s+to\s+date)|"
        r"status\s+(by\s+date|according\s+to\s+date|date\s+wise)|"
        r"tarikh\s+ke\s+hisaab\s+se|"
        r"date\s+ke\s+hisaab\s+se"
        r")\b",
        q,
    ):
        first = today.replace(day=1)
        if today.month == 12:
            first_next = date(today.year + 1, 1, 1)
        else:
            first_next = date(today.year, today.month + 1, 1)
        last = first_next - timedelta(days=1)
        return (first, last)

    # "show current month record(s)" — month phrase + records/projects in either order.
    if re.search(
        r"\b(?:this|current|cur[ei]?nt|curent)\s+months?\b.*\b(?:record|records|project|projects)\b"
        r"|\b(?:record|records)\b.*\b(?:this|current|cur[ei]?nt|curent)\s+months?\b",
        q,
    ):
        first = today.replace(day=1)
        if today.month == 12:
            first_next = date(today.year + 1, 1, 1)
        else:
            first_next = date(today.year, today.month + 1, 1)
        last = first_next - timedelta(days=1)
        return (first, last)

    return None


def _extract_project_rows(qp_resp: dict) -> list[dict]:
    # Some QuotePlan instances return rows in both keys; merge both instead of
    # preferring only one key, otherwise valid records can be dropped.
    merged: list[dict] = []
    details = qp_resp.get("projectDetails")
    if isinstance(details, list):
        merged.extend([row for row in details if isinstance(row, dict)])
    listing = qp_resp.get("project_listing")
    if isinstance(listing, list):
        merged.extend([row for row in listing if isinstance(row, dict)])
    if not merged:
        return []

    # Deduplicate when both arrays contain the same row.
    seen: set[str] = set()
    deduped: list[dict] = []
    for row in merged:
        key = (
            str(row.get("id") or row.get("project_id") or row.get("projectId") or "").strip()
            or str(row.get("project_no") or row.get("projectNo") or row.get("project_number") or "").strip()
            or str(row.get("quotation_no") or row.get("quotationNo") or row.get("quotation_number") or "").strip()
        )
        if not key:
            key = json.dumps(row, sort_keys=True, default=str)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return deduped


def _extract_first_number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        s = value.strip().replace(",", "")
        m = re.search(r"[-+]?\d+(?:\.\d+)?", s)
        if not m:
            return None
        try:
            return float(m.group(0))
        except Exception:
            return None
    return None


def _try_json_loads(maybe_json: Any) -> Any | None:
    if maybe_json is None:
        return None
    if isinstance(maybe_json, (dict, list)):
        return maybe_json
    if not isinstance(maybe_json, str):
        return None
    s = maybe_json.strip()
    if not s:
        return None
    # Best-effort: accept JSON objects/arrays that might be nested inside strings.
    try:
        return json.loads(s)
    except Exception:
        return None


def _find_actual_cost_in_obj(obj: Any, max_depth: int = 8) -> float | None:
    """Recursively scan for key/value hints representing 'actual cost'."""
    if max_depth <= 0:
        return None

    if isinstance(obj, dict):
        # First pass: key match
        for k, v in obj.items():
            try:
                key_str = str(k or "")
            except Exception:
                key_str = ""
            if key_str and _ACTUAL_COST_KEY_RE.search(key_str):
                num = _extract_first_number(v)
                if num is not None:
                    return num

        # Second pass: recurse
        for _, v in obj.items():
            num = _find_actual_cost_in_obj(v, max_depth=max_depth - 1)
            if num is not None:
                return num

    if isinstance(obj, list):
        for it in obj:
            num = _find_actual_cost_in_obj(it, max_depth=max_depth - 1)
            if num is not None:
                return num

    # Fallback: scan string content for numeric hints.
    if isinstance(obj, str):
        if _ACTUAL_COST_KEY_RE.search(obj):
            return _extract_first_number(obj)

    return None


def _extract_actual_cost(row: dict) -> float | None:
    # Direct keys (if present).
    for k in (
        "actual_cost",
        "actualCost",
        "actualCostTotal",
        "actualcost",
        "actual_total_cost",
        "actual_total_proj_cost",
        "actualTotalProjCost",
        "total_actual_cost",
    ):
        if k in row:
            num = _extract_first_number(row.get(k))
            if num is not None:
                return num

    # Many QuotePlan variants store structured values under these fields.
    for key in ("extra_fields", "labor_extra_fields", "bom_columns", "projectextras", "project_extras", "extras"):
        base = row.get(key)
        parsed = _try_json_loads(base) or base
        found = _find_actual_cost_in_obj(parsed)
        if found is not None:
            return found

    # As a last resort, try to regex inside raw stringified row fields.
    for key in ("extra_fields", "labor_extra_fields", "bom_columns", "projectextras", "project_extras", "extras"):
        raw = row.get(key)
        if not isinstance(raw, str):
            continue
        m = re.search(r"actual[_\s-]*cost[^0-9+-]*([-+]?\d+(?:\.\d+)?)", raw, flags=re.IGNORECASE)
        if m:
            try:
                return float(m.group(1))
            except Exception:
                return None
    # Final fallback: scan all top-level keys.
    for k, v in (row or {}).items():
        if _ACTUAL_COST_KEY_RE.search(str(k or "")):
            num = _extract_first_number(v)
            if num is not None:
                return num
    return None


def _extract_quoted_price(row: dict) -> float | None:
    # Direct keys first.
    direct_keys = (
        "quoted_price",
        "quoted_cost",
        "quoted_total_cost",
        "quote_price",
        "quotation_price",
        "quotation_amount",
        "quote_amount",
        "quotation_total",
        "quote_total",
        "quoted_total",
    )
    for k in direct_keys:
        if k in row:
            num = _extract_first_number(row.get(k))
            if num is not None:
                return num

    # Reuse deep scanner for nested JSON-ish fields with quote-related keys.
    for key in ("extra_fields", "labor_extra_fields", "bom_columns", "projectextras", "project_extras", "extras"):
        base = row.get(key)
        parsed = _try_json_loads(base) or base
        if isinstance(parsed, dict):
            for dk, dv in parsed.items():
                if _QUOTED_PRICE_KEY_RE.search(str(dk or "")):
                    num = _extract_first_number(dv)
                    if num is not None:
                        return num
        elif isinstance(parsed, list):
            for it in parsed:
                if isinstance(it, dict):
                    for dk, dv in it.items():
                        if _QUOTED_PRICE_KEY_RE.search(str(dk or "")):
                            num = _extract_first_number(dv)
                            if num is not None:
                                return num

    # Last-resort scan over all row keys.
    for k, v in (row or {}).items():
        if _QUOTED_PRICE_KEY_RE.search(str(k or "")):
            num = _extract_first_number(v)
            if num is not None:
                return num
    return None


def _extract_current_bom_cost(row: dict) -> float | None:
    direct_keys = (
        "current_bom_cost",
        "currentBomCost",
        "bom_cost",
        "bomCost",
        "current_cost",
        "currentCost",
        "current_total_cost",
        "total_current_cost",
        "total_cost",
    )
    for k in direct_keys:
        if k in row:
            num = _extract_first_number(row.get(k))
            if num is not None:
                return num

    for key in ("extra_fields", "labor_extra_fields", "bom_columns", "projectextras", "project_extras", "extras"):
        base = row.get(key)
        parsed = _try_json_loads(base) or base
        if isinstance(parsed, dict):
            for dk, dv in parsed.items():
                if _CURRENT_BOM_COST_KEY_RE.search(str(dk or "")):
                    num = _extract_first_number(dv)
                    if num is not None:
                        return num
        elif isinstance(parsed, list):
            for it in parsed:
                if isinstance(it, dict):
                    for dk, dv in it.items():
                        if _CURRENT_BOM_COST_KEY_RE.search(str(dk or "")):
                            num = _extract_first_number(dv)
                            if num is not None:
                                return num
    # Final fallback: scan all top-level keys.
    for k, v in (row or {}).items():
        if _CURRENT_BOM_COST_KEY_RE.search(str(k or "")):
            num = _extract_first_number(v)
            if num is not None:
                return num
    return None


def _observed_dates_from_project_details(details: list[dict]) -> tuple[str | None, str | None]:
    """Min/max dates from returned project rows (for display instead of API default 2015-01-01)."""
    lo: date | None = None
    hi: date | None = None
    for row in details:
        if not isinstance(row, dict):
            continue
        d = extract_project_row_date(row)
        if d is None:
            continue
        if lo is None or d < lo:
            lo = d
        if hi is None or d > hi:
            hi = d
    if lo and hi:
        return (lo.isoformat(), hi.isoformat())
    return (None, None)


def _row_created_date_for_list_window(row: dict) -> date | None:
    """Created / quotation date for list windows (not modify ``date`` used by API from/to)."""
    for key in (
        "date_created",
        "dateCreated",
        "created_at",
        "createdAt",
        "created_date",
        "createdDate",
        "quotation_send_date",
        "quotationSendDate",
        "quotation_date",
        "quotationDate",
        "project_date",
        "projectDate",
    ):
        if key in row:
            parsed = parse_project_row_value(row.get(key))
            if parsed:
                return parsed
    return None


def _explicit_created_date_intent(message: str) -> bool:
    """True when user filters by project creation date (not due / delivery date)."""
    q = (message or "").strip().lower()
    if not q or _due_listing_intent(message):
        return False
    return bool(
        re.search(
            r"\b(?:date\s+created|created\s+date|creation\s+date|created\s+on|"
            r"create\s+date|date\s+of\s+creation|project\s+created|by\s+date\s+created)\b",
            q,
        )
    )


def _project_row_dedupe_key(row: dict) -> str:
    for key in (
        "id",
        "project_id",
        "projectId",
        "project_no",
        "projectNo",
        "project_number",
        "projectNumber",
        "quotation_no",
        "quotationNo",
        "quotation_number",
        "quotationNumber",
    ):
        val = str((row or {}).get(key) or "").strip()
        if val:
            return f"{key}:{val.lower()}"
    return json.dumps(row or {}, sort_keys=True, default=str)


def _row_due_date_for_list_window(row: dict) -> date | None:
    """Due / expected-delivery date (QuotePlan key naming varies by instance)."""
    for key in (
        "due_date",
        "dueDate",
        "exp_del_date",
        "expDelDate",
        "expected_delivery_date",
        "expectedDeliveryDate",
        "Expected Delivery Date",
    ):
        if key in row:
            parsed = parse_project_row_value(row.get(key))
            if parsed:
                return parsed
    return None


def _extract_project_fields_for_ui(row: dict) -> dict:
    """Return a record dict suitable for UI table cells (without dropping other columns)."""
    # Keep everything QuotePlan returned; UI will pick the specific keys it needs.
    out = dict(row or {})
    # Add normalized field for the table.
    actual_cost = _extract_actual_cost(out)
    out["actual_cost"] = actual_cost
    quoted_price = _extract_quoted_price(out)
    out["quoted_price"] = quoted_price
    current_bom_cost = _extract_current_bom_cost(out)
    out["current_bom_cost"] = current_bom_cost
    return out


def _lookup_cost_fields_missing(row: dict) -> bool:
    return (
        _extract_actual_cost(row) is None
        or _extract_current_bom_cost(row) is None
        or _extract_quoted_price(row) is None
    )


def _try_enrich_lookup_costs_from_pnl(
    row: dict,
    *,
    domain_chatbot: str | None,
    username_chatbot: str | None,
    api_key_chatbot: str | None,
) -> dict:
    """Fill lookup row cost fields from project_pnl endpoint when list API omits them."""
    if not isinstance(row, dict):
        return row
    if not _lookup_cost_fields_missing(row):
        return row

    project_no = str(row.get("project_no") or row.get("projectNo") or row.get("project_number") or "").strip()
    quotation_no = str(
        row.get("quotation_no")
        or row.get("quotationNo")
        or row.get("quotation_number")
        or row.get("quotationNumber")
        or ""
    ).strip()
    if not project_no and not quotation_no:
        return row

    try:
        # Local import avoids hard coupling at module import time.
        from backend.project_pnl import fetch_project_pnl  # type: ignore

        raw_resp, pnl_rows = fetch_project_pnl(
            limit=1,
            page=1,
            project_no=project_no or None,
            quotation_no=quotation_no or None,
            quotation_number=quotation_no or None,
            domain_chatbot=domain_chatbot,
            username_chatbot=username_chatbot,
            api_key_chatbot=api_key_chatbot,
        )
        _ = raw_resp  # keep for future debugging extension
        if not pnl_rows:
            return row
        pnl_row = pnl_rows[0] if isinstance(pnl_rows[0], dict) else None
        if not pnl_row:
            return row

        merged = dict(row)
        # Let existing extractors normalize keys and formats.
        if _extract_actual_cost(merged) is None:
            v = _extract_actual_cost(pnl_row)
            if v is not None:
                merged["actual_cost"] = v
        if _extract_current_bom_cost(merged) is None:
            v = _extract_current_bom_cost(pnl_row)
            if v is not None:
                merged["current_bom_cost"] = v
        if _extract_quoted_price(merged) is None:
            v = _extract_quoted_price(pnl_row)
            if v is not None:
                merged["quoted_price"] = v
        return _extract_project_fields_for_ui(merged)
    except Exception as e:
        logger.debug("Lookup cost enrichment from P&L skipped: %s", e)
        return row


def _should_show_all_records(message: str) -> bool:
    q = (message or "").lower()
    # English
    if re.search(r"\b(all|overall)\b", q) and re.search(r"\b(record|records|all\s+records|all\s+rows)\b", q):
        return True
    if re.search(r"\ball\s+record", q) or re.search(r"\ball\s+rows", q):
        return True
    # Hindi-ish
    if re.search(r"\b(sab|saare|saari|poore|poori)\b", q):
        return True
    return False


def _due_listing_intent(message: str) -> bool:
    """True when the user is asking about project *due* / delivery dates (not only created/quotation dates).

    Excludes activity/task reminder questions (To-Do / notes docs) that merely say \"due\".
    """
    q = (message or "").lower()
    # Reminder / notification behaviour → RAG docs, not project due-date listing.
    if re.search(r"\b(reminders?|notifications?|alerts?)\b", q):
        return False
    # "activity/task is due" without projects → documentation (calendar / To-Do), not project list.
    if re.search(r"\b(activit(?:y|ies)|tasks?|to-?dos?|appointments?|calendar)\b", q):
        if not re.search(r"\bprojects?\b", q):
            return False
    # Financial balance/invoice due — not project delivery due-date listing.
    if re.search(
        r"\b("
        r"balance\s+due|amount\s+due|payment\s+due|outstanding\s+balance|"
        r"invoice\s+number|payment\s+date|a/?r\b|account\s+receivable"
        r")\b",
        q,
    ):
        if not re.search(r"\bprojects?\b", q):
            return False
    if re.search(r"\b(due|deadline|expected\s+delivery|exp_del_date)\b", q):
        return True
    if re.search(r"\b(delivery\s+date|deliver\s+by|to\s+be\s+delivered)\b", q):
        return True
    return False


def _looks_like_stock_report_documentation_question(message: str) -> bool:
    """Stock Reports module how-to / overview asks (RAG), not live project list APIs.

    'Stock By Project' is a report name — the word *project* must not route to project APIs.
    """
    q = (message or "").strip().lower()
    if not q:
        return False
    stock_report = re.search(
        r"\b("
        r"stock\s+reports?|"
        r"current\s+stock(?:\s+report)?|"
        r"historical\s+stock|"
        r"stock\s+history|"
        r"stock\s+by\s+project(?:\s+on\s+previous\s+date)?(?:\s+report)?|"
        r"stock\s+on\s+previous\s+date(?:\s+report)?|"
        r"project[\s-]wise\s+(?:stock|inventory)|"
        r"stock\s+for\s+(?:a\s+)?(?:specific\s+)?projects?|"
        r"inventory\s+for\s+(?:a\s+)?(?:specific\s+)?projects?|"
        r"view\s+stock(?:\s+by\s+project|\s+on\s+previous\s+date|\s+current|\s+reports?)?|"
        r"quantity\s+in\s+hand(?:\s+in\s+(?:current\s+)?stock\s+report)?"
        r")\b",
        q,
    )
    project_stock_ask = bool(
        re.search(r"\b(stock|inventory)\b", q)
        and re.search(r"\bprojects?\b", q)
        and re.search(
            r"\b("
            r"historical|history|previous\s+date|past\s+date|as\s+on\s+date|"
            r"specific\s+project|project[\s-]wise|for\s+(?:a\s+)?project"
            r")\b",
            q,
        )
    )
    if not stock_report and not project_stock_ask:
        return False
    if re.search(
        r"\b(show|shown|display|find|lookup|search|list|table|records?|rows?|give\s+me)\b",
        q,
    ) and not re.search(
        r"\b("
        r"how|what|which|explain|overview|purpose|columns?|navigate|export|"
        r"calculated|calculation|steps?|introduction|summary|description|"
        r"can|could|view|see|check"
        r")\b",
        q,
    ):
        return False
    if re.search(
        r"\b("
        r"how|what|explain|overview|purpose|introduction|summary|"
        r"information|details|fields?|displayed|shown|"
        r"columns?|navigate|export|calculated|calculation|which|where|steps?|"
        r"can\s+i\s+(?:view|see|check|get)|could\s+i\s+(?:view|see|check|get)"
        r")\b",
        q,
    ):
        return True
    if re.match(r"^(?:can|could|is|are|will|should|do|does|what|how|which|explain)\b", q):
        return True
    return bool(re.search(r"\b(overview|introduction|summary|description)\b", q))


def _looks_like_reports_module_documentation_question(message: str) -> bool:
    """Reports Module how-to / navigation / overview (RAG), not live project list APIs.

    Report names often contain 'project' (Stock By Project, Project Wise MR Report) —
    that word must not route to project table APIs.
    """
    q = (message or "").strip().lower()
    if not q:
        return False
    named_report = re.search(
        r"\b("
        r"material\s+released?\s+report|"
        r"project[\s-]wise\s+mr\s+report|"
        r"mr\s+report|"
        r"material\s+release\s+report|"
        r"so\s+report|sales\s+order\s+report|"
        r"po\s+report|purchase\s+order\s+report|"
        r"timesheet\s+report|"
        r"consolidated\s+so\s+report|"
        r"pending\s+items?\s+report|"
        r"invoice\s+report|"
        r"grn\s+report|"
        r"grn\s+items?\s+report|"
        r"tracking\s+report|"
        r"ledger\s+report|"
        r"aging\s+report|"
        r"view\s+[\w\s/]+\s+report|"
        r"\breports?\s+module\b"
        r")\b",
        q,
    )
    has_report_word = bool(re.search(r"\breports?\b", q))
    if not named_report and not has_report_word:
        return False
    if re.search(
        r"\b(show|shown|display|find|lookup|search|list|table|records?|rows?|give\s+me)\b",
        q,
    ) and not re.search(
        r"\b("
        r"how|what|which|explain|overview|purpose|columns?|navigate|navigation|export|"
        r"calculated|calculation|steps?|introduction|summary|description|"
        r"can|could|view|see|check"
        r")\b",
        q,
    ):
        return False
    if re.search(
        r"\b("
        r"how|what|explain|overview|purpose|introduction|summary|"
        r"information|details|fields?|displayed|shown|"
        r"columns?|navigate|navigation|export|calculated|calculation|which|where|steps?|"
        r"can\s+i\s+(?:view|see|check|get)|could\s+i\s+(?:view|see|check|get)"
        r")\b",
        q,
    ):
        return True
    if re.match(r"^(?:can|could|is|are|will|should|do|does|what|how|which|explain)\b", q):
        return True
    if named_report:
        return True
    return bool(re.search(r"\b(overview|introduction|summary|description)\b", q))


def _looks_like_module_advanced_search_documentation_question(message: str) -> bool:
    """Advanced Search in ERP modules (AR, Invoice, PO, …) — RAG docs, not live project list."""
    q = (message or "").strip().lower()
    if not q or not re.search(r"\badvanced\s+search\b", q):
        return False
    if re.search(
        r"\b(show|shown|display|list|give\s+me|export|download)\b",
        q,
    ) and not re.search(r"\b(?:can|could|how|what|is|are|will|should)\b", q):
        return False
    module_ctx = re.search(
        r"\b("
        r"a/?r\b|account\s+receivable|invoice|invoices|"
        r"po\b|purchase\s+orders?|so\b|sales\s+orders?|"
        r"pr\b|purchase\s+requisit(?:ions?)?|grn\b|"
        r"lead|leads|contact|contacts|vendor|vendors|"
        r"item\s+master|bom\b|timesheet|expense|work\s+orders?"
        r")\b",
        q,
    )
    if not module_ctx and not re.search(r"\bprojects?\b", q):
        return False
    if re.match(
        r"^(?:can|could|how|what|is|are|will|should|do|does|which|where)\b",
        q,
    ):
        return True
    if re.search(r"\b(can|could)\s+(?:i|we)\s+use\s+advanced\s+search\b", q):
        return True
    return False


def _looks_like_project_bom_configuration_question(message: str) -> bool:
    """True for BOM / field-mapping how-to (RAG), not tabular project listing."""
    q = (message or "").strip().lower()
    if not q:
        return False
    if not re.search(
        r"\b(how|how\s+to|kaise|kese|कैसे|steps?|process|procedure|guide|help|tutorial|explain)\b",
        q,
    ):
        return False
    if re.search(r"\b(bom|bill\s+of\s+materials?)\b", q):
        return True
    if re.search(r"\b(map|mapping|mapped)\b", q):
        return True
    if re.search(r"\b(variable|variables)\b", q):
        return True
    if re.search(r"\b(extra\s+field|custom\s+field|bom\s+column)\b", q):
        return True
    return False


def _looks_like_bom_feature_explanation_question(message: str) -> bool:
    """True for BOM feature names/titles that should route to docs/videos."""
    q = (message or "").strip().lower()
    if not q:
        return False
    if not re.search(r"\bbom\b", q):
        return False
    if re.search(r"\b(as[\s-]*sold|current)\b", q) and re.search(r"\breplace\b", q):
        return True
    if re.search(r"\bdifference\b", q) and re.search(r"\b(as[\s-]*sold|current)\b", q):
        return True
    # Notes / columns / spreadsheet-vs-folder BOM how-tos (not catalog-item project lookup).
    if re.search(r"\b(notes?|comments?|column|columns)\b", q) and re.search(
        r"\b(mm|material\s+management|spreadsheet|folder[\s-]?type)\b",
        q,
    ):
        return True
    if re.search(r"\b(spreadsheet|folder)[\s-]?type\b", q) and re.search(
        r"\b(where|how|which|enter|write|add|appear|show|reflect)\b",
        q,
    ):
        return True
    return False


def _looks_like_issue_or_troubleshooting_question(message: str) -> bool:
    """True for problem reports (RAG), not project list/lookup APIs.

    Examples: "not able to select project in SO", "cannot save PO", "dropdown disabled".
    """
    q = (message or "").strip().lower()
    if not q:
        return False
    trouble = re.search(
        r"\b("
        r"not\s+able|unable|can\s*not|cannot|can't|won't|wouldn't|doesn'?t\s+work|"
        r"not\s+working|not\s+work|having\s+(?:a\s+)?(?:issue|problem|trouble)|"
        r"(?:getting\s+)?(?:an?\s+)?error|something\s+wrong|why\s+(?:can'?t|cannot|am\s+i\s+unable)|"
        r"how\s+(?:do\s+i\s+)?fix|stuck|blocked|greyed\s+out|grayed\s+out|disabled"
        r")\b",
        q,
    )
    if not trouble:
        return False
    # Require QuotePlan feature context so "unable to help" does not false-positive.
    feature_context = re.search(
        r"\b("
        r"select|choose|pick|dropdown|field|button|screen|module|tab|form|save|submit|"
        r"open|click|enter|add|remove|delete|update|edit|access|login|upload|download|"
        r"project|projects|so|sales\s+orders?|po|purchase\s+orders?|bom|timesheet|"
        r"invoice|quote|quotation|lead|grn|mr|pr|customer|supplier|vendor"
        r")\b",
        q,
    )
    return bool(feature_context)


_MODULE_WORKFLOW_CONTEXT_RE = re.compile(
    r"\b("
    r"work\s*orders?|sales\s*orders?|purchase\s*orders?|purchase\s*requisit(?:ions?)?|"
    r"delivery\s*challans?|goods?\s*receipt(?:\s*notes?)?|material\s*requisit(?:ions?)?|"
    r"timesheets?|invoices?|inspection\s*calls?|dispatch\s*instructions?|"
    r"bom|grn|dc|so|wo|po|pr|mr"
    r")\b",
    re.IGNORECASE,
)


def _looks_like_module_workflow_policy_question(message: str) -> bool:
    """True for module workflow yes/no asks (RAG), not project table APIs.

    Examples: "Can I create a work order without selecting a project?"
    """
    q = (message or "").strip().lower()
    if not q:
        return False
    if re.search(
        r"\b(show|shown|display|find|lookup|search|list|table|records?|rows?|"
        r"give\s+me|dikhao|dikhaiye|dikhaao|export|download)\b",
        q,
    ):
        return False
    if re.search(r"\b(how\s+many|count|number\s+of|no\s+of|no\.\s*of|are\s+there|kitne)\b", q):
        return False
    if not re.match(r"^(?:can|could|is|are|do|does|must|need|should|will|would)\b", q):
        return False
    if not _MODULE_WORKFLOW_CONTEXT_RE.search(q):
        return False
    if re.search(r"\b(?:without|required|need(?:ed)?|mandatory|must)\b", q):
        return True
    if re.search(r"\b(?:select(?:ing)?|choos(?:ing|e)|pick(?:ing)?)\b", q) and re.search(
        r"\bprojects?\b",
        q,
    ):
        return True
    if re.search(r"\b(?:create|creat|generat|open|use|from|link(?:ed)?)\b", q):
        return True
    return False


def _looks_like_knowledge_or_policy_question(message: str) -> bool:
    """True for conceptual yes/no or policy asks (RAG), not live project/API tables.

    Examples: "Can dummy items be reused across different projects?", "Is BOM shared between projects?"
    Examples: "Will I receive a reminder before an activity is due?"
    """
    q = (message or "").strip().lower()
    if not q:
        return False
    if _looks_like_module_workflow_policy_question(message):
        return True
    if re.search(
        r"\b(show|shown|display|find|lookup|search|list|table|records?|rows?|"
        r"give\s+me|dikhao|dikhaiye|dikhaao|export|download)\b",
        q,
    ):
        return False
    if re.search(r"\b(how\s+many|count|number\s+of|no\s+of|no\.\s*of|are\s+there|kitne)\b", q):
        if _is_documentation_count_question(message):
            return True
        return False
    # Feature behaviour yes/no (reminders, notifications, activities / To-Do).
    if re.match(r"^(?:can|could|is|are|will|should|would|do|does|did|may|might|who)\b", q):
        if re.search(
            r"\b("
            r"reminders?|notifications?|alerts?|notified|receives?|gets?|"
            r"activit(?:y|ies)|to-?dos?|tasks?\s+due|before\s+(?:an?\s+)?activit|"
            r"pending\s+report|report\s+notification|overdue"
            r")\b",
            q,
        ):
            return True
    conceptual = re.search(
        r"\b("
        r"reuse[d]?|reusable|recycl|allowed|permitted|possible|support(?:ed)?|"
        r"enable[d]?|disable[d]?|difference|mean(?:ing)?|compare[d]?|versus|vs\.?|"
        r"across|between|share[d]?|same\s+\w+|transfer(?:red)?|carry[\s-]?over|"
        r"interchangeab|duplicate[d]?|global|company[\s-]wide|multiple\s+projects?|"
        r"remain|retained|kept|preserved|reminder|notification|receives?|"
        r"kya|matlab|kaise|kese|मतलब|क्या|कैसे"
        r")\b",
        q,
    )
    if not conceptual:
        return False
    if re.match(
        r"^(?:can|could|is|are|will|should|would|do|does|did|may|might)\b",
        q,
    ):
        return True
    if re.search(
        r"\b(can|could|is|are|will|should|would|do|does)\s+"
        r"(?:a|an|the|dummy|any|one|same|multiple|different|other)?\s*"
        r"(?:\w+\s+){0,4}?(?:items?|item|bom|catalog|dummy)\b",
        q,
    ):
        return True
    if re.search(r"^\s*(?:what|why|when|where)\s+(?:is|are|was|were|does|do|can|could)\b", q):
        return True
    # Conceptual meaning / compare ask without a concrete project ref → docs.
    # Works for English and Hinglish ("matlab kya", "difference …", awkward word order).
    if conceptual:
        try:
            if not _extract_project_number_candidate(message or ""):
                return True
        except Exception:
            return True
    return False


def _looks_like_ui_feature_explanation_question(message: str) -> bool:
    """True for 'what is the X tab/view' asks about QuotePlan UI (RAG), not project lookup."""
    q = (message or "").strip().lower()
    if not q:
        return False
    # Project 360° / item history 360° — feature names, not project number 360.
    if re.search(r"\bproject\s+360\b", q):
        return True
    if re.search(r"\b360\s*°?\s*(?:degree|deg\.?)\b", q):
        return True
    if re.search(
        r"\b(?:what|which|where|why|how\s+(?:does|do|can|is|are)|explain|purpose)\b",
        q,
    ) and re.search(
        r"\b(?:tab|tabs|view|views|module|modules|screen|screens|panel|panels|"
        r"section|sections|page|pages|feature|features)\b",
        q,
    ):
        if re.search(
            r"\b(show|shown|display|find|lookup|search|list|table|records?|open)\b",
            q,
        ):
            return False
        return True
    return False


def _looks_like_quoteplan_modules_question(message: str) -> bool:
    """True for asks about QuotePlan module names/menus (RAG), not project lookup APIs."""
    q = (message or "").strip().lower()
    if not q:
        return False
    if not re.search(r"\bmodules?\b", q):
        return False
    if re.search(r"\b(?:quote\s*plan|quoteplan)\b", q):
        return True
    if re.search(r"\b(?:list|name|names|all|available|menu|menus)\b", q) and re.search(
        r"\b(?:quote\s*plan|quoteplan|erp|software|system|application|app)\b",
        q,
    ):
        return True
    return False


def _looks_like_bom_item_copy_question(message: str) -> bool:
    """True for Copy From BOM / copy items between projects (RAG), not Project Copy & Create."""
    q = (message or "").strip().lower()
    if not q:
        return False
    if not re.search(r"\bcop(?:y|ied|ying)\b", q):
        return False
    if re.search(r"\bcopy\s*&\s*create\b", q):
        return False
    if re.search(r"\bitems?\b", q) and re.search(r"\b(?:projects?|bom)\b", q):
        return True
    return False


def _looks_like_material_transfer_documentation_question(message: str) -> bool:
    """True for MM transfer-material (incl. bulk / by PO) how-tos — RAG, not Copy & Create.

    Examples:
      - Transfer material from one project to another in bulk based on PO of destination project
      - How to transfer material project to project
    """
    q = (message or "").strip().lower()
    if not q:
        return False
    # Live "show/list projects" stays on project APIs.
    if re.search(
        r"\b(show|shown|display|list|give\s+me|export|download)\b",
        q,
    ) and not re.search(r"\b(transfer|move|how|can|what|where)\b", q):
        return False
    if re.search(r"\btransfer\s+material(?:s)?\b", q):
        return True
    if re.search(r"\bmaterial(?:s)?\s+transfer\b", q):
        return True
    if re.search(r"\bbulk\s+(?:material\s+)?transfer\b", q):
        return True
    if (
        re.search(r"\b(transfer|move)\b", q)
        and re.search(r"\b(material|materials|stock|inventory)\b", q)
        and re.search(r"\bprojects?\b", q)
    ):
        return True
    return False


def _looks_like_project_module_documentation_question(message: str) -> bool:
    """True for Project module UI how-to / feature explanation (RAG), not live project APIs."""
    q = (message or "").strip().lower()
    if not q:
        return False

    # Concrete project reference with a live verb → agent action, not documentation.
    try:
        ref = _extract_project_number_candidate(message or "")
    except Exception:
        ref = None
    if ref and re.search(r"\b(copy|create|delete|modify)\b", q):
        if not re.search(
            r"\b(how|what\s+(?:information|details|happens)|which\s+details)\b",
            q,
        ):
            return False

    has_project = bool(
        re.search(r"\bprojects?\b", q)
        or re.search(r"\bcopy\s*&\s*create\b", q)
        or re.search(r"\bproject\s+(?:p\s*&\s*l|360)\b", q)
    )
    if not has_project:
        return False

    # BOM item copy between projects is a separate BOM feature, not Project module copy.
    if re.search(r"\bbom\b", q) and re.search(r"\bcop(?:y|ied|ying)\b", q):
        return False
    if re.search(r"\bcop(?:y|ied|ying)\b", q) and re.search(r"\bitems?\b", q):
        return False

    if re.search(r"\bcopy\s*&\s*create\b", q):
        return True
    if re.search(r"\bcop(?:y|ied|ying)\b", q) and re.search(
        r"\b(information|details|data|gets?\s+copied|not\s+copied|number|quotation|"
        r"remain|retained|kept|preserved|setting|settings)\b",
        q,
    ):
        return True
    if re.search(r"\bcop(?:y|ied|ying)\b", q) and re.search(r"\bprojects?\b", q):
        if re.match(
            r"^(?:does|do|is|are|will|would|should|can|could|what|which|why)\b",
            q,
        ):
            return True
        if re.search(r"\b(when\s+i\s+cop(?:y|ied|ying)|carry[\s-]?over)\b", q):
            return True
    if re.search(r"\bproject\s+number\b", q) and re.search(r"\bquotation\b", q):
        return True

    instructional = re.search(
        r"\b("
        r"how|how\s+to|how\s+do|how\s+can|how\s+should|"
        r"where\s+(?:can|do|should|to)|"
        r"what\s+(?:is|are|details|information|happens)|"
        r"which\s+(?:details|fields)|"
        r"can\s+i|explain|difference|affect|impact|view"
        r")\b",
        q,
    )
    project_feature = re.search(
        r"\b("
        r"quotation\s+to\s+active|status\s+(?:from|changes?\s+from|change)\s+quotation|"
        r"advanced\s+search|export\s+(?:the\s+)?project\s+list|"
        r"search\s+(?:for\s+)?(?:an?\s+)?existing\s+project|"
        r"search\s+(?:for\s+)?(?:a\s+)?project\s+by|"
        r"modify(?:ing)?\s+(?:an?\s+)?(?:existing\s+)?project|"
        r"modifying\s+(?:a\s+)?project|"
        r"change\s+(?:while\s+)?modifying\s+(?:a\s+)?project|"
        r"delete\s+(?:a\s+)?project|"
        r"assign\s+(?:users?|tasks?|labor)|"
        r"(?:add|assign)\s+(?:or\s+assign\s+)?tasks?|"
        r"(?:add\s+(?:a\s+)?)?(?:note|activity)|"
        r"share\s+(?:a\s+)?project\s+note|"
        r"project\s+p\s*&\s*l|"
        r"total\s+material|material\s+cost|"
        r"material.{0,25}labor.{0,25}expense|"
        r"po.{0,40}(?:pr|grn|mr)|"
        r"(?:pr|grn|mr).{0,40}activit"
        r")\b",
        q,
    )
    if instructional and project_feature:
        return True

    return False


def _looks_like_information_question_not_live_action(message: str) -> bool:
    """True when the user wants documentation, not a live project/API table action."""
    if not _looks_like_documentation_question(message):
        return False
    return not _looks_like_project_list_request(message)


_PROJECT_ROLE_PHRASE_RE = re.compile(
    r"\bproject\s+(?:manager|supervisor|engineer|coordinator|lead|owner)\b",
    re.IGNORECASE,
)


def _query_without_project_roles(message: str) -> str:
    """Strip role phrases so 'project manager' does not match live project listing."""
    return _PROJECT_ROLE_PHRASE_RE.sub(" ", message or "")


def _mentions_live_project_entity(message: str) -> bool:
    """True when the user asks about project records, not role names like 'project manager'."""
    q = _query_without_project_roles(message).strip().lower()
    if re.search(r"\bprojects\b", q):
        return True
    if re.search(r"\bproject\s+(?:no|number|id|list|status)\b", q):
        return True
    if re.search(r"\bproject\s+status\b", q):
        return True
    if re.search(r"\bproject\b", q) and re.search(
        r"\b(show|shown|display|list|find|lookup|search|give|latest|newest|oldest|top|recent)\b",
        q,
    ):
        return True
    return False


def _is_documentation_count_question(message: str) -> bool:
    """'how many methods/ways to create X' — documentation overview, not live API count."""
    q = (message or "").strip().lower()
    if not re.search(r"\b(how\s+many|number\s+of|no\s+of|no\.\s+of)\b", q):
        return False
    if re.search(r"\b(?:methods?|ways?|options?)\b", q) and re.search(
        r"\b(?:create|delete|modify|copy|import|export|add|make|generate)\b",
        q,
    ):
        return True
    try:
        from backend.rag import _is_methods_overview_question

        return _is_methods_overview_question(message)
    except Exception:
        return False


def _is_live_data_count_question(message: str) -> bool:
    """Live count asks (how many active projects) — agent/API, not documentation."""
    q = (message or "").strip().lower()
    if not re.search(r"\b(how\s+many|count|number\s+of|no\s+of|no\.\s+of|kitne|कितने)\b", q):
        return False
    return not _is_documentation_count_question(message)


def _looks_like_timesheet_expense_policy_question(message: str) -> bool:
    """Timesheet/expense approval, rejection, or status-outcome policy (RAG docs)."""
    q = (message or "").strip().lower()
    if not q:
        return False
    module = bool(
        re.search(r"\b(?:timesheet|time\s+sheets?|expensesheet|expense\s+sheets?)\b", q)
    )
    if not module:
        return False
    if re.search(
        r"\b(?:"
        r"approv(?:e|al|ed)?|reject(?:ed|ion|s)?|supervisor|manager|client|"
        r"last\s+status|final\s+status|status\s+updates?"
        r")\b",
        q,
    ):
        return True
    try:
        from backend.rag import (
            _is_status_outcome_question,
            _query_is_approval_status_workflow_question,
        )

        return _is_status_outcome_question(message) or _query_is_approval_status_workflow_question(
            message
        )
    except Exception:
        return False


def _looks_like_documentation_question(message: str) -> bool:
    """True for how-to / setup / configuration asks (RAG), not live project table APIs."""
    q = (message or "").strip().lower()
    if not q:
        return False
    if _looks_like_timesheet_expense_policy_question(message):
        return True
    if _is_documentation_count_question(message):
        return True
    if _looks_like_bom_feature_explanation_question(message):
        return True
    if _looks_like_bom_item_copy_question(message):
        return True
    if _looks_like_material_transfer_documentation_question(message):
        return True
    if _looks_like_module_advanced_search_documentation_question(message):
        return True
    if _looks_like_stock_report_documentation_question(message):
        return True
    if _looks_like_reports_module_documentation_question(message):
        return True
    if _looks_like_project_module_documentation_question(message):
        return True
    if _looks_like_knowledge_or_policy_question(message):
        return True
    try:
        from backend.po_operations import _looks_like_po_documentation_question

        if _looks_like_po_documentation_question(message):
            return True
    except Exception:
        pass
    if _looks_like_issue_or_troubleshooting_question(message):
        return True
    if _looks_like_project_bom_configuration_question(message):
        return True
    if _looks_like_ui_feature_explanation_question(message):
        return True
    if _looks_like_quoteplan_modules_question(message):
        return True
    # Live status/count listing is handled by project-graph handlers, not documentation.
    if _is_live_data_count_question(message):
        return False
    explicit_project_data_ask = bool(
        re.search(
            r"\b(list|table|records?|rows?|columns?)\b",
            q,
        )
        and _mentions_live_project_entity(message)
        or re.search(
            r"\b(show|shown|display|find|lookup|search|dikhao|dikhaiye|dikhaao|give\s+me)\b.{0,25}\bprojects?\b",
            _query_without_project_roles(message).lower(),
        )
        or re.search(
            r"\bprojects?\b.{0,25}\b(show|shown|display|find|lookup|search|list|table)\b",
            _query_without_project_roles(message).lower(),
        )
    )
    how_pat = (
        r"\b(how|how\s+to|how\s+do\s+i|how\s+can\s+i|how\s+should\s+i|"
        r"where\s+should\s+i|where\s+do\s+i|where\s+can\s+i|where\s+to|"
        r"which\s+(?:column|field|tab|screen|option)|"
        r"kaise|kese|कैसे|steps?|process|procedure|guide|tutorial|explain|walk\s+me\s+through)\b"
    )
    if re.search(how_pat, q):
        return not explicit_project_data_ask
    config_topics = (
        r"\bbulk\s+(assign|link|apply)\b",
        r"\bglobal\s+settings\b",
        r"\bapply\s+global\s+settings\b",
        r"\b(bulk\s+)?link(?:ing)?\s+.{0,30}\b(user|labor|labour|task)\b",
        r"\bassign\b.{0,40}\b(labor\s+code|labour\s+code|user|task)\b",
        r"\b(labor\s+code|labour\s+code)\b.{0,40}\b(user|assign)\b",
        r"\btimesheet\s+(user\s+)?settings\b",
    )
    if any(re.search(p, q) for p in config_topics):
        return not explicit_project_data_ask
    return False


def _looks_like_project_list_request(message: str) -> bool:
    q = (message or "").lower()
    # How-to / settings / BOM mapping → RAG, not project table API.
    if _looks_like_documentation_question(message):
        return False
    if _looks_like_material_transfer_documentation_question(message):
        return False
    if _looks_like_issue_or_troubleshooting_question(message):
        return False
    if _looks_like_knowledge_or_policy_question(message):
        return False
    # "project status ..." counts as a project listing ask (status column / filter), not only "projects".
    has_projects = bool(
        _mentions_live_project_entity(message)
        or re.search(r"\bproject\s+status\b", q)
        or (
            re.search(r"\brecords?\b", q)
            and re.search(
                r"\b(show|shown|display|list|find|lookup|search|give|dikhao|dikhaiye|dikhaao)\b",
                q,
            )
            and _detect_date_range_from_query(message) is not None
        )
    )
    # e.g. "which are due in the last 3 months" (must mention projects or a delivery due-date field)
    has_due_listing = bool(
        _due_listing_intent(message)
        and re.search(
            r"\b(which|what|show|list|give|display|find|all|tell)\b",
            q,
        )
        and (
            _mentions_live_project_entity(message)
            or re.search(
                r"\b(due\s+date|expected\s+delivery|delivery\s+date|exp_del_date)\b",
                q,
            )
        )
    )
    if not has_projects and not has_due_listing:
        return False

    # Chart/graph answers use project_graphs, not the tabular list API shape.
    if re.search(r"\b(graph|chart|ग्राफ)\b", q):
        return False

    # Status distribution / breakdown questions → project counts/graph flow, not the row table.
    if re.search(r"\b(breakdown|distribution|percentage|proportion|split)\b", q):
        return False

    # Pure count questions → status-count flow unless user explicitly asked for a table.
    if re.search(r"\b(how\s+many|count|number\s+of|no\s+of|no\s+fo|no\.\s*of|kitne|कितने)\b", q):
        return bool(re.search(r"\b(list|table|records?|rows?|data|columns?)\b", q))

    # Any other project + resolved date window is treated as a list/detail table request
    # (e.g. "projects last month", "active projects this week").
    return True


def resolve_project_list_effective_message(message: str, previous_user_question: str | None) -> str:
    """Merge previous user turn with a short date follow-up (e.g. "which projects are due?" then "last 3 months")."""
    msg = (message or "").strip()
    prev = (previous_user_question or "").strip()
    if not prev:
        return msg
    if _looks_like_project_list_request(msg):
        return msg
    merged = prev + "\n" + msg
    if _detect_date_range_from_query(msg) and _looks_like_project_list_request(merged):
        return merged
    if _looks_like_project_list_request(prev):
        if re.search(r"\b(active|quotation|quoted|complete|completed|hold|cancelled|canceled|enquiry|inquiry|lost)\b", msg.lower()):
            return merged
        if re.search(r"\b(customer|manager|pm|owner|contains|top|latest|not)\b", msg.lower()):
            return merged
    return msg


def _extract_due_date_filter_from_query(message: str) -> tuple[date, str] | None:
    """Return (target_date, mode) for due-date queries.

    mode:
      - "on": due date equals target_date
      - "by": due date <= target_date
    """
    q = (message or "").strip().lower()
    if not q or "due" not in q and "expected delivery" not in q and "exp_del_date" not in q:
        return None

    due_date_token = _DATE_TOKEN_RE
    # For explicit due-date windows ("between X to Y"), use parsed calendar range
    # and pass from/to to QuotePlan API (no local due-date row filter).
    if re.search(
        rf"(?:between|from)\s*({due_date_token})\s*(?:and|to|till|-)\s*({due_date_token})",
        q,
        flags=re.IGNORECASE,
    ):
        return None

    due_pat = re.search(
        rf"\b(due|expected\s+delivery|exp_del_date)\b\s*(?:(by|before|upto|till|on)\s*)?({due_date_token})",
        q,
        flags=re.IGNORECASE,
    )
    if not due_pat:
        # Fallback: find a date token if user said "due" somewhere.
        m3 = re.search(due_date_token, q)
        if not m3:
            return None
        target_date = _parse_query_date(m3.group(0))
        if not target_date:
            return None
        return (target_date, "by")

    comparator = (due_pat.group(2) or "").strip().lower()
    target_raw = (due_pat.group(3) or "").strip()
    target_date = _parse_query_date(target_raw)
    if not target_date:
        return None

    return (target_date, "on" if comparator == "on" else "by")


def _friendly_summary(
    *,
    message: str,
    date_from: str | None,
    date_to: str | None,
    total_records: int | None,
    display_records: int,
    is_all: bool,
    status_labels: list[str] | None = None,
    capped_at_chatbot_limit: bool = False,
    date_filter_field: str = "date_created",
) -> str:
    def _pretty_date(s: str | None) -> str | None:
        if not s:
            return None
        raw = str(s).strip()
        if not raw:
            return None
        iso = raw[:10]
        try:
            d = datetime.strptime(iso, "%Y-%m-%d").date()
        except Exception:
            return raw
        months = ("Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec")
        return f"{d.day} {months[d.month - 1]} {d.year}"

    total_str = str(total_records) if isinstance(total_records, int) else "N/A"
    date_from_p = _pretty_date(date_from)
    date_to_p = _pretty_date(date_to)
    filter_by_due = (date_filter_field or "").strip().lower() == "due_date"
    date_label_en = "due date" if filter_by_due else "date created"
    single_day = bool(date_from_p and date_to_p and date_from_p == date_to_p)
    status_ctx = ""
    if status_labels:
        if len(status_labels) == 1:
            status_ctx = f" for {status_labels[0]} status"
        else:
            status_ctx = " for statuses: " + ", ".join(status_labels)
    note = ""
    if capped_at_chatbot_limit:
        note = "\n\n" + CHATBOT_PROJECT_TABLE_FULL_LIST_NOTE_EN

    window = (
        f"with {date_label_en} on {date_from_p}"
        if single_day and date_from_p
        else (
            f"with {date_label_en} between {date_from_p} and {date_to_p}"
            if date_from_p and date_to_p
            else "in the selected date range"
        )
    )
    if is_all and not capped_at_chatbot_limit:
        return f"Found {total_str} projects{status_ctx} {window}. Showing all records in a table.{note}"
    if capped_at_chatbot_limit:
        return (
            f"Found {total_str} projects{status_ctx} {window}. "
            f"{note}"
        )
    return f"Found {total_str} projects{status_ctx} {window}. Showing top {display_records} records first.{note}"


def _api_status_filter_for_query(requested_statuses: set[str]) -> list[str] | None:
    """Return API-level status filter only when it's unambiguous.

    Some QuotePlan instances effectively honor a single status even when multiple
    `status=` params are provided. For multi-status asks, fetch broad rows and
    apply local status filtering so results/CSV include every requested status.
    """
    if not requested_statuses:
        return None
    vals = sorted(list(requested_statuses))
    if len(vals) <= 1:
        return vals
    return None


def _quoteplan_get_project_page(
    *,
    page: int,
    instance_name: str,
    token: str,
    username_header: str,
    api_key_header: str,
    date_from: str | None,
    date_to: str | None,
    customer_name: str | None,
    status_filters: list[str] | None = None,
    extra_query_params: dict[str, str] | None = None,
) -> dict:
    headers = {
        "Authorization": "Bearer " + token,
        "Username": username_header or Username,
        "Key": api_key_header or API_KEY or "",
        "Accept": "application/json",
        "Api-Call": "Via_Chatbot",
    }

    url = _quoteplan_project_list_url_for_page(
        page,
        instance_name=instance_name,
        date_from=date_from,
        date_to=date_to,
        customer_name=customer_name,
        status=status_filters,
        extra_query_params=extra_query_params,
    )
    logger.info(
        "Project API request filters: page=%s from=%s to=%s customer=%s statuses=%s extra=%s url=%s",
        page,
        date_from,
        date_to,
        customer_name,
        status_filters or [],
        extra_query_params or {},
        url,
    )
    req = urlrequest.Request(url, data=None, method="GET", headers=headers)
    try:
        with urlrequest.urlopen(req, timeout=60) as resp:
            raw_body = resp.read().decode("utf-8")
    except urlerror.HTTPError as e:
        detail = e.read().decode("utf-8", errors="ignore") or str(e)
        raise ValueError(_error_detail(f"QuotePlan Project list failed: {detail}"))
    except Exception as e:
        raise ValueError(_error_detail(f"QuotePlan Project list error: {e}"))

    try:
        return json.loads(raw_body) if raw_body else {}
    except json.JSONDecodeError:
        raise ValueError(_error_detail("QuotePlan Project list returned invalid JSON"))


def _is_no_records_message(payload: dict) -> bool:
    msg = str((payload or {}).get("message") or "").strip().lower()
    if not msg:
        return False
    return "no records" in msg or "record not found" in msg


def _extract_project_number_candidate(message: str) -> str | None:
    """Pick a QuotePlan-style reference token from user text (e.g. AI-1774872763-5000)."""
    text = message or ""
    matches = list(_PROJECT_NUMBER_LIKE_RE.finditer(text))
    if matches:
        return max(matches, key=lambda m: len(m.group(0))).group(0).strip()

    # project no/number can be alphanumeric in some instances (e.g. AB12-77, PRJ_1001).
    m = re.search(
        r"\b(?:project|proj)\.?\s*(?:no|number|#)\s*[:\s]?\s*(?:is\s+)?([A-Za-z0-9][A-Za-z0-9._-]{1,80})\b",
        text,
        flags=re.IGNORECASE,
    )
    if m:
        token = str(m.group(1) or "").strip()
        if token.lower() not in {"is", "are", "the", "a", "an", "no", "number", "name"}:
            return token

    m2 = re.search(
        r"\b(?:project_no|project-no)\s*[:=]\s*(?:is\s+)?([A-Za-z0-9][A-Za-z0-9._-]{1,80})\b",
        text,
        flags=re.IGNORECASE,
    )
    if m2:
        token = str(m2.group(1) or "").strip()
        if token.lower() not in {"is", "are", "the", "a", "an", "no", "number", "name"}:
            return token

    m3 = re.search(
        r"\bfor\s+project\s+(?:no\.?\s*|number\s*)?(?:is\s+)?([A-Za-z0-9][A-Za-z0-9._-]{1,80})\b",
        text,
        flags=re.IGNORECASE,
    )
    if m3:
        token = str(m3.group(1) or "").strip()
        # Avoid false-capturing "name" in phrases like "for project name jon doi".
        if token.lower() not in {"name", "by", "with", "for", "of"}:
            return token
    m3b = re.search(
        r"\bof\s+project\s+(?:no\.?\s*|number\s*)?(?:is\s+)?([A-Za-z0-9][A-Za-z0-9._-]{1,80})\b",
        text,
        flags=re.IGNORECASE,
    )
    if m3b:
        token = str(m3b.group(1) or "").strip()
        if token.lower() not in {"name", "status", "details", "detail", "by", "with", "for"}:
            return token
    m3c = re.search(
        r"\bproject\s+(?!name\b|status\b|details?\b|360\b)(?=[A-Za-z0-9._-]*\d)"
        r"([A-Za-z0-9][A-Za-z0-9._-]{1,80})\b",
        text,
        flags=re.IGNORECASE,
    )
    if m3c:
        token = str(m3c.group(1) or "").strip()
        if token:
            return token
    # Quotation/quote number references (e.g. "quotation no Q25072").
    m4 = re.search(
        rf"\b{_QUOTE_TOKEN_RE}\s*(?:no|number|#)?\s*[:\s]?\s*(?:is\s+)?([A-Za-z0-9][A-Za-z0-9._-]{{1,80}})\b",
        text,
        flags=re.IGNORECASE,
    )
    if m4:
        token = str(m4.group(1) or "").strip()
        if token.lower() not in _QUOTATION_CAPTURE_FALSE_POSITIVES:
            return token
    return None


def _looks_like_show_project_by_reference(message: str, ref: str) -> bool:
    """True if user intent is to view a project by number, not an incidental mention."""
    if not ref:
        return False
    if _looks_like_ui_feature_explanation_question(message):
        return False
    q = (message or "").lower()
    hints = (
        "show",
        "shown",
        "display",
        "see",
        "open",
        "find",
        "lookup",
        "search",
        "dikhao",
        "dikhaiye",
        "dikhaao",
        "batao",
        "detail",
        "details",
        "project number",
        "project no",
        "project #",
        # Do not use bare "quotation" — it matches status filters ("active and quotation").
        "quotation no",
        "quotation number",
        "quotation #",
        "quote no",
        "quote number",
        "quote #",
    )
    if any(h in q for h in hints):
        return True
    if (
        ref.lower() in q
        and re.search(r"\bproject\b", q)
        and len((message or "").strip()) <= 200
    ):
        return True
    # Short message that is mostly the token + small filler ("AI-xxx please")
    stripped = re.sub(_PROJECT_NUMBER_LIKE_RE, "", q)
    stripped = re.sub(r"[\s.,!?;:\-'\"]+", "", stripped)
    return len(stripped) <= 6


def _row_matches_project_reference(row: dict, ref: str) -> bool:
    ref_raw = (ref or "").strip()
    ref_l = ref_raw.lower()
    if not ref_l:
        return False
    ref_compact = re.sub(r"[^a-z0-9]+", "", ref_l)
    if not ref_compact:
        return False
    ref_digits = re.sub(r"\D+", "", ref_l)

    def _matches_value(value: object) -> bool:
        if value is None:
            return False
        s = str(value).strip()
        if not s:
            return False
        s_l = s.lower()
        # Exact (case-insensitive)
        if s_l == ref_l:
            return True
        # Contains token verbatim (helps when value has prefixes/suffixes)
        if ref_l in s_l:
            return True
        # Compare compacted alnum-only forms (tolerate separators/spaces)
        s_compact = re.sub(r"[^a-z0-9]+", "", s_l)
        if not s_compact:
            return False
        if ref_compact == s_compact or ref_compact in s_compact:
            return True
        # Last fallback for quotation refs with optional letter prefixes:
        # user may type "Q25246" while API row stores "25246" (or vice versa).
        # Keep this strict to avoid false positives like Q25251 matching Q25238.
        if len(ref_digits) >= 4:
            s_digits = re.sub(r"\D+", "", s_l)
            if s_digits and ref_digits == s_digits:
                return True
        return False

    for k in _PROJECT_REFERENCE_KEYS:
        v = row.get(k)
        if _matches_value(v):
            return True
    # Fallback: scan all top-level row values for the same reference token.
    for _, v in (row or {}).items():
        if _matches_value(v):
            return True
    return False


def _looks_like_project_info_lookup(message: str) -> bool:
    """Information lookup (not create/copy): e.g. project no/name by reference or name."""
    q = _normalize_lookup_query_text(message)
    if not q or not re.search(r"\bproject\b", q):
        return False
    is_question = bool(
        re.search(r"\b(what|which|tell|give|find|show|get|who)\b", q)
        or q.endswith("?")
    )
    asks_identifier = bool(
        re.search(r"\bproject\s*(?:no|number|#)\b", q)
        or re.search(r"\bproject\s+name\b", q)
        or re.search(r"\bquotation\s*(?:no|number)?\b", q)
    )
    asks_by_name = bool(
        re.search(r"\bfor\s+project\s+name\b", q)
        or re.search(r"\bby\s+project\s+name\b", q)
        or re.search(r"\bproject\s+name\s+is\b", q)
    )
    return is_question and (asks_identifier or asks_by_name)


PROJECT_NAME_SEARCH_USE_NUMBER_MSG = (
    "Please try to use project number instead of project name."
)


def _looks_like_project_reference_token(value: str) -> bool:
    token = str(value or "").strip()
    if not token:
        return False
    if re.fullmatch(r"\d+", token):
        return True
    if _PROJECT_NUMBER_LIKE_RE.fullmatch(token):
        return True
    if re.search(r"\d", token) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", token):
        return True
    return False


def _has_explicit_project_or_quotation_ref(message: str) -> bool:
    """True when message includes a project number or quotation reference (not a display name)."""
    text = (message or "").strip()
    if not text:
        return False
    if _PROJECT_NUMBER_LIKE_RE.search(text):
        return True
    if re.search(
        r"\b(?:project|proj)\.?\s*(?:no|number|#)\b",
        text,
        flags=re.IGNORECASE,
    ):
        ref = _extract_project_number_candidate(text)
        if ref and _looks_like_project_reference_token(ref):
            return True
    if re.search(
        r"\b(?:quotation|quote|quotetion|quatation)\s*(?:no|number|#)?\b",
        text,
        flags=re.IGNORECASE,
    ):
        return True
    m = re.search(
        r"\b(?:for|in|of)\s+project\s+(?!name\b)(?:no\.?\s*|number\s*)?(?:is\s+)?"
        r"([A-Za-z0-9][A-Za-z0-9._-]{1,80})\b",
        text,
        flags=re.IGNORECASE,
    )
    if m:
        token = str(m.group(1) or "").strip()
        if token.lower() not in {"name", "by", "with", "for", "of", "is", "are", "the"}:
            if re.search(r"\d", token):
                return True
    return False


def _is_project_name_based_search_query(message: str) -> bool:
    """True when user filters or searches data by project display name instead of project number."""
    raw = (message or "").strip()
    if not raw:
        return False

    if _looks_like_documentation_question(message):
        return False

    q = _normalize_lookup_query_text(raw)
    if not q or not re.search(r"\bproject\b", q):
        return False

    # Create/copy flows legitimately collect a project name as form input.
    if re.search(r"\b(create|copy|clone|duplicate|new)\b", q) and re.search(
        r"\bproject\b", q
    ):
        return False

    if _is_project_number_only_lookup_by_name_query(raw):
        return True

    # Allowed: user asks for project name when they already gave project/quotation ref.
    if _is_project_name_only_lookup_query(raw) and _has_explicit_project_or_quotation_ref(raw):
        return False

    try:
        from backend.project_pnl import _extract_project_name

        project_name = _extract_project_name(raw)
    except Exception:
        project_name = None
    if project_name and not _looks_like_project_reference_token(project_name):
        if not _has_explicit_project_or_quotation_ref(raw):
            return True

    if _extract_project_name_contains(raw):
        return True

    name_for_lookup = _extract_project_name_for_lookup(raw)
    if name_for_lookup and not _has_explicit_project_or_quotation_ref(raw):
        return True

    if re.search(
        r"\b(?:for|in)\s+project\s+(?!name\b|no\b|number\b|#|p\s*&\s*l\b|pnl\b|profit\b|360\b|"
        r"module\b|tab\b|tabs\b|details?\b|list\b|overview\b|status\b|activity\b|bom\b|notes?\b)"
        r"(.+?)(?:\?|$|\.)",
        raw,
        flags=re.IGNORECASE,
    ):
        if not _has_explicit_project_or_quotation_ref(raw):
            segment = re.search(
                r"\b(?:for|in)\s+project\s+(?!name\b|no\b|number\b|#|p\s*&\s*l\b|pnl\b|profit\b|360\b|"
                r"module\b|tab\b|tabs\b|details?\b|list\b|overview\b|status\b|activity\b|bom\b|notes?\b)"
                r"(.+?)(?:\?|$|\.)",
                raw,
                flags=re.IGNORECASE,
            )
            if segment:
                val = re.split(
                    r"\b(?:from|to|between|with|where|status|customer|vendor|supplier|po|pending|partial)\b",
                    segment.group(1),
                    maxsplit=1,
                    flags=re.IGNORECASE,
                )[0].strip(" ,.")
                if val and (
                    " " in val
                    or not _looks_like_project_reference_token(val)
                ):
                    if re.search(
                        r"\b(show|find|search|lookup|display|pending|partial|received|"
                        r"p\s*&\s*l|pnl|profit|list|details?|items?|pos?|purchase)\b",
                        q,
                    ):
                        return True

    return False


def _looks_like_project_lookup_request(message: str) -> bool:
    q = _normalize_lookup_query_text(message)
    if not q:
        return False
    if not re.search(r"\b(project|projects|customer|status|quotation)\b", q):
        return False
    return bool(
        re.search(r"\b(show|shown|display|find|search|lookup|open|dikhao|dikhaiye|dikhaao|batao)\b", q)
        or _PROJECT_NUMBER_LIKE_RE.search(q)
        or re.search(r"\bproject\s*(?:no|number|#)\b", q)
        or re.search(r"\b(?:quotation|quote|quotetion|quatation)\s*(?:no|number)?\b", q)
        or re.search(r"\bonly\b", q)
        or re.search(r"\bwhat\s+is\s+(?:the\s+)?project\s*(?:no|number|#)\b", q)
        or _is_project_number_only_lookup_by_name_query(message)
    )


def _is_project_number_only_lookup_by_name_query(message: str) -> bool:
    """True when user asks for project number by project name."""
    q = _normalize_lookup_query_text(message)
    if not q:
        return False
    asks_number = bool(
        re.search(r"\bwhat\s+is\s+(?:the\s+)?project\s*(?:no|number|#)\b", q)
        or (
            re.search(r"\bproject\s*(?:no|number|#)\b", q)
            and re.search(r"\b(what|which|tell|give|find|get)\b", q)
        )
    )
    has_name_phrase = bool(
        re.search(r"\bfor\s+project\s+name\b", q)
        or re.search(r"\bby\s+project\s+name\b", q)
        or re.search(r"\bproject\s+name\s+is\b", q)
        or re.search(r"\bproject\s+name\s*[:=]", q)
    )
    return asks_number and has_name_phrase


def _looks_like_project_reference_phrase(value: str) -> bool:
    """True when text is a project/quote number hint, not an actual project name."""
    v = (value or "").strip().lower()
    if not v:
        return False
    if re.search(
        r"^\s*(?:for|by|of)\s+(?:project|proj|quotation|quote)\s*(?:no|number|#)?\s*\S+",
        v,
    ):
        return True
    if re.search(r"\b(?:project|proj|quotation|quote)\s*(?:no|number|#)\s*\S+", v):
        return True
    return False


def _extract_project_name_for_lookup(message: str) -> str | None:
    """Extract project name from lookup phrases like 'for project name X'."""
    text = message or ""
    patterns = (
        r"\bfor\s+project\s+name\s+(.+?)\s*$",
        r"\bby\s+project\s+name\s+(.+?)\s*$",
        r"\bproject\s+name\s+is\s+(.+?)\s*$",
        r"\bproject\s+name\s*[:=]\s*(.+?)\s*$",
        r"\bproject\s+name\s+(.+?)\s*$",
    )
    for pat in patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if not m:
            continue
        val = str(m.group(1) or "").strip().strip(".,;?!\"'")
        if val and val.lower() not in {"is", "are", "the", "a", "an", "for", "of"}:
            if _looks_like_project_reference_phrase(val):
                continue
            return val
    return None


def _is_project_name_only_lookup_query(message: str) -> bool:
    """True when user explicitly asks only for project name by reference."""
    q = _normalize_lookup_query_text(message)
    if not q:
        return False
    asks_name = bool(
        re.search(r"\bwhat\s+is\s+the\s+name\s+of\s+project\b", q)
        or re.search(r"\bproject\s+name\b", q)
        or re.search(r"\bonly\s+project\s+name\b", q)
        or re.search(r"\bjust\s+project\s+name\b", q)
    )
    has_ref_hint = bool(
        re.search(r"\bby\s+(?:project\s*(?:no|number|#)|quotation\s*(?:no|number)?|quote\s*(?:no|number)?)\b", q)
        or re.search(r"\b(?:project|quotation|quote)\s*(?:no|number|#)\b", q)
        or _PROJECT_NUMBER_LIKE_RE.search(q)
    )
    return asks_name and has_ref_hint


def _is_project_status_only_lookup_query(message: str) -> bool:
    """True when user asks only for project status by reference."""
    q = _normalize_lookup_query_text(message)
    if not q:
        return False
    asks_status = bool(
        re.search(r"\bproject\s+status\b", q)
        or re.search(r"\bstatus\s+of\s+project\b", q)
        or re.search(r"\bwhat\s+is\s+the\s+status\s+of\s+project\b", q)
        or re.search(r"\bonly\s+status\b", q)
        or re.search(r"\bjust\s+status\b", q)
    )
    has_ref_hint = bool(
        re.search(r"\bby\s+(?:project\s*(?:no|number|#)|quotation\s*(?:no|number)?|quote\s*(?:no|number)?)\b", q)
        or re.search(r"\b(?:project|quotation|quote)\s*(?:no|number|#)\b", q)
        or _PROJECT_NUMBER_LIKE_RE.search(q)
        or re.search(r"\bproject\s+\d{2,}\b", q)
        or re.search(
            r"\bproject\s+(?!name\b|status\b|details?\b)(?=[a-z0-9._-]*\d)[a-z0-9][a-z0-9._-]{1,80}\b",
            q,
        )
    )
    return asks_status and has_ref_hint


def _is_quoted_price_query(message: str) -> bool:
    q = _normalize_lookup_query_text(message)
    if not q:
        return False
    return bool(
        re.search(r"\b(quoted|quotation|quote)\b", q)
        and re.search(r"\b(price|amount|rate|value)\b", q)
    )


def _safe_text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip().lower()


def _extract_lookup_text_terms(message: str, statuses: set[str], ref: str | None) -> list[str]:
    q = _normalize_lookup_query_text(message)
    if not q:
        return []
    # Remove explicit date tokens and project reference token first.
    q = re.sub(_DATE_TOKEN_RE, " ", q)
    if ref:
        q = q.replace(ref.lower(), " ")
    # Keep letter/digit separators only, split into candidate words.
    q = re.sub(r"[^a-z0-9\s_-]+", " ", q)
    words = [w.strip(" _-") for w in q.split() if w.strip(" _-")]
    status_aliases: set[str] = set()
    for s in statuses:
        status_aliases.add(s.replace("_", " "))
        status_aliases.add(s)
        for al in _STATUS_ALIASES.get(s, ()):
            for token in re.split(r"[\s_]+", str(al).strip()):
                tok = token.lower()
                # Avoid generic tokens (e.g. "order" from "lost order") as required text matches.
                if len(tok) >= 3 and tok != "order":
                    status_aliases.add(tok)
    out: list[str] = []
    seen: set[str] = set()
    for w in words:
        if len(w) < 3:
            continue
        if w in _LOOKUP_STOPWORDS:
            continue
        if w in status_aliases:
            continue
        if re.fullmatch(r"\d+", w):
            continue
        if w in seen:
            continue
        seen.add(w)
        out.append(w)
    return out


def _extract_customer_terms(message: str, statuses: set[str], ref: str | None) -> list[str]:
    """Extract likely customer-name terms from mixed Hinglish/English queries."""
    q = _normalize_lookup_query_text(message)
    if not q:
        return []
    q = re.sub(_DATE_TOKEN_RE, " ", q)
    if ref:
        q = q.replace(ref.lower(), " ")
    q = re.sub(r"[^a-z0-9\s._&-]+", " ", q)
    q = re.sub(r"\s+", " ", q).strip()

    candidates: list[str] = []
    # "customer acme", "customer: acme metals", "customer acme ke active project"
    m = re.search(r"\bcustomer\b\s*[:\-]?\s*([a-z0-9][a-z0-9\s._&-]{1,80})", q)
    if m:
        tail = m.group(1)
        tail = re.split(r"\b(projects?|status|only|with|where|whose|between|from|to|last|this|month|year|week)\b", tail)[0]
        tail = re.sub(r"^\s*(name|of|like|named)\b\s*", "", tail)
        tail = tail.strip(" -_")
        if tail:
            candidates.append(tail)

    # "acme ke active project", "acme ke status active project"
    m2 = re.search(r"\b([a-z0-9][a-z0-9\s._&-]{1,60})\s+ke\s+(?:[a-z0-9\s._&-]{0,40})\bprojects?\b", q)
    if m2:
        left = m2.group(1).strip(" -_")
        if left and left not in ("customer", "status"):
            candidates.append(left)

    # Clean candidates into meaningful terms.
    status_aliases: set[str] = set()
    for s in statuses:
        status_aliases.add(s)
        status_aliases.add(s.replace("_", " "))
    out: list[str] = []
    seen: set[str] = set()
    for cand in candidates:
        words = [w.strip("._-& ") for w in cand.split() if w.strip("._-& ")]
        for w in words:
            if len(w) < 2:
                continue
            if w in _LOOKUP_STOPWORDS:
                continue
            if w in status_aliases:
                continue
            if re.fullmatch(r"\d+", w):
                continue
            if w in seen:
                continue
            seen.add(w)
            out.append(w)
    return out


def _extract_customer_name_for_api_filter(message: str) -> str | None:
    """Resolve `customer_name` for Project API calls from query; None means no filter."""
    q = _normalize_lookup_query_text(message)
    if not q:
        return None
    def _clean_customer_name(raw: str) -> str:
        name = (raw or "").strip().strip("'\"").strip()
        name = re.sub(r"^(name|of|like|named)\s+", "", name, flags=re.IGNORECASE)
        name = re.split(
            r"\b(projects?|status|only|with|where|whose|between|from|to|last|this|month|year|week|details?)\b",
            name,
        )[0].strip(" -_.\"'")
        name = re.sub(r"\s+", " ", name).strip()
        return name
    patterns = (
        r"\bcustomer\s*name\s*(?:of|like)?\s*[:\-]?\s*['\"]?([a-z0-9][a-z0-9\s._&-]{1,80})['\"]?",
        r"\bcustomer\s*(?:of|like)?\s*[:\-]?\s*([a-z0-9][a-z0-9\s._&-]{1,80})",
        r"\bby\s+customer\s+([a-z0-9][a-z0-9\s._&-]{1,80})",
    )
    for pat in patterns:
        m = re.search(pat, q)
        if not m:
            continue
        name = _clean_customer_name(m.group(1) or "")
        if name:
            return name
    return None


def _extract_project_api_column_filters(
    message: str,
    *,
    project_ref: str | None = None,
    customer_name: str | None = None,
) -> dict[str, str]:
    """Extract project table column filters that can be sent directly to API query params."""
    raw_msg = (message or "").strip()
    q = _normalize_lookup_query_text(raw_msg)
    if not q:
        return {}

    def _clean_segment(value: str) -> str:
        v = re.split(
            r"\b(with|between|from|to|status|customer|by|and|or|where|whose|for|projects?|date|due|manager)\b",
            (value or "").strip(),
            flags=re.IGNORECASE,
        )[0].strip(" -_.")
        return v

    filters: dict[str, str] = {}
    if customer_name:
        filters["customer_name"] = customer_name
        # Some QuotePlan instances support LIKE-style customer filters with alternate keys.
        filters["customer_name_like"] = customer_name
        filters["customer"] = customer_name
    if project_ref:
        filters["project_no"] = str(project_ref).strip()

    m = re.search(
        r"\bproject\s*(?:no|number)\s*[:=-]?\s*([a-z0-9][a-z0-9._-]{1,80})",
        raw_msg,
        flags=re.IGNORECASE,
    )
    if m:
        filters["project_no"] = (m.group(1) or "").strip()

    m = re.search(
        r"\bproject\s*name\s*[:=-]?\s*([a-z0-9][a-z0-9\s._&-]{1,120})",
        raw_msg,
        flags=re.IGNORECASE,
    )
    if m:
        value = _clean_segment(m.group(1) or "")
        if value:
            filters["project_name"] = value

    m = re.search(
        rf"\b{_QUOTE_TOKEN_RE}\s*(?:no|number)?\s*[:=-]?\s*([a-z0-9][a-z0-9._-]{{1,80}})",
        raw_msg,
        flags=re.IGNORECASE,
    )
    if m:
        value = (m.group(1) or "").strip()
        if value and _is_plausible_quotation_number_token(value):
            filters["quotation_number"] = value
            filters["quotation_no"] = value

    m = re.search(
        r"\bproject\s*manager\s*[:=-]?\s*([a-z0-9][a-z0-9\s._&-]{1,80})",
        raw_msg,
        flags=re.IGNORECASE,
    )
    if m:
        value = _clean_segment(m.group(1) or "")
        if value:
            filters["project_manager"] = value
    # Also support "by manager John" and "manager John".
    if "project_manager" not in filters:
        m = re.search(
            r"\b(?:by\s+)?manager\s*[:=-]?\s*([a-z0-9][a-z0-9\s._&-]{1,80})",
            raw_msg,
            flags=re.IGNORECASE,
        )
        if m:
            value = _clean_segment(m.group(1) or "")
            if value:
                filters["project_manager"] = value

    m = re.search(r"\bdue\s*date\s*[:=-]?\s*(" + _DATE_TOKEN_RE + r")", raw_msg, flags=re.IGNORECASE)
    if m:
        d = _parse_query_date(m.group(1))
        if d:
            filters["due_date"] = d.isoformat()

    # Tolerate alternate ordering where user says filters in any sequence.
    # "by customer Boeing" and "customer Boeing" are both supported.
    if "customer_name" not in filters:
        m = re.search(
            r"\bby\s+customer\s+([a-z0-9][a-z0-9\s._&-]{1,80})",
            raw_msg,
            flags=re.IGNORECASE,
        )
        if not m:
            m = re.search(
                r"\bcustomer\s*[:=-]?\s*([a-z0-9][a-z0-9\s._&-]{1,80})",
                raw_msg,
                flags=re.IGNORECASE,
            )
        if m:
            value = _clean_segment(m.group(1) or "")
            if value:
                filters["customer_name"] = value
                filters["customer_name_like"] = value
                filters["customer"] = value

    # "quotation Q-1001", "quotation no Q-1001", "quote number Q-1001"
    if "quotation_number" not in filters:
        m = re.search(
            r"\b(?:quotation|quote|quotetion|quatation)\s+([a-z0-9][a-z0-9._-]{1,80})",
            raw_msg,
            flags=re.IGNORECASE,
        )
        if m:
            value = _clean_segment(m.group(1) or "")
            if value and _is_plausible_quotation_number_token(value):
                filters["quotation_number"] = value
                filters["quotation_no"] = value

    return {k: v for k, v in filters.items() if str(v or "").strip()}


def _parse_actual_cost_filter(message: str) -> float | None:
    q = _normalize_lookup_query_text(message)
    if "actual cost" not in q:
        return None
    m = re.search(r"actual\s*cost[^0-9-+]*([-+]?\d+(?:\.\d+)?)", q)
    if not m:
        return None
    try:
        return float(m.group(1))
    except Exception:
        return None


def _parse_amount_token(raw: str) -> float | None:
    s = (raw or "").strip().lower().replace(",", "")
    if not s:
        return None
    m = re.match(r"^([-+]?\d+(?:\.\d+)?)([kmb])?$", s)
    if not m:
        return None
    num = float(m.group(1))
    suf = m.group(2) or ""
    mult = {"k": 1_000.0, "m": 1_000_000.0, "b": 1_000_000_000.0}.get(suf, 1.0)
    return num * mult


def _extract_excluded_statuses_from_query(message: str) -> set[str]:
    q = (message or "").lower()
    out: set[str] = set()
    for m in re.finditer(r"\b(?:not|except|without)\s+([a-z_ ]{3,20})\b", q):
        cand = canonical_project_status((m.group(1) or "").strip())
        if cand:
            out.add(cand)
    return out


def _extract_customer_or_filters(message: str) -> tuple[list[str], str | None]:
    q = _normalize_lookup_query_text(message)
    if not q:
        return ([], None)
    contains_match = re.search(r"\bcustomer(?:\s+name)?\s+contains\s+([a-z0-9][a-z0-9\s._&-]{1,80})", q)
    contains_value = (contains_match.group(1).strip() if contains_match else None)
    if contains_value:
        contains_value = re.split(r"\b(and|or|status|between|from|to|with|by)\b", contains_value)[0].strip(" -_.")
        contains_value = re.sub(r"^(name|of|like|named)\s+", "", contains_value).strip()
    m = re.search(r"\bcustomer(?:\s+name)?(?:\s+(?:of|like))?\s+([a-z0-9][a-z0-9\s._&-]{1,120})", q)
    if not m:
        return ([], contains_value)
    chunk = (m.group(1) or "").strip()
    chunk = re.split(r"\b(status|between|from|to|with|by|projects?)\b", chunk)[0].strip()
    parts = [p.strip(" -_.") for p in re.split(r"\s+(?:and|or|,)\s+", chunk) if p.strip(" -_.")]
    parts = [re.sub(r"^\s*name\s+", "", p).strip() for p in parts]
    parts = [re.sub(r"^\s*(of|like|named)\s+", "", p).strip() for p in parts]
    parts = [p for p in parts if p]
    return (parts[:5], contains_value)


def _extract_project_name_contains(message: str) -> str | None:
    q = _normalize_lookup_query_text(message)
    m = re.search(r"\bproject\s*name\s+contains\s+([a-z0-9][a-z0-9\s._&-]{1,120})", q)
    if not m:
        return None
    value = re.split(r"\b(and|or|status|between|from|to|with|by)\b", (m.group(1) or "").strip())[0].strip(" -_.")
    return value or None


def _extract_manager_terms(message: str) -> list[str]:
    q = _normalize_lookup_query_text(message)
    m = re.search(r"\b(?:project\s*manager|manager|pm|handled\s+by|owner)\s*[:=-]?\s*([a-z0-9][a-z0-9\s._&-]{1,80})", q)
    if not m:
        return []
    value = re.split(r"\b(and|or|status|between|from|to|with|by)\b", (m.group(1) or "").strip())[0].strip(" -_.")
    return [w for w in value.split() if len(w) >= 2][:4]


def _extract_created_by_terms(message: str) -> list[str]:
    """Extract creator/user filter from 'created by Admin' style queries."""
    raw = (message or "").strip()
    m = re.search(
        r"\b(?:created|create|entered|added)\s+by\s+([a-z0-9][a-z0-9\s._&-]{1,80})",
        raw,
        flags=re.IGNORECASE,
    )
    if not m:
        return []
    value = re.split(
        r"\b(and|or|status|between|from|to|with|projects?)\b",
        (m.group(1) or "").strip(),
        flags=re.IGNORECASE,
    )[0].strip(" -_.")
    if not value:
        return []
    return [value] if " " not in value else [w for w in value.split() if len(w) >= 2][:4]


def _row_created_by_haystack(row: dict) -> str:
    return " ".join(
        _safe_text(row.get(key))
        for key in (
            "created_by",
            "createdBy",
            "user_name",
            "userName",
            "entered_by",
            "enteredBy",
            "created_user",
            "createdUser",
            "username",
            "user",
        )
    ).strip()


def _extract_numeric_filters(message: str) -> list[tuple[str, str, float, float | None]]:
    q = _normalize_lookup_query_text(message)
    out: list[tuple[str, str, float, float | None]] = []
    field_patterns = (
        ("actual_cost", r"actual\s*cost"),
        ("quoted_price", r"(quoted\s*price|quotation\s*(?:price|amount)|quote\s*(?:price|amount))"),
    )
    for field, field_re in field_patterns:
        m_between = re.search(rf"{field_re}\s*(?:between|from)\s*([0-9.,]+[kmb]?)\s*(?:and|to)\s*([0-9.,]+[kmb]?)", q)
        if m_between:
            a = _parse_amount_token(m_between.group(1))
            b = _parse_amount_token(m_between.group(2))
            if a is not None and b is not None:
                lo, hi = (a, b) if a <= b else (b, a)
                out.append((field, "between", lo, hi))
        m_cmp = re.search(rf"{field_re}\s*(>=|<=|>|<|=)\s*([0-9.,]+[kmb]?)", q)
        if m_cmp:
            v = _parse_amount_token(m_cmp.group(2))
            if v is not None:
                out.append((field, m_cmp.group(1), v, None))
    return out


def _extract_sort_and_limit(message: str) -> tuple[str | None, bool, int | None]:
    q = _normalize_lookup_query_text(message)
    limit: int | None = None
    m_top = re.search(r"\b(?:top|latest)\s+(\d{1,3})\b", q)
    if m_top:
        limit = max(1, min(100, int(m_top.group(1))))
    sort_key = None
    desc = True
    if re.search(r"\b(quoted\s*price|quotation\s*(?:price|amount))\b", q):
        sort_key = "quoted_price"
    elif re.search(r"\bactual\s*cost\b", q):
        sort_key = "actual_cost"
    elif re.search(r"\b(latest|newest|oldest|date\s*created|created\s*date)\b", q):
        sort_key = "date_created"
    if re.search(r"\b(oldest|asc|ascending|lowest)\b", q):
        desc = False
    if limit is None and re.search(r"\b(?:latest|newest|most\s+recent)\b", q):
        limit = 1
    return (sort_key, desc, limit)


def _row_matches_lookup_filters(
    row: dict,
    *,
    ref: str | None,
    requested_statuses: set[str],
    excluded_statuses: set[str],
    customer_terms: list[str],
    customer_or_terms: list[str],
    customer_contains: str | None,
    project_name_contains: str | None,
    manager_terms: list[str],
    created_by_terms: list[str],
    text_terms: list[str],
    actual_cost_filter: float | None,
    numeric_filters: list[tuple[str, str, float, float | None]],
) -> bool:
    row_status_raw = (
        row.get("status")
        or row.get("project_status")
        or row.get("projectStatus")
    )
    if ref and not _row_matches_project_reference(row, ref):
        return False
    if requested_statuses:
        row_canon = canonical_project_status(row_status_raw)
        if not row_canon or row_canon not in requested_statuses:
            return False
    if excluded_statuses:
        row_canon = canonical_project_status(row_status_raw)
        if row_canon and row_canon in excluded_statuses:
            return False
    if actual_cost_filter is not None:
        found = _extract_actual_cost(row)
        if found is None:
            return False
        # Small tolerance because many cost fields are floating/rounded.
        if abs(float(found) - float(actual_cost_filter)) > 0.01:
            return False
    if customer_terms:
        customer_hay = " ".join(
            [
                _safe_text(row.get("customer_name")),
                _safe_text(row.get("customerName")),
                _safe_text(row.get("name_of_customer")),
            ]
        ).strip()
        if not customer_hay:
            return False
        for t in customer_terms:
            if t not in customer_hay:
                return False
    if customer_or_terms:
        customer_hay = " ".join(
            [
                _safe_text(row.get("customer_name")),
                _safe_text(row.get("customerName")),
                _safe_text(row.get("name_of_customer")),
            ]
        ).strip()
        if not customer_hay:
            return False
        hay_tokens = [t for t in re.split(r"[^a-z0-9]+", customer_hay) if t]
        def _term_match(term: str) -> bool:
            t = (term or "").strip().lower()
            if not t:
                return False
            if len(t) <= 2:
                return any(tok.startswith(t) for tok in hay_tokens)
            return t in customer_hay
        if not any(_term_match(term) for term in customer_or_terms):
            return False
    if customer_contains:
        customer_hay = " ".join(
            [
                _safe_text(row.get("customer_name")),
                _safe_text(row.get("customerName")),
                _safe_text(row.get("name_of_customer")),
            ]
        ).strip()
        if not customer_hay:
            return False
        cc = customer_contains.lower()
        if cc not in customer_hay and SequenceMatcher(a=cc, b=customer_hay).ratio() < 0.84:
            return False
    if project_name_contains:
        project_hay = " ".join(
            [_safe_text(row.get("name")), _safe_text(row.get("project_name"))]
        ).strip()
        pn = project_name_contains.lower()
        if not project_hay or (pn not in project_hay and SequenceMatcher(a=pn, b=project_hay).ratio() < 0.84):
            return False
    if manager_terms:
        mgr_hay = " ".join([_safe_text(row.get("project_manager")), _safe_text(row.get("projectManager"))]).strip()
        if not mgr_hay:
            return False
        for t in manager_terms:
            if t.lower() not in mgr_hay:
                return False
    if created_by_terms:
        creator_hay = _row_created_by_haystack(row).lower()
        if not creator_hay:
            return False
        for t in created_by_terms:
            if t.lower() not in creator_hay:
                return False
    for field, op, v1, v2 in numeric_filters:
        base = _extract_actual_cost(row) if field == "actual_cost" else _extract_quoted_price(row)
        if base is None:
            return False
        x = float(base)
        if op == "between" and v2 is not None and not (v1 <= x <= v2):
            return False
        if op == ">" and not (x > v1):
            return False
        if op == "<" and not (x < v1):
            return False
        if op == ">=" and not (x >= v1):
            return False
        if op == "<=" and not (x <= v1):
            return False
        if op == "=" and not (abs(x - v1) <= 0.01):
            return False
    if text_terms:
        haystack_parts: list[str] = []
        for k in _LOOKUP_TEXT_KEYS:
            v = row.get(k)
            if v is None:
                continue
            s = _safe_text(v)
            if s:
                haystack_parts.append(s)
        haystack = " ".join(haystack_parts)
        for t in text_terms:
            if t not in haystack:
                return False
    return True


def get_project_by_number_answer_from_query(
    message: str,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
) -> dict | None:
    """Return project table data for ad-hoc lookup queries across key project columns.

    Example: "project number is AI-1774872763-5000 shown me project"
    """
    raw_msg = (message or "").strip()
    if not raw_msg:
        return None
    if _looks_like_documentation_question(raw_msg):
        return None
    if _looks_like_ui_feature_explanation_question(raw_msg):
        return None

    # PO listing/pending queries mention project numbers as filters, not project lookup.
    try:
        from backend.po_operations import (
            _is_partial_received_po_query,
            _is_pending_po_query,
            _is_po_status_listing_query,
        )

        if (
            _is_pending_po_query(raw_msg)
            or _is_partial_received_po_query(raw_msg)
            or _is_po_status_listing_query(raw_msg)
        ):
            return None
    except Exception:
        pass

    ref = _extract_project_number_candidate(raw_msg)
    is_quoted_price_ask = _is_quoted_price_query(raw_msg)
    is_project_name_only_ask = _is_project_name_only_lookup_query(raw_msg)
    is_project_number_only_by_name_ask = _is_project_number_only_lookup_by_name_query(raw_msg)
    is_project_status_only_ask = _is_project_status_only_lookup_query(raw_msg)
    if ref and not _looks_like_show_project_by_reference(raw_msg, ref) and not is_quoted_price_ask:
        return None
    if not ref and not _looks_like_project_lookup_request(raw_msg):
        return None
    # Keep date-window list queries on the dedicated date range flow.
    if not ref and _detect_date_range_from_query(raw_msg):
        return None

    requested_statuses = _detect_statuses_from_query(raw_msg)
    excluded_statuses = _extract_excluded_statuses_from_query(raw_msg)
    api_status_filters = _api_status_filter_for_query(requested_statuses)
    customer_name_for_api = _extract_customer_name_for_api_filter(raw_msg)
    customer_or_terms, customer_contains = _extract_customer_or_filters(raw_msg)
    if len(customer_or_terms) > 1 or customer_contains:
        customer_name_for_api = None
    project_name_contains = _extract_project_name_contains(raw_msg)
    if not project_name_contains and not (ref and is_project_name_only_ask):
        project_name_contains = _extract_project_name_for_lookup(raw_msg)
    manager_terms = _extract_manager_terms(raw_msg)
    created_by_terms = _extract_created_by_terms(raw_msg)
    numeric_filters = _extract_numeric_filters(raw_msg)
    api_column_filters = _extract_project_api_column_filters(
        raw_msg,
        project_ref=ref,
        customer_name=customer_name_for_api,
    )
    # Avoid over-restricting server-side filtering for reference lookups.
    # Some instances use different column names for project/quotation refs;
    # fetch broad rows and rely on robust local reference matcher.
    if ref:
        api_column_filters.pop("project_no", None)
        api_column_filters.pop("quotation_number", None)
        api_column_filters.pop("quotation_no", None)
    if customer_contains:
        api_column_filters["customer_name"] = customer_contains
        api_column_filters["customer_name_like"] = customer_contains
        api_column_filters["customer"] = customer_contains
    customer_terms = _extract_customer_terms(raw_msg, requested_statuses, ref)
    text_terms = _extract_lookup_text_terms(raw_msg, requested_statuses, ref)
    # Customer terms are evaluated on customer columns; avoid duplicating in generic term matching.
    if customer_terms:
        customer_set = set(customer_terms)
        text_terms = [t for t in text_terms if t not in customer_set]
    actual_cost_filter = _parse_actual_cost_filter(raw_msg)
    if (
        not ref
        and not requested_statuses
        and not customer_terms
        and not text_terms
        and actual_cost_filter is None
        and not project_name_contains
    ):
        return None

    instance_name = _instance_name(domain_chatbot)
    if not instance_name:
        raise ValueError("Missing QuotePlan instance/domain (domain_chatbot).")
    username_header = _username(username_chatbot)
    api_key_header = _api_key(api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)
    if not has_quoteplan_permission(auth.permissions, PERM_VIEW_PROJECT):
        return {
            "answer": PERMISSION_DENIED_VIEW_PROJECT,
            "project_list": {
                "status": "Success",
                "code": "403",
                "totalPages": 0,
                "currentPage": 1,
                "totalRecords": 0,
                "displayRecords": 0,
                "projectDetails": [],
            },
        }
    token = auth.token

    total_pages = 1
    total_records_val: int | None = None
    matched_rows: list[dict] = []
    page = 1
    max_rows_needed = _MAX_ALL_RECORDS_RETURNED
    attempted_customer_fallback = False
    # Some QuotePlan instances can under-report totalPages for broad scans.
    # For reference lookups, probe a few additional pages before giving up.
    ref_extra_page_probes = 5 if ref else 0

    today_s = date.today().isoformat()
    while True:
        if page > 10000:
            break
        qp_resp = _quoteplan_get_project_page(
            page=page,
            instance_name=instance_name,
            token=token,
            username_header=username_header,
            api_key_header=api_key_header,
            date_from=PROJECT_LIST_HISTORY_START_ISO,
            date_to=today_s,
            customer_name=customer_name_for_api,
            status_filters=api_status_filters,
            extra_query_params=api_column_filters,
        )
        qp_status = (qp_resp.get("status") or "").lower()
        qp_code = str(qp_resp.get("code") or "")
        if qp_status != "success" or qp_code not in ("200", "201"):
            if (
                customer_name_for_api
                and not attempted_customer_fallback
                and _is_no_records_message(qp_resp)
            ):
                attempted_customer_fallback = True
                customer_name_for_api = None
                api_column_filters.pop("customer_name", None)
                continue
            message_from_qp = qp_resp.get("message") or "Failed to fetch projects."
            raise ValueError(_error_detail(f"QuotePlan error: {message_from_qp}"))

        if total_records_val is None:
            total_records_candidate = _to_int(qp_resp.get("totalRecords"))
            if total_records_candidate is not None:
                total_records_val = total_records_candidate

        total_pages_candidate = _resolve_total_pages(qp_resp)
        if total_pages_candidate is not None and total_pages_candidate > 0:
            total_pages = total_pages_candidate

        rows = _extract_project_rows(qp_resp)
        for row in rows:
            if not isinstance(row, dict):
                continue
            if _row_matches_lookup_filters(
                row,
                ref=ref,
                requested_statuses=requested_statuses,
                excluded_statuses=excluded_statuses,
                customer_terms=customer_terms,
                customer_or_terms=customer_or_terms,
                customer_contains=customer_contains,
                project_name_contains=project_name_contains,
                manager_terms=manager_terms,
                created_by_terms=created_by_terms,
                text_terms=text_terms,
                actual_cost_filter=actual_cost_filter,
                numeric_filters=numeric_filters,
            ):
                matched_rows.append(_extract_project_fields_for_ui(row))
                if ref and len(matched_rows) >= 1:
                    break
                if len(matched_rows) >= max_rows_needed:
                    break

        if ref and matched_rows:
            break
        if len(matched_rows) >= max_rows_needed:
            break
        if page >= total_pages:
            if ref and ref_extra_page_probes > 0:
                ref_extra_page_probes -= 1
            else:
                break
        page += 1

    details: list[dict] = matched_rows
    if ref and details:
        details[0] = _try_enrich_lookup_costs_from_pnl(
            details[0],
            domain_chatbot=domain_chatbot,
            username_chatbot=username_chatbot,
            api_key_chatbot=api_key_chatbot,
        )

    scope_date_from = PROJECT_LIST_HISTORY_START_ISO
    scope_date_to = date.today().isoformat()
    obs_from, obs_to = _observed_dates_from_project_details(details)
    if obs_from and obs_to:
        scope_date_from, scope_date_to = obs_from, obs_to

    display_records = len(details)
    payload: dict[str, Any] = {
        "status": "Success",
        "code": "200",
        "totalPages": total_pages,
        "currentPage": page,
        "totalRecords": display_records if display_records else (total_records_val or 0),
        "displayRecords": display_records,
        "projectDetails": details,
        "date_from": scope_date_from,
        "date_to": scope_date_to,
        "is_all_records": True,
        "truncated": len(matched_rows) >= _MAX_ALL_RECORDS_RETURNED,
        "lookup_reference": ref or project_name_contains,
        "requested_statuses": sorted(list(requested_statuses)),
        "api_customer_name": customer_name_for_api,
        "initial_display_limit": _INITIAL_DISPLAY_LIMIT_DEFAULT,
        "load_more_step": _LOAD_MORE_STEP_DEFAULT,
    }

    if details:
        if ref:
            first = details[0] or {}
            if is_quoted_price_ask:
                quoted_price = _extract_quoted_price(first if isinstance(first, dict) else {})
                if quoted_price is not None:
                    answer = f"The quoted price for project **{ref}** is **{quoted_price:g}**."
                else:
                    answer = f"I found project **{ref}**, but quoted price is not available in this record."
            elif is_project_name_only_ask:
                name_hint = str(first.get("name") or first.get("project_name") or "").strip()
                if name_hint:
                    answer = name_hint
                else:
                    answer = f"I found project **{ref}**, but project name is not available in this record."
            elif is_project_number_only_by_name_ask:
                p_no = str(
                    first.get("project_no")
                    or first.get("project_number")
                    or first.get("id")
                    or first.get("quotation_number")
                    or ""
                ).strip()
                name_hint = str(
                    first.get("name") or first.get("project_name") or project_name_contains or ""
                ).strip()
                if p_no:
                    if name_hint:
                        answer = f"The project number for **{name_hint}** is **{p_no}**."
                    else:
                        answer = f"The project number is **{p_no}**."
                else:
                    answer = (
                        "I found a matching project, but the project number is not available in this record."
                    )
            elif is_project_status_only_ask:
                status_hint = str(
                    first.get("status")
                    or first.get("project_status")
                    or first.get("projectStatus")
                    or ""
                ).strip()
                if status_hint:
                    answer = f"The status of project **{ref}** is **{status_hint}**."
                else:
                    answer = f"I found project **{ref}**, but status is not available in this record."
            else:
                name_hint = str(first.get("name") or first.get("project_name") or "").strip()
                if name_hint:
                    answer = f"Here is project **{ref}** ({name_hint}) — details are in the table below."
                else:
                    answer = f"Here is project **{ref}** — details are in the table below."
        else:
            parts: list[str] = []
            if requested_statuses:
                parts.append("status: " + ", ".join(sorted(requested_statuses)))
            if customer_terms:
                parts.append("customer: " + " ".join(customer_terms))
            if text_terms:
                parts.append("text: " + ", ".join(text_terms))
            if actual_cost_filter is not None:
                parts.append(f"actual cost: {actual_cost_filter:g}")
            filter_text = "; ".join(parts) if parts else "given filters"
            answer = f"Found {display_records} project record(s) for {filter_text}. Details are in the table below."
    else:
        if ref:
            answer = (
                f"I could not find a project matching **{ref}** in your QuotePlan listing. "
                "Check the number or open the project list in QuotePlan to verify."
            )
        elif project_name_contains:
            answer = (
                f"I couldn't find a project matching the name **{project_name_contains}** "
                "in your QuotePlan listing. Please check the spelling, or try searching by "
                "project number or quotation number instead."
            )
        else:
            answer = "I could not find any projects matching your filters (customer/status/date/cost)."
        payload["totalRecords"] = 0

    return {"answer": answer, "project_list": payload}


def _has_project_list_filters(message: str) -> bool:
    """True when the user narrowed the list (status, dates, customer, etc.)."""
    if _should_show_all_records(message):
        return True
    if _detect_date_range_from_query(message):
        return True
    if _detect_statuses_from_query(message):
        return True
    if _extract_excluded_statuses_from_query(message):
        return True
    if _extract_due_date_filter_from_query(message):
        return True
    customer_name_for_api = _extract_customer_name_for_api_filter(message)
    customer_or_terms, customer_contains = _extract_customer_or_filters(message)
    if customer_name_for_api or customer_or_terms or customer_contains:
        return True
    if _extract_project_name_contains(message):
        return True
    if _extract_manager_terms(message):
        return True
    if _extract_created_by_terms(message):
        return True
    if _extract_numeric_filters(message):
        return True
    if _extract_project_api_column_filters(message):
        return True
    sort_key, _, explicit_limit = _extract_sort_and_limit(message)
    return sort_key is not None or explicit_limit is not None


def _project_list_clarification_options(message: str) -> list[str]:
    raw = (message or "").strip()
    options: list[str] = []
    seen: set[str] = set()

    def _add(option: str) -> None:
        cleaned = option.strip()
        if not cleaned or cleaned in seen:
            return
        seen.add(cleaned)
        options.append(cleaned)

    date_range = _detect_date_range_from_query(raw)
    if date_range:
        d_from, d_to = clamp_project_chatbot_date_range(date_range[0], date_range[1])
        _add(f"Show list of projects between {d_from.isoformat()} and {d_to.isoformat()}.")

    requested_statuses = _detect_statuses_from_query(raw)
    if requested_statuses:
        status_label = " and ".join(sorted(requested_statuses))
        today = date.today()
        month_start = today.replace(day=1).isoformat()
        _add(
            f"Show project list for status {status_label} between {month_start} and {today.isoformat()}."
        )

    customer_name = _extract_customer_name_for_api_filter(raw)
    if customer_name:
        _add(f"Show project list for customer {customer_name} last 3 months.")

    today = date.today()
    quarter_start = today.replace(month=((today.month - 1) // 3) * 3 + 1, day=1).isoformat()
    fallbacks = (
        f"Show list of projects between {quarter_start} and {today.isoformat()}.",
        "Show project list for status active and quotation between 2026-01-01 to 2026-03-31.",
        "Show quotation, active, complete projects last 3 months.",
    )
    for fallback in fallbacks:
        if len(options) >= 3:
            break
        _add(fallback)
    return options[:3]


def _project_list_clarification(message: str) -> dict[str, Any]:
    options = _project_list_clarification_options(message)
    intro = (
        "I'm not sure which project list you want. Please specify a status, customer, "
        "due date, or a date range.\n\nExamples:\n"
    )
    examples = "\n".join(f"- {opt}" for opt in options)
    return {"answer": intro + examples}


def get_project_list_answer_from_query(
    message: str,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
) -> dict | None:
    """Return project table data (count + rows) when user requests list/table."""
    raw_msg = (message or "").strip()
    if not raw_msg:
        return None

    if not _looks_like_project_list_request(raw_msg):
        return None

    if not _has_project_list_filters(raw_msg):
        return _project_list_clarification(raw_msg)

    today = date.today()
    date_range = _detect_date_range_from_query(raw_msg)
    if date_range:
        raw_from, raw_to = date_range
    else:
        # For generic project list/filter asks without explicit dates, use full history.
        raw_from, raw_to = PROJECT_LIST_HISTORY_START, today
    due_cutoff = _extract_due_date_filter_from_query(raw_msg)
    requested_statuses = _detect_statuses_from_query(raw_msg)
    # For created/quotation date windows fully in the future, return empty by design
    # instead of clamping to "today" (which can leak unrelated records).
    if date_range and not _due_listing_intent(raw_msg) and raw_from > today and raw_to > today:
        date_from_s = _normalize_date(raw_from)
        date_to_s = _normalize_date(raw_to)
        status_labels = sorted(list(requested_statuses)) if requested_statuses else None
        answer = _friendly_summary(
            message=raw_msg,
            date_from=date_from_s,
            date_to=date_to_s,
            total_records=0,
            display_records=0,
            is_all=False,
            status_labels=status_labels,
            capped_at_chatbot_limit=False,
        )
        return {
            "answer": answer,
            "project_list": {
                "status": "Success",
                "code": "200",
                "totalPages": 0,
                "currentPage": 1,
                "totalRecords": 0,
                "displayRecords": 0,
                "projectDetails": [],
                "date_from": date_from_s,
                "date_to": date_to_s,
                "is_all_records": False,
                "truncated": False,
                "requested_statuses": sorted(list(requested_statuses)),
                "api_customer_name": None,
                "initial_display_limit": _INITIAL_DISPLAY_LIMIT_DEFAULT,
                "load_more_step": _LOAD_MORE_STEP_DEFAULT,
            },
        }
    # Due-date wording may extend into the future; do not clamp end to today in that case.
    due_listing = _due_listing_intent(raw_msg)
    due_in_calendar_window = bool(due_listing and not due_cutoff)
    if due_in_calendar_window and raw_to > today:
        date_from, date_to = raw_from, raw_to
    else:
        date_from, date_to = clamp_project_chatbot_date_range(raw_from, raw_to)
    date_from_s = _normalize_date(date_from)
    date_to_s = _normalize_date(date_to)

    # Due-date asks use ?due_date_from=&due_date_to= on QuotePlan (not created-date from/to).
    local_due_date_filter = False
    due_filter_from: date | None = None
    due_filter_to: date | None = None
    if due_listing and due_cutoff:
        target_date, due_mode = due_cutoff
        if due_mode == "on":
            due_filter_from = due_filter_to = target_date
        else:
            due_filter_from = PROJECT_LIST_HISTORY_START
            due_filter_to = target_date
        local_due_date_filter = True
    elif due_listing and date_range is not None:
        due_filter_from = date_from
        due_filter_to = date_to
        local_due_date_filter = True

    date_filter_field = "due_date" if local_due_date_filter else "date_created"

    display_date_from_s = date_from_s
    display_date_to_s = date_to_s
    if local_due_date_filter and due_filter_from and due_filter_to:
        display_date_to_s = _normalize_date(due_filter_to)
        if due_cutoff and due_cutoff[1] == "by":
            display_date_from_s = display_date_to_s
        else:
            display_date_from_s = _normalize_date(due_filter_from)

    # Pass ?from=&to= for created-date windows; due-date windows rely on due_date_from/to.
    explicit_created_date = _explicit_created_date_intent(raw_msg)
    single_day_range = bool(date_range and raw_from == raw_to)
    if local_due_date_filter:
        api_date_from_s = None
        api_date_to_s = None
    elif (explicit_created_date or single_day_range) and date_range:
        # QuotePlan ?from=&to= often filters modify/quotation date, not date_created.
        # Scan without API date bounds and apply a strict local created-date filter.
        api_date_from_s = None
        api_date_to_s = None
    else:
        api_date_from_s = date_from_s
        api_date_to_s = date_to_s
    local_created_date_filter = bool(
        date_range is not None and not local_due_date_filter
    )
    excluded_statuses = _extract_excluded_statuses_from_query(raw_msg)
    api_status_filters = _api_status_filter_for_query(requested_statuses)
    customer_name_for_api = _extract_customer_name_for_api_filter(raw_msg)
    customer_or_terms, customer_contains = _extract_customer_or_filters(raw_msg)
    if len(customer_or_terms) > 1 or customer_contains:
        customer_name_for_api = None
    project_name_contains = _extract_project_name_contains(raw_msg)
    manager_terms = _extract_manager_terms(raw_msg)
    created_by_terms = _extract_created_by_terms(raw_msg)
    numeric_filters = _extract_numeric_filters(raw_msg)
    sort_key, sort_desc, explicit_limit = _extract_sort_and_limit(raw_msg)
    has_local_filters = bool(
        requested_statuses
        or excluded_statuses
        or customer_or_terms
        or customer_contains
        or project_name_contains
        or manager_terms
        or created_by_terms
        or numeric_filters
        or local_created_date_filter
        or local_due_date_filter
    )
    api_column_filters = _extract_project_api_column_filters(
        raw_msg,
        customer_name=customer_name_for_api,
    )
    if local_due_date_filter and due_filter_from and due_filter_to:
        api_column_filters["due_date_from"] = _normalize_date(due_filter_from)
        api_column_filters["due_date_to"] = _normalize_date(due_filter_to)
    elif (explicit_created_date or single_day_range) and date_range:
        api_column_filters["date_created_from"] = date_from_s
        api_column_filters["date_created_to"] = date_to_s
        api_column_filters["created_from"] = date_from_s
        api_column_filters["created_to"] = date_to_s
    if customer_contains:
        api_column_filters["customer_name"] = customer_contains
        api_column_filters["customer_name_like"] = customer_contains
        api_column_filters["customer"] = customer_contains
    attempted_customer_fallback = False

    instance_name = _instance_name(domain_chatbot)
    if not instance_name:
        raise ValueError("Missing QuotePlan instance/domain (domain_chatbot).")
    username_header = _username(username_chatbot)
    api_key_header = _api_key(api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)
    if not has_quoteplan_permission(auth.permissions, PERM_VIEW_PROJECT):
        return {
            "answer": PERMISSION_DENIED_VIEW_PROJECT,
            "project_list": {
                "status": "Success",
                "code": "403",
                "totalPages": 0,
                "currentPage": 1,
                "totalRecords": 0,
                "displayRecords": 0,
                "projectDetails": [],
            },
        }
    token = auth.token

    is_all = _should_show_all_records(raw_msg)
    # Keep collecting full matched records (up to hard safety max) so CSV export
    # can always include complete API results even when table UI shows fewer rows.
    max_rows_needed = _MAX_ALL_RECORDS_RETURNED

    collected: list[dict] = []
    seen_row_keys: set[str] = set()
    total_records_val: int | None = None
    filtered_total_count = 0
    total_pages = 1
    current_page = 1

    page = 1
    while True:
        qp_resp = _quoteplan_get_project_page(
            page=page,
            instance_name=instance_name,
            token=token,
            username_header=username_header,
            api_key_header=api_key_header,
            date_from=api_date_from_s,
            date_to=api_date_to_s,
            customer_name=customer_name_for_api,
            status_filters=api_status_filters,
            extra_query_params=api_column_filters,
        )

        qp_status = (qp_resp.get("status") or "").lower()
        qp_code = str(qp_resp.get("code") or "")
        if qp_status != "success" or qp_code not in ("200", "201"):
            # Some instances return "No Records Found" for strict customer_name matching.
            # Fallback: retry without API customer filter; local customer matcher still applies.
            if (
                customer_name_for_api
                and not attempted_customer_fallback
                and _is_no_records_message(qp_resp)
            ):
                attempted_customer_fallback = True
                customer_name_for_api = None
                api_column_filters.pop("customer_name", None)
                continue
            message_from_qp = qp_resp.get("message") or "Failed to fetch projects."
            raise ValueError(_error_detail(f"QuotePlan error: {message_from_qp}"))

        if total_records_val is None:
            total_records_candidate = _to_int(qp_resp.get("totalRecords"))
            if total_records_candidate is not None:
                total_records_val = total_records_candidate

        total_pages_candidate = _resolve_total_pages(qp_resp)
        if total_pages_candidate is not None and total_pages_candidate > 0:
            total_pages = total_pages_candidate

        rows = _extract_project_rows(qp_resp)
        for row in rows:
            if not isinstance(row, dict):
                continue

            row_key = _project_row_dedupe_key(row)
            if row_key in seen_row_keys:
                continue

            if local_created_date_filter:
                row_created = _row_created_date_for_list_window(row)
                if row_created is None or row_created < date_from or row_created > date_to:
                    continue

            if local_due_date_filter and due_filter_from and due_filter_to:
                row_due = _row_due_date_for_list_window(row)
                if row_due is None or row_due < due_filter_from or row_due > due_filter_to:
                    continue

            if not _row_matches_lookup_filters(
                row,
                ref=None,
                requested_statuses=requested_statuses,
                excluded_statuses=excluded_statuses,
                customer_terms=[],
                customer_or_terms=customer_or_terms,
                customer_contains=customer_contains,
                project_name_contains=project_name_contains,
                manager_terms=manager_terms,
                created_by_terms=created_by_terms,
                text_terms=[],
                actual_cost_filter=None,
                numeric_filters=numeric_filters,
            ):
                continue

            seen_row_keys.add(row_key)
            filtered_total_count += 1
            if len(collected) < max_rows_needed:
                collected.append(_extract_project_fields_for_ui(row))

        current_page = page
        if page >= total_pages:
            break

        page += 1

        # Additional safety break.
        if page > 10000:
            break

    if sort_key:
        if sort_key == "quoted_price":
            collected.sort(key=lambda r: float(_extract_quoted_price(r) or 0.0), reverse=sort_desc)
        elif sort_key == "actual_cost":
            collected.sort(key=lambda r: float(_extract_actual_cost(r) or 0.0), reverse=sort_desc)
        else:
            collected.sort(
                key=lambda r: (
                    parse_project_row_value(r.get("date_created") or r.get("created_at") or r.get("quotation_send_date"))
                    or date.min
                ),
                reverse=sort_desc,
            )
    if explicit_limit is not None and explicit_limit > 0:
        collected = collected[:explicit_limit]

    effective_total_records = (
        filtered_total_count
        if has_local_filters
        else (total_records_val if total_records_val is not None else filtered_total_count)
    )
    capped_at_chatbot_limit = (
        (isinstance(effective_total_records, int) and effective_total_records > _CHATBOT_PROJECT_TABLE_MAX_ROWS)
        or len(collected) >= _CHATBOT_PROJECT_TABLE_MAX_ROWS
    )
    truncated = (
        isinstance(effective_total_records, int)
        and effective_total_records > len(collected)
        and len(collected) >= _CHATBOT_PROJECT_TABLE_MAX_ROWS
    )

    display_records = len(collected)
    payload = {
        "status": "Success",
        "code": "200",
        "totalPages": total_pages,
        "currentPage": current_page,
        "totalRecords": effective_total_records,
        "displayRecords": display_records,
        "projectDetails": collected,
        "date_from": display_date_from_s,
        "date_to": display_date_to_s,
        "date_filter_field": date_filter_field,
        "is_all_records": is_all,
        "truncated": truncated,
        "requested_statuses": sorted(list(requested_statuses)),
        "api_customer_name": customer_name_for_api,
        "initial_display_limit": _INITIAL_DISPLAY_LIMIT_DEFAULT,
        "load_more_step": _LOAD_MORE_STEP_DEFAULT,
    }

    status_labels = sorted(list(requested_statuses)) if requested_statuses else None
    initial_visible = min(display_records, _INITIAL_DISPLAY_LIMIT_DEFAULT)
    answer = _friendly_summary(
        message=raw_msg,
        date_from=display_date_from_s,
        date_to=display_date_to_s,
        total_records=payload["totalRecords"],
        display_records=initial_visible,
        is_all=is_all,
        status_labels=status_labels,
        capped_at_chatbot_limit=capped_at_chatbot_limit,
        date_filter_field=date_filter_field,
    )

    return {"answer": answer, "project_list": payload}

