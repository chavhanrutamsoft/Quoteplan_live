"""Chatbot project helpers: date clamping (through today) and shared row-date parsing."""

from __future__ import annotations

from datetime import date, datetime
import re

# When QuotePlan APIs require a lower date bound for full-history listing (copy-from, lookup scan).
PROJECT_LIST_HISTORY_START = date(2015, 1, 1)
PROJECT_LIST_HISTORY_START_ISO = "2015-01-01"

# Backwards compatibility for imports that referenced the old 1 Jan 2025 floor.
PROJECT_CHATBOT_DATA_FROM = PROJECT_LIST_HISTORY_START
PROJECT_CHATBOT_DATA_FROM_ISO = PROJECT_LIST_HISTORY_START_ISO


def is_default_full_history_api_window(date_from_iso: str | None, date_to_iso: str | None) -> bool:
    """True when the filter is the QuotePlan full-history default (2015-01-01 through today), not a user-picked window."""
    if not date_from_iso or not date_to_iso:
        return False
    if (date_from_iso or "")[:10] != PROJECT_LIST_HISTORY_START_ISO:
        return False
    try:
        end = datetime.strptime((date_to_iso or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return False
    return end == date.today()
    

def clamp_project_chatbot_date_range(d_from: date, d_to: date) -> tuple[date, date]:
    """Restrict the requested window to end at today (no minimum start date)."""
    today = date.today()
    end = min(d_to, today)
    start = d_from if d_from <= end else end
    return (start, end)


def parse_project_row_value(raw_value: object) -> date | None:
    if raw_value is None:
        return None
    raw = str(raw_value).strip()
    if not raw:
        return None
    raw = raw.replace("Z", "+00:00")
    raw = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", raw, flags=re.IGNORECASE)
    # Normalize textual dates typed/stored with separators, e.g. 13-May-2026.
    raw = re.sub(r"(\d{1,2})[-/]([A-Za-z]+)[-/](\d{4})", r"\1 \2 \3", raw)
    raw = re.sub(r"([A-Za-z]+)[-/](\d{1,2})[-/](\d{4})", r"\1 \2 \3", raw)
    raw = re.sub(r",", " ", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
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
    for fmt in candidates:
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(raw).date()
    except ValueError:
        return None


def extract_project_row_date(row: dict) -> date | None:
    """Best-effort project row date (QuotePlan key naming varies by instance)."""
    for key in (
        "date_created",
        "dateCreated",
        "created_at",
        "createdAt",
        "created_date",
        "createdDate",
        "date",
        "date_modify",
        "quotation_send_date",
        "quotationSendDate",
    ):
        if key in row:
            parsed = parse_project_row_value(row.get(key))
            if parsed:
                return parsed
    return None


def row_is_within_chatbot_project_scope(row: dict) -> bool:
    """No row-level date cutoff in chatbot (all rows from the API are allowed)."""
    return True


CHATBOT_PROJECT_TABLE_FULL_LIST_NOTE_EN = (
    "For more rows, open the Project module in QuotePlan software — to view the search project page for more results."
)

CHATBOT_PROJECT_TABLE_FULL_LIST_NOTE_HI = (
    "और रिकॉर्ड के लिए QuotePlan सॉफ़्टवेयर में Project मॉड्यूल खोलें — खोज प्रोजेक्ट पृष्ठ पर और अधिक परिणाम देखें।"
)

# Legacy name: used by rag / graphs; content updated to the Project module pointer (not Jan 2025).
CHATBOT_DATA_SCOPE_NOTE_EN = CHATBOT_PROJECT_TABLE_FULL_LIST_NOTE_EN
CHATBOT_DATA_SCOPE_NOTE_HI = CHATBOT_PROJECT_TABLE_FULL_LIST_NOTE_HI
