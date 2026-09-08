"""Timesheet Operations: PTO and weekly time-tracking reports for chatbot."""

from __future__ import annotations

from datetime import date, timedelta
import json
import re
from typing import Any
from urllib import parse as urlparse
from urllib import error as urlerror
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
)
from backend.project_list import _detect_date_range_from_query
from backend.project_pnl import _extract_project_name

# QuotePlan qp_timetracking APIs allow limit 1–1000 (default 100).
_MAX_RETURNED_ROWS = 1000
_DEFAULT_INITIAL_DISPLAY_LIMIT = 10
_DEFAULT_LOAD_MORE_STEP = 10

_TIMESHEET_STATUS_ALIASES: dict[str, tuple[str, ...]] = {
    "NO STATUS": ("no status", "not submitted", "no submission"),
    "EMAILED": ("emailed", "email", "submitted"),
    "APPROVED": ("approved", "approve"),
    "REJECTED": ("rejected", "reject"),
}

_PTO_NAME_STOPWORDS = frozenset(
    {
        "give",
        "how",
        "many",
        "much",
        "latest",
        "pto",
        "ptos",
        "used",
        "taken",
        "remaining",
        "balance",
        "left",
        "available",
        "consumed",
        "this",
        "last",
        "year",
        "month",
        "months",
        "days",
        "week",
        "weeks",
        "report",
        "summary",
        "show",
        "list",
        "me",
        "the",
        "for",
        "user",
        "employee",
        "employees",
        "all",
        "everyone",
        "everybody",
        "company",
        "from",
        "to",
        "date",
        "range",
        "between",
        "in",
        "of",
        "has",
        "have",
        "is",
        "are",
        "there",
        "and",
        "working",
        "on",
        "a",
        "an",
    }
)

_ALL_EMPLOYEE_NAME_ALIASES = frozenset(
    {
        "all",
        "all employees",
        "all employee",
        "everyone",
        "everybody",
        "company",
        "all users",
        "all user",
        "list all",
    }
)

_NAME_TRAIL_RE = (
    r"\b(?:and|how|from|to|between|this|last|in\s+20\d{2}|for\s+date|"
    r"status|approved|rejected|weekly|timesheet|report|summary)\b"
)


def _normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    raw = str(value).strip()
    if not raw:
        return None
    raw = raw.replace(",", "")
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", raw):
        try:
            return float(raw)
        except Exception:
            return None
    return None


def _to_int(value: Any) -> int | None:
    num = _to_float(value)
    if num is None:
        return None
    try:
        return int(num)
    except Exception:
        return None


def _contains_timesheet_word(message: str) -> bool:
    q = (message or "").lower()
    return bool(
        re.search(r"\b(timesheet|timesheets|time\s*sheet|time\s*tracking)\b", q)
        or "pto" in q
        or "holiday" in q
    )


_USER_WISE_RE = r"\b(user[-\s]*wise|userwise|employee[-\s]*wise|employeewise|person[-\s]*wise|by\s+user|by\s+employee)\b"
_PROJECT_WISE_RE = r"\b(project[-\s]*wise|projectwise|by\s+project)\b"


def _is_pto_user_wise_query(message: str) -> bool:
    q = (message or "").lower()
    if "pto" not in q:
        return False
    if re.search(r"\b(weekly|user[-\s]*wise|userwise|project[-\s]*wise|projectwise)\b", q):
        return False
    return bool(
        re.search(r"\b(used|taken|remaining|balance|left|avail(?:able)?|consumed)\b", q)
        or re.search(r"\bhow\s+(?:much|many)\b", q)
        or re.search(r"\b(this|last)\s+(year|month)\b", q)
        or re.search(r"\blast\s+\d+\s+days?\b", q)
        or re.search(r"\b\d{4}\b", q)
        or re.search(r"\b(report|summary|date\s+range|from|between)\b", q)
        or re.search(r"\b(user|employee)\b", q)
    )


def _is_weekly_user_wise_query(message: str) -> bool:
    q = (message or "").lower()
    if re.search(r"\b(project[-\s]*wise|projectwise)\b", q):
        return False
    if not re.search(r"\bweekly\b", q):
        return False
    return bool(re.search(_USER_WISE_RE, q))


def _is_weekly_project_wise_query(message: str) -> bool:
    q = (message or "").lower()
    if not re.search(r"\bweekly\b", q):
        return False
    return bool(re.search(_PROJECT_WISE_RE, q))


def _extract_status_filter(message: str) -> str | None:
    q = (message or "").lower()
    for canonical, aliases in _TIMESHEET_STATUS_ALIASES.items():
        for alias in aliases:
            if re.search(rf"\b{re.escape(alias)}\b", q):
                return canonical
    return None


def _wants_all_employees_pto(message: str) -> bool:
    q = (message or "").lower()
    if re.search(
        r"\b(all\s+employees?|all\s+users?|everyone|everybody|company[\s-]?wide|"
        r"entire\s+company|whole\s+company)\b",
        q,
    ):
        return True
    if re.search(r"\bpto\s+report\b", q) and not re.search(r"\bfor\s+[A-Za-z]", q):
        return True
    return False


def _wants_all_projects(message: str) -> bool:
    q = (message or "").lower()
    return bool(
        re.search(
            r"\b(all\s+projects?|every\s+project|all\s+project\s+nos?|company[\s-]?wide)\b",
            q,
        )
    )


def _clean_name_candidate(raw: str) -> str | None:
    text = _normalize_space(raw).strip(" ,.;:!?")
    if not text:
        return None
    text = re.split(
        r"\b(?:status|from|to|between|project|week|weekly|timesheet|report|"
        r"summary|and|how|many|for\s+year|this\s+year|last\s+year|this\s+month|"
        r"last\s+month|used|taken|remaining|balance|left|available|consumed|"
        r"in\s+20\d{2})\b",
        text,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip(" ,.;:!?")
    if not text:
        return None
    tokens = [t for t in text.split() if t.lower() not in _PTO_NAME_STOPWORDS]
    text = " ".join(tokens).strip(" ,.;:!?")
    if len(text) < 2:
        return None
    if text.lower() in _ALL_EMPLOYEE_NAME_ALIASES:
        return None
    if not re.search(r"[A-Za-z]", text):
        return None
    return text


def _normalize_timesheet_typos(message: str) -> str:
    """Fix common typos that break filter extraction, e.g. 'fo' → 'for'."""
    text = (message or "").strip()
    text = re.sub(r"\bfo\b", "for", text, flags=re.IGNORECASE)
    return text


def _extract_full_name_filter(
    message: str,
    *,
    username_chatbot: str | None = None,
    fullname_chatbot: str | None = None,
) -> str | None:
    text = _normalize_timesheet_typos(message)
    if not text:
        return None
    if _wants_all_employees_pto(text) and re.search(
        r"\b(all\s+employees?|all\s+users?|everyone|everybody|company[\s-]?wide)\b",
        text,
        flags=re.IGNORECASE,
    ):
        return None
    if _wants_all_projects(text):
        return None
    for_project = bool(re.search(r"\bfor\s+project\b", text, flags=re.IGNORECASE))
    patterns = (
        # "timesheet for Kaitlyn Walls for project 999"
        r"\b(?:timesheet|report)\s+for\s+(?:user\s+|employee\s+)?(?!project\b)(?P<val>[A-Za-z][A-Za-z .'-]{1,80}?)\s+"
        r"for\s+project\b",
        r"\bpto\s+report\s+for\s+(?:user\s+|employee\s+)?(?P<val>[A-Za-z][A-Za-z .'-]{1,80}?)"
        rf"(?:\s+{_NAME_TRAIL_RE}|\s*$)",
        r"\bptos?\s+for\s+(?:the\s+)?(?:user\s+|employee\s+)?(?P<val>[A-Za-z][A-Za-z .'-]{1,80}?)"
        rf"(?:\s+{_NAME_TRAIL_RE}|\s*$)",
        r"\bpto\s+has\s+(?P<val>[A-Za-z][A-Za-z .'-]{1,80}?)\s+"
        r"(?:used|taken|remaining|left|balance|available|consumed)\b",
        r"\bpto\s+(?P<val>[A-Za-z][A-Za-z .'-]{1,80}?)\s+"
        r"(?:has|have)\s+(?:used|taken|remaining|left|balance|available|consumed)\b",
        r"\bpto\s+(?P<val>[A-Za-z][A-Za-z .'-]{1,80}?)\s+"
        r"(?:used|taken|remaining|left)\b",
        r"\bpto\s+(?:did|does)\s+(?P<val>[A-Za-z][A-Za-z .'-]{1,80}?)\s+"
        r"(?:use|used|take|taken)\b",
        r"\bpto\s+(?:used|taken|remaining|balance|left|available)\s+"
        r"(?:by|for)\s+(?:user\s+|employee\s+)?(?P<val>[A-Za-z][A-Za-z .'-]{1,80}?)"
        rf"(?:\s+{_NAME_TRAIL_RE}|\s*$)",
        r"\b(?:available|used|taken|remaining|balance)\s+for\s+"
        r"(?:user\s+|employee\s+)?(?P<val>[A-Za-z][A-Za-z .'-]{1,80}?)"
        rf"(?:\s+{_NAME_TRAIL_RE}|\s*$)",
        *(
            ()
            if for_project
            else (
                r"\bfor\s+(?P<val>[A-Za-z][A-Za-z .'-]{1,80}?)"
                rf"(?:\s+{_NAME_TRAIL_RE}|\s*$)",
            )
        ),
        r"\bfull\s+name\s*[:=\-]?\s*(?P<val>[A-Za-z][A-Za-z .'-]{1,80})",
        r"\b(?:employee\s+name|user\s+name)\s*[:=\-]?\s*(?P<val>[A-Za-z][A-Za-z .'-]{1,80})",
        r"\b(?:user|employee)\s*[:=\-]?\s*(?!wise\b)(?P<val>[A-Za-z][A-Za-z .'-]{1,80}?)"
        rf"(?:\s+{_NAME_TRAIL_RE}|\s*$)",
        r"\bfor\s+(?:user|employee)\s+(?!wise\b)(?P<val>[A-Za-z][A-Za-z .'-]{1,80}?)"
        rf"(?:\s+{_NAME_TRAIL_RE}|\s*$)",
        r"\b(?:user\s*wise|userwise|employee\s*wise|employeewise|person\s*wise)\s+"
        r"(?:timesheet\s+)?(?:report\s+)?for\s+(?!project\b)(?P<val>[A-Za-z][A-Za-z .'-]{1,80}?)"
        rf"(?:\s+{_NAME_TRAIL_RE}|\s*$)",
        r"\b(?:user\s*wise|userwise|employee\s*wise|employeewise)\s+"
        r"(?:timesheet\s+)?(?:report\s+)?(?P<val>[A-Za-z][A-Za-z .'-]{1,80}?)\s+"
        r"(?:this\s+year|last\s+year|from\b|in\s+20\d{2}|between\b)",
    )
    skip_names = {
        "project",
        "wise",
        "timesheet",
        "report",
        "summary",
        "approved",
        "rejected",
        "emailed",
        "status",
        "employees",
        "working",
        "month",
        "year",
        "days",
        "week",
    }
    for pattern in patterns:
        m = re.search(pattern, text, flags=re.IGNORECASE)
        if not m:
            continue
        cleaned = _clean_name_candidate(str(m.group("val") or ""))
        if cleaned and cleaned.lower() not in skip_names:
            return cleaned

    q = text.lower()
    if re.search(r"\b(my|i|me)\b", q) and (
        "pto" in q
        or re.search(r"\b(timesheet|time\s*sheet|time\s*tracking|user\s*wise|employee\s*wise)\b", q)
    ):
        for candidate in (fullname_chatbot, username_chatbot):
            cleaned = _normalize_space(candidate or "").strip(" ,.;:!?")
            if cleaned and cleaned.lower() not in {"guest", "guest-user", "username_chatbot"}:
                return cleaned
    return None


def _looks_like_project_number(token: str) -> bool:
    t = (token or "").strip()
    if not t or " " in t:
        return False
    if t.lower() in {"name", "status", "wise", "report", "timesheet", "no", "number"}:
        return False
    return bool(re.search(r"\d", t))


def _extract_project_no_filter(message: str) -> str | None:
    text = _normalize_timesheet_typos(message)
    if not text or _wants_all_projects(text):
        return None
    patterns = (
        r"\b(?:project|proj)\.?\s*(?:no|number|#)\s*[-:=#\s]?\s*(?P<val>[A-Za-z0-9][A-Za-z0-9._-]{0,80})\b",
        r"\bfor\s+project\s+(?:no\.?|number)\s*[-:=#\s]?\s*(?P<val>[A-Za-z0-9][A-Za-z0-9._-]{0,80})\b",
        r"\b(?:working\s+on\s+)?project\s+(?=[A-Za-z0-9._-]*\d)(?P<val>[A-Za-z0-9][A-Za-z0-9._-]{0,80})\b",
    )
    for pattern in patterns:
        m = re.search(pattern, text, flags=re.IGNORECASE)
        if not m:
            continue
        token = str(m.group("val") or "").strip()
        if _looks_like_project_number(token):
            return token
    return None


def _extract_timesheet_project_name(message: str) -> str | None:
    text = (message or "").strip()
    if not text or _wants_all_projects(text):
        return None
    if not re.search(r"\b(?:for\s+project|project\s+name|project_name)\b", text, flags=re.IGNORECASE):
        return None
    name = _extract_project_name(text)
    if not name:
        return None
    name = re.split(
        r"\b(?:this\s+year|last\s+year|from|to|between|status|approved|rejected|"
        r"emailed|weekly|timesheet|user\s*wise|project\s*wise|for\s+user|in\s+20\d{2})\b",
        name,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip(" ,.;:!?-_")
    name = re.sub(r"^(?:no\.?|number|#)\s+", "", name, flags=re.IGNORECASE).strip()
    if not name or name.lower() in {"wise", "report", "timesheet", "name", "no", "number", "all"}:
        return None
    if _looks_like_project_number(name):
        return None
    return name


def _extract_year_filter(message: str) -> tuple[str | None, str | None]:
    q = (message or "").lower()
    current_year = date.today().year
    if re.search(r"\b(this|last)\s+month\b", q) or re.search(r"\blast\s+\d+\s+days?\b", q):
        return (None, None)
    if re.search(r"\b(from|between)\b", q) and re.search(r"\b(to|and|till)\b", q):
        return (None, None)
    year_match = re.search(r"\b(20\d{2})\b", q)
    if year_match:
        year = int(year_match.group(1))
        return (f"{year:04d}-01-01", f"{year:04d}-12-31")
    if re.search(r"\bthis\s+year\b", q):
        return (f"{current_year:04d}-01-01", f"{current_year:04d}-12-31")
    if re.search(r"\blast\s+year\b", q):
        year = current_year - 1
        return (f"{year:04d}-01-01", f"{year:04d}-12-31")
    return (None, None)


def _extract_calendar_year_phrase(message: str) -> tuple[str | None, str | None]:
    q = (message or "").lower()
    current_year = date.today().year
    if re.search(r"\bthis\s+year\b", q):
        return (f"{current_year:04d}-01-01", f"{current_year:04d}-12-31")
    if re.search(r"\blast\s+year\b", q):
        year = current_year - 1
        return (f"{year:04d}-01-01", f"{year:04d}-12-31")
    if re.search(r"\b(from|between)\b", q):
        return (None, None)
    m = re.search(r"\b(?:in|for|year)\s+(20\d{2})\b", q)
    if m:
        year = int(m.group(1))
        return (f"{year:04d}-01-01", f"{year:04d}-12-31")
    return (None, None)


def _resolve_weekly_date_window(message: str) -> tuple[str | None, str | None]:
    year_from, year_to = _extract_calendar_year_phrase(message)
    if year_from and year_to:
        return year_from, year_to
    date_range = _detect_date_range_from_query(message)
    if date_range:
        return date_range[0].isoformat(), date_range[1].isoformat()
    return None, None


def _requested_weekly_filters_present(
    *,
    project_name: str | None,
    project_no: str | None,
    full_name: str | None,
    status: str | None,
    date_from_s: str | None,
    date_to_s: str | None,
) -> bool:
    return bool(project_name or project_no or full_name or status or (date_from_s and date_to_s))


def _weekly_timesheet_clarification(kind: str) -> dict[str, Any]:
    options = _weekly_timesheet_clarification_options(kind)
    if kind == "weekly_user_wise":
        intro = (
            "I'm not sure which weekly user-wise timesheet you want. Please specify an employee name, "
            "project number, status, or a date range.\n\nExamples:\n"
        )
    else:
        intro = (
            "I'm not sure which weekly project-wise timesheet you want. Please specify a project number, "
            "employee name, status, or a date range.\n\nExamples:\n"
        )
    examples = "\n".join(f"- {opt}" for opt in options)
    return {"answer": intro + examples}


def _pto_clarification() -> dict[str, Any]:
    today = date.today()
    default_from = (today - timedelta(days=7)).isoformat()
    default_to = today.isoformat()
    options = [
        "How much PTO has John Smith used this year",
        f"Show PTO report from {default_from} to {default_to}",
        f"Show PTO report for John Smith from {today.replace(month=1, day=1).isoformat()} to {default_to}",
    ]
    answer = (
        "Please tell me whose PTO you want (or all employees) and the year or date range to check.\n\n"
        "Examples:\n" + "\n".join(f"- {opt}" for opt in options)
    )
    return {"answer": answer}


def _weekly_timesheet_clarification_options(kind: str) -> list[str]:
    today = date.today()
    default_from = (today - timedelta(days=7)).isoformat()
    default_to = today.isoformat()
    month_start = today.replace(day=1).isoformat()
    if kind == "weekly_user_wise":
        return [
            f"Show weekly user wise timesheet for user John Smith from {default_from} to {default_to}",
            f"Show approved weekly user wise timesheet from {month_start} to {default_to}",
            "Show weekly user wise timesheet for user John Smith this year",
        ]
    return [
        "Show weekly project wise timesheet for project no P-1001",
        f"Show weekly project wise timesheet for all projects from {default_from} to {default_to}",
        f"Show approved weekly project wise timesheet from {month_start} to {default_to}",
    ]


def _timesheet_headers(token: str, username_header: str, api_key_header: str) -> dict[str, str]:
    return {
        "Authorization": "Bearer " + token,
        "Username": username_header or Username,
        "Key": api_key_header or API_KEY or "",
        "Accept": "application/json",
        "Api-Call": "Via_Chatbot",
    }


def _fetch_qp_json(
    *,
    instance_name: str,
    endpoint: str,
    params: dict[str, Any],
    headers: dict[str, str],
    error_label: str,
) -> dict[str, Any]:
    filtered_params = {
        key: value
        for key, value in params.items()
        if value is not None and str(value).strip() != ""
    }
    qs = urlparse.urlencode(filtered_params)
    url = _build_qp_url(instance_name, endpoint)
    if qs:
        url = f"{url}?{qs}"
    req = urlrequest.Request(url, data=None, method="GET", headers=headers)
    try:
        with urlrequest.urlopen(req, timeout=60) as resp:
            raw_body = resp.read().decode("utf-8")
    except urlerror.HTTPError as e:
        detail = e.read().decode("utf-8", errors="ignore") or str(e)
        raise ValueError(_error_detail(f"{error_label} failed: {detail}"))
    except Exception as e:
        raise ValueError(_error_detail(f"{error_label} error: {e}"))

    try:
        qp_resp = json.loads(raw_body) if raw_body else {}
    except json.JSONDecodeError:
        raise ValueError(_error_detail(f"{error_label} returned invalid JSON"))

    qp_status = str(qp_resp.get("status") or "").strip().lower()
    qp_code = str(qp_resp.get("code") or "").strip()
    if qp_status != "success" or qp_code not in ("200", "201"):
        message_from_qp = str(qp_resp.get("message") or "QuotePlan request failed.").strip()
        if "no record" in message_from_qp.lower():
            return {"status": "Success", "code": "200"}
        raise ValueError(_error_detail(f"QuotePlan error: {message_from_qp}"))
    return qp_resp


def _empty_timesheet_payload(kind: str, columns: list[str]) -> dict[str, Any]:
    return {
        "status": "Success",
        "code": "200",
        "kind": kind,
        "columns": columns,
        "rows": [],
        "rows_all": [],
        "totalRecords": 0,
        "displayRecords": 0,
        "initial_display_limit": _DEFAULT_INITIAL_DISPLAY_LIMIT,
        "load_more_step": _DEFAULT_LOAD_MORE_STEP,
    }


def _build_timesheet_payload(
    *,
    kind: str,
    columns: list[str],
    rows: list[dict[str, Any]],
    requested_filters: dict[str, Any],
) -> dict[str, Any]:
    payload = _empty_timesheet_payload(kind, columns)
    payload["rows_all"] = rows
    payload["rows"] = rows[:_DEFAULT_INITIAL_DISPLAY_LIMIT]
    payload["totalRecords"] = len(rows)
    payload["displayRecords"] = len(payload["rows"])
    payload["requested_filters"] = requested_filters
    return payload


def _flatten_pto_rows(qp_resp: dict[str, Any]) -> list[dict[str, Any]]:
    employees = qp_resp.get("employeeData")
    if not isinstance(employees, list):
        return []
    rows: list[dict[str, Any]] = []
    for emp in employees:
        if not isinstance(emp, dict):
            continue
        year_list = emp.get("yearWiseList")
        if not isinstance(year_list, list) or not year_list:
            rows.append(
                {
                    "Employee ID": emp.get("employeeId"),
                    "Employee Name": emp.get("employeeName"),
                    "Joining Date": emp.get("joiningDate"),
                    "From Date": None,
                    "To Date": None,
                    "PTO Allowed": None,
                    "PTO Taken": None,
                    "PTO Balance": None,
                    "Holidays": None,
                }
            )
            continue
        for year_row in year_list:
            if not isinstance(year_row, dict):
                continue
            rows.append(
                {
                    "Employee ID": emp.get("employeeId"),
                    "Employee Name": emp.get("employeeName"),
                    "Joining Date": emp.get("joiningDate"),
                    "From Date": year_row.get("fromDate"),
                    "To Date": year_row.get("toDate"),
                    "PTO Allowed": year_row.get("ptoAllowed"),
                    "PTO Taken": year_row.get("ptoTaken"),
                    "PTO Balance": year_row.get("ptoBalance"),
                    "Holidays": year_row.get("holidays"),
                }
            )
    return rows


def _pto_row_year(row: dict[str, Any]) -> int | None:
    for key in ("From Date", "To Date"):
        raw = str(row.get(key) or "")
        m = re.search(r"(20\d{2})", raw)
        if m:
            return int(m.group(1))
    return None


def _dates_overlap(a_from: str | None, a_to: str | None, b_from: str | None, b_to: str | None) -> bool:
    if not a_from or not a_to or not b_from or not b_to:
        return False
    return a_from <= b_to and b_from <= a_to


def _filter_pto_rows_for_year(
    rows: list[dict[str, Any]],
    date_from_s: str | None,
    date_to_s: str | None,
) -> list[dict[str, Any]]:
    """Keep yearWise rows that overlap the requested window."""
    if not date_from_s or not date_to_s:
        return rows
    overlapped = [
        row
        for row in rows
        if _dates_overlap(
            str(row.get("From Date") or ""),
            str(row.get("To Date") or ""),
            date_from_s,
            date_to_s,
        )
    ]
    if overlapped:
        return overlapped
    year_m = re.match(r"^(20\d{2})", date_from_s.strip())
    if not year_m:
        return rows
    want_year = int(year_m.group(1))
    filtered = [row for row in rows if _pto_row_year(row) == want_year]
    return filtered if filtered else rows


def _resolve_pto_date_window(message: str) -> tuple[str | None, str | None]:
    """Prefer explicit year phrases for PTO; avoid clamping 'this year' to today."""
    year_from, year_to = _extract_year_filter(message)
    if year_from and year_to:
        return year_from, year_to
    date_range = _detect_date_range_from_query(message)
    if date_range:
        return date_range[0].isoformat(), date_range[1].isoformat()
    return None, None


def _flatten_weekly_user_rows(qp_resp: dict[str, Any]) -> list[dict[str, Any]]:
    weeks = qp_resp.get("week_data")
    if not isinstance(weeks, list):
        return []
    rows: list[dict[str, Any]] = []
    for week in weeks:
        if not isinstance(week, dict):
            continue
        week_label = week.get("week")
        users = week.get("userData")
        if not isinstance(users, list):
            continue
        for user_item in users:
            if not isinstance(user_item, dict):
                continue
            user_name = user_item.get("user_name")
            projects = user_item.get("projectData")
            if not isinstance(projects, list):
                continue
            for project in projects:
                if not isinstance(project, dict):
                    continue
                rows.append(
                    {
                        "Week": week_label,
                        "User": user_name,
                        "Project No:Project Name": f"{project.get('project_no') or ''}:{project.get('project_name') or ''}".strip(":"),
                        "Customer": project.get("customer_name"),
                        "Status": project.get("status"),
                        "Reg": project.get("reg"),
                        "OT": project.get("ot"),
                        "DT": project.get("dt"),
                        "TT": project.get("tt"),
                        "Holiday": project.get("holiday"),
                        "PTO": project.get("pto"),
                        "Total Hours": project.get("totalHrs"),
                    }
                )
    return rows


def _flatten_weekly_project_rows(qp_resp: dict[str, Any]) -> list[dict[str, Any]]:
    weeks = qp_resp.get("week_data")
    if not isinstance(weeks, list):
        return []
    rows: list[dict[str, Any]] = []
    for week in weeks:
        if not isinstance(week, dict):
            continue
        week_label = week.get("week")
        projects = week.get("projectData")
        if not isinstance(projects, list):
            continue
        for project in projects:
            if not isinstance(project, dict):
                continue
            users = project.get("userData")
            if not isinstance(users, list):
                continue
            for user_item in users:
                if not isinstance(user_item, dict):
                    continue
                rows.append(
                    {
                        "Week": week_label,
                        "Project No:Project Name": f"{project.get('project_no') or ''}:{project.get('project_name') or ''}".strip(":"),
                        "Customer": project.get("customer_name"),
                        "User": user_item.get("user_name"),
                        "Status": user_item.get("status"),
                        "Reg": user_item.get("reg"),
                        "OT": user_item.get("ot"),
                        "DT": user_item.get("dt"),
                        "TT": user_item.get("tt"),
                        "Holiday": user_item.get("holiday"),
                        "PTO": user_item.get("pto"),
                        "Total Hours": user_item.get("totalHrs"),
                    }
                )
    return rows


def _pto_answer(
    full_name: str | None,
    rows: list[dict[str, Any]],
    from_s: str | None,
    to_s: str | None,
) -> str:
    who = full_name or "the requested user"
    row_count = len(rows)
    if row_count <= 0:
        return f"No PTO records found for {who}."
    if row_count == 1:
        row = rows[0]
        taken = row.get("PTO Taken")
        balance = row.get("PTO Balance")
        allowed = row.get("PTO Allowed")
        year_label = None
        year = _pto_row_year(row)
        if year is not None:
            year_label = str(year)
        elif from_s:
            year_m = re.match(r"^(20\d{2})", from_s)
            if year_m:
                year_label = year_m.group(1)
        bits: list[str] = []
        if allowed is not None:
            bits.append(f"{allowed} allowed")
        if taken is not None:
            bits.append(f"used {taken} hours")
        if balance is not None:
            bits.append(f"{balance} remaining")
        if bits:
            year_txt = f" for {year_label}" if year_label else ""
            return f"{who} has {', '.join(bits)}{year_txt}. Details are in the table below."
    if from_s and to_s:
        return f"Found {row_count} PTO record(s) for {who} from {from_s} to {to_s}. Details are in the table below."
    return f"Found {row_count} PTO record(s) for {who}. Details are in the table below."


def _weekly_answer(kind: str, row_count: int, filters: dict[str, Any]) -> str:
    label = "weekly user-wise timesheet" if kind == "weekly_user_wise" else "weekly project-wise timesheet"
    if row_count <= 0:
        return f"No records found for the {label} report."
    bits: list[str] = []
    if filters.get("full_name"):
        bits.append(f"user {filters['full_name']}")
    if filters.get("project_no"):
        bits.append(f"project {filters['project_no']}")
    elif filters.get("project_name"):
        bits.append(f"project {filters['project_name']}")
    elif filters.get("all_projects"):
        bits.append("all projects")
    if filters.get("status"):
        bits.append(f"status {filters['status']}")
    if filters.get("from") and filters.get("to"):
        bits.append(f"{filters['from']} to {filters['to']}")
    suffix = f" for {', '.join(bits)}" if bits else ""
    return f"Found {row_count} row(s) in the {label} report{suffix}. Details are in the table below."


def get_pto_user_wise_answer_from_query(
    message: str,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
    fullname_chatbot: str | None = None,
) -> dict[str, Any] | None:
    raw_msg = (message or "").strip()
    if not raw_msg or not _is_pto_user_wise_query(raw_msg):
        return None

    date_from_s, date_to_s = _resolve_pto_date_window(raw_msg)
    full_name = _extract_full_name_filter(
        raw_msg,
        username_chatbot=username_chatbot,
        fullname_chatbot=fullname_chatbot,
    )
    wants_all = _wants_all_employees_pto(raw_msg)
    person_specific = bool(
        re.search(
            r"\b(how\s+(?:much|many)|used|taken|remaining|balance|left|available|consumed|user|employee)\b",
            raw_msg,
            flags=re.IGNORECASE,
        )
    ) and not wants_all
    if not full_name and (person_specific or not (date_from_s and date_to_s)):
        return _pto_clarification()

    instance_name = _instance_name(domain_chatbot)
    if not instance_name:
        raise ValueError("Missing QuotePlan instance/domain (domain_chatbot).")
    username_header = _username(username_chatbot)
    api_key_header = _api_key(api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)

    api_params: dict[str, Any] = {
        "limit": _MAX_RETURNED_ROWS,
        "page": 0,
    }
    if full_name:
        api_params["full_name"] = full_name
    else:
        api_params["from"] = date_from_s
        api_params["to"] = date_to_s

    qp_resp = _fetch_qp_json(
        instance_name=instance_name,
        endpoint="/qp_timetracking/ptoUserWiseReport",
        params=api_params,
        headers=_timesheet_headers(auth.token, username_header, api_key_header),
        error_label="QuotePlan PTO user-wise report",
    )
    rows = _flatten_pto_rows(qp_resp)
    if full_name and date_from_s and date_to_s:
        rows = _filter_pto_rows_for_year(rows, date_from_s, date_to_s)
    columns = [
        "Employee ID",
        "Employee Name",
        "Joining Date",
        "From Date",
        "To Date",
        "PTO Allowed",
        "PTO Taken",
        "PTO Balance",
        "Holidays",
    ]
    payload = _build_timesheet_payload(
        kind="pto_user_wise",
        columns=columns,
        rows=rows,
        requested_filters={
            "endpoint": "qp_timetracking/ptoUserWiseReport",
            "full_name": full_name,
            "from": date_from_s if not full_name else None,
            "to": date_to_s if not full_name else None,
            "year_filter": (
                {"from": date_from_s, "to": date_to_s}
                if full_name and date_from_s and date_to_s
                else None
            ),
        },
    )
    return {
        "answer": _pto_answer(full_name, rows, date_from_s, date_to_s),
        "timesheet_list": payload,
    }


def _weekly_report_common(
    *,
    message: str,
    kind: str,
    endpoint: str,
    columns: list[str],
    flattener: Any,
    domain_chatbot: str | None,
    username_chatbot: str | None,
    api_key_chatbot: str | None,
    fullname_chatbot: str | None,
) -> dict[str, Any] | None:
    raw_msg = (message or "").strip()
    if not raw_msg:
        return None

    date_from_s, date_to_s = _resolve_weekly_date_window(raw_msg)
    full_name = None if _wants_all_projects(raw_msg) else _extract_full_name_filter(
        raw_msg,
        username_chatbot=username_chatbot,
        fullname_chatbot=fullname_chatbot,
    )
    project_no = _extract_project_no_filter(raw_msg)
    project_name = None if project_no else _extract_timesheet_project_name(raw_msg)
    status = _extract_status_filter(raw_msg)
    if not _requested_weekly_filters_present(
        project_name=project_name,
        project_no=project_no,
        full_name=full_name,
        status=status,
        date_from_s=date_from_s,
        date_to_s=date_to_s,
    ):
        return _weekly_timesheet_clarification(kind)

    instance_name = _instance_name(domain_chatbot)
    if not instance_name:
        raise ValueError("Missing QuotePlan instance/domain (domain_chatbot).")
    username_header = _username(username_chatbot)
    api_key_header = _api_key(api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)

    qp_resp = _fetch_qp_json(
        instance_name=instance_name,
        endpoint=endpoint,
        params={
            "project_name": project_name,
            "project_no": project_no,
            "full_name": full_name,
            "status": status,
            "from": date_from_s,
            "to": date_to_s,
            "limit": _MAX_RETURNED_ROWS,
            "page": 0,
        },
        headers=_timesheet_headers(auth.token, username_header, api_key_header),
        error_label=f"QuotePlan {kind} report",
    )
    rows = flattener(qp_resp)
    filters = {
        "endpoint": endpoint.lstrip("/"),
        "project_name": project_name,
        "project_no": project_no,
        "full_name": full_name,
        "all_projects": _wants_all_projects(raw_msg) or None,
        "status": status,
        "from": date_from_s,
        "to": date_to_s,
    }
    payload = _build_timesheet_payload(
        kind=kind,
        columns=columns,
        rows=rows,
        requested_filters=filters,
    )
    return {
        "answer": _weekly_answer(kind, len(rows), filters),
        "timesheet_list": payload,
    }


def get_weekly_user_wise_timesheet_answer_from_query(
    message: str,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
    fullname_chatbot: str | None = None,
) -> dict[str, Any] | None:
    raw_msg = (message or "").strip()
    if not raw_msg or not _is_weekly_user_wise_query(raw_msg):
        return None
    return _weekly_report_common(
        message=raw_msg,
        kind="weekly_user_wise",
        endpoint="/qp_timetracking/weeklyTimeTrackingReportUserWise",
        columns=[
            "Week",
            "User",
            "Project No:Project Name",
            "Customer",
            "Status",
            "Reg",
            "OT",
            "DT",
            "TT",
            "Holiday",
            "PTO",
            "Total Hours",
        ],
        flattener=_flatten_weekly_user_rows,
        domain_chatbot=domain_chatbot,
        username_chatbot=username_chatbot,
        api_key_chatbot=api_key_chatbot,
        fullname_chatbot=fullname_chatbot,
    )


def get_weekly_project_wise_timesheet_answer_from_query(
    message: str,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
    fullname_chatbot: str | None = None,
) -> dict[str, Any] | None:
    raw_msg = (message or "").strip()
    if not raw_msg or not _is_weekly_project_wise_query(raw_msg):
        return None
    return _weekly_report_common(
        message=raw_msg,
        kind="weekly_project_wise",
        endpoint="/qp_timetracking/weeklyTimeTrackingReportProjectWise",
        columns=[
            "Week",
            "Project No:Project Name",
            "Customer",
            "User",
            "Status",
            "Reg",
            "OT",
            "DT",
            "TT",
            "Holiday",
            "PTO",
            "Total Hours",
        ],
        flattener=_flatten_weekly_project_rows,
        domain_chatbot=domain_chatbot,
        username_chatbot=username_chatbot,
        api_key_chatbot=api_key_chatbot,
        fullname_chatbot=fullname_chatbot,
    )
