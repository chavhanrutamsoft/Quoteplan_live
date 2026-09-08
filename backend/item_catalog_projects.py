"""Projects (and BOM pricing) where a catalog item appears — QuotePlan Project API.

``POST .../Project/projectsByItemCatalogNo`` with a **root JSON array** body, e.g.
``["EB27B04S"]`` or ``["EB27B04S", "EB25B12"]`` (``Content-Type: application/json``,
Bearer + Username + Key).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest
from fastapi import HTTPException

from backend.create_project import (
    _api_key,
    _build_qp_url,
    _error_detail,
    _get_quoteplan_auth,
    _instance_name,
    _username,
    require_quoteplan_permission_rest,
)
from backend.quoteplan_permissions import PERM_VIEW_PROJECT

logger = logging.getLogger(__name__)

# QuotePlan-style project numbers (avoid treating them as catalog numbers).
_PROJECT_NUMBER_LIKE_RE = re.compile(r"\b[A-Za-z]{1,12}-\d{4,}-\d{3,}\b")

_MAX_ROWS_RETURNED = 500
# Chatbot table: same cap as project_list / PO tables (10 visible + Load more → 20 max).
_CHATBOT_TABLE_MAX_ROWS = 20
_INITIAL_DISPLAY_LIMIT = 10
_LOAD_MORE_STEP = 10

_LIST_KEYS = (
    # QuotePlan live shape: { "projects": [ { "project_no", "project_name", ... } ] }
    "projects",
    "projectDetails",
    "project_listing",
    "projectListing",
    "data",
    "rows",
    "result",
    "records",
    "items",
    "list",
    "projectsByItemCatalogNo",
    "project_by_item",
)

_PROJECT_NO_KEYS = (
    "project_no",
    "projectNo",
    "project_number",
    "projectNumber",
    "projectNo.",
)
_NAME_KEYS = ("name", "project_name", "projectName", "project_title", "projectTitle")
_CUSTOMER_KEYS = (
    "customer_name",
    "customerName",
    "customer",
    "client_name",
    "clientName",
)
_QUOTATION_KEYS = (
    "quotation_no",
    "quotationNo",
    "quotation_number",
    "quotationNumber",
    "quote_no",
    "quoteNo",
)
_DATE_KEYS = (
    "date_created",
    "dateCreated",
    "created_at",
    "createdAt",
    "quotation_date",
    "quotationDate",
    "quotation_send_date",
    "quotationSendDate",
    "date",
    "project_date",
    "projectDate",
)
_BOM_NET_QTY_KEYS = (
    "bom_net_qty",
    "bomNetQty",
    "net_quantity",
    "netQuantity",
    "net_qty",
    "netQty",
    "quantity",
    "qty",
    "bom_quantity",
    "bomQuantity",
)
_BOM_DISC_PRICE_KEYS = (
    "bom_disc_price",
    "bomDiscPrice",
    "disc_price",
    "discPrice",
    "discount_price",
    "discountPrice",
    "bom_discount_price",
    "discounted_price",
    "discountedPrice",
)


def _first_str(row: dict[str, Any], keys: tuple[str, ...]) -> str:
    for k in keys:
        v = row.get(k)
        if v is None:
            continue
        s = str(v).strip()
        if s:
            return s
    return ""


_RESPONSE_META_KEYS = frozenset({
    "status",
    "code",
    "message",
    "detail",
    "error",
    "success",
    "totalrecords",
    "totalpages",
    "currentpage",
    "displayrecords",
    "timestamp",
})


def _flatten_catalog_keyed_dict(block: dict[str, Any]) -> list[dict[str, Any]]:
    """QuotePlan may return ``{\"CAT1\": [rows], \"CAT2\": [rows]}`` instead of a flat list."""
    rows: list[dict[str, Any]] = []
    for key, val in block.items():
        key_s = str(key or "").strip()
        if not key_s or key_s.lower() in _RESPONSE_META_KEYS:
            continue
        if isinstance(val, list):
            for item in val:
                if not isinstance(item, dict):
                    continue
                merged = dict(item)
                if not _first_str(merged, _CATALOG_NO_ROW_KEYS):
                    merged["catalog_no"] = key_s
                rows.append(merged)
            continue
        if isinstance(val, dict):
            inner = _extract_row_list(val)
            if inner:
                if not any(_first_str(r, _CATALOG_NO_ROW_KEYS) for r in inner):
                    for r in inner:
                        r.setdefault("catalog_no", key_s)
                rows.extend(inner)
    return rows


def _extract_row_list(payload: dict[str, Any] | list[Any]) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if not isinstance(payload, dict):
        return []
    for key in _LIST_KEYS:
        block = payload.get(key)
        if isinstance(block, list):
            rows = [x for x in block if isinstance(x, dict)]
            if rows:
                return rows
            continue
        if isinstance(block, dict):
            catalog_rows = _flatten_catalog_keyed_dict(block)
            if catalog_rows:
                return catalog_rows
            inner = _extract_row_list(block)
            if inner:
                return inner
    catalog_rows = _flatten_catalog_keyed_dict(payload)
    if catalog_rows:
        return catalog_rows
    return []


_CATALOG_NO_ROW_KEYS = ("catalog_no", "catalogNo", "catalog_number", "catalogNumber")


def _normalize_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "catalog_no": _first_str(row, _CATALOG_NO_ROW_KEYS),
        "project_no": _first_str(row, _PROJECT_NO_KEYS),
        "name": _first_str(row, _NAME_KEYS),
        "customer_name": _first_str(row, _CUSTOMER_KEYS),
        "quotation_number": _first_str(row, _QUOTATION_KEYS),
        "date_created": _first_str(row, _DATE_KEYS),
        "bom_net_qty": _first_str(row, _BOM_NET_QTY_KEYS),
        "bom_disc_price": _first_str(row, _BOM_DISC_PRICE_KEYS),
    }


_ISO_DATE_LIKE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Catalog numbers may use hyphens and slashes (e.g. L9-1/1/D).
_CATALOG_CODE_CHARS = r"A-Za-z0-9_.\/-"
_CATALOG_CODE_BODY = rf"[{_CATALOG_CODE_CHARS}]"
_CATALOG_SEGMENT_RE = rf"(?:[\/-]{_CATALOG_CODE_BODY}+)"
_CATALOG_TOKEN_BOUNDED_RE = re.compile(
    rf"\b[A-Za-z0-9]{_CATALOG_CODE_BODY}*{_CATALOG_SEGMENT_RE}+\b"
)
_CATALOG_PLAIN_FULLMATCH_RE = re.compile(
    rf"(?=[{_CATALOG_CODE_CHARS}]*\d)[A-Za-z0-9]{_CATALOG_CODE_BODY}{{2,48}}"
)


def _normalize_catalog_list_part(part: str) -> str:
    """Strip quotes and trailing phrasing like ``are used`` from a list segment."""
    part = (part or "").strip().strip("'\"")
    part = re.sub(r"(?i)\s+(?:are|is|were|was)\s+used\s*$", "", part).strip()
    part = re.sub(r"(?i)(?:used|use)$", "", part).strip()
    return part


# BOM UI type labels / feature phrases — not real catalog item codes.
_BOM_FEATURE_TYPE_TOKEN_RE = re.compile(
    r"^(?:spreadsheet|folder|tree|classic|legacy|excel)(?:[\s_-]?type)?$",
    re.IGNORECASE,
)


def _is_bom_feature_type_token(tok: str) -> bool:
    """True for phrases like Spreadsheet-type / Folder-type (not catalog numbers)."""
    t = re.sub(r"[\s_]+", "-", (tok or "").strip()).strip("-")
    if not t:
        return False
    if _BOM_FEATURE_TYPE_TOKEN_RE.fullmatch(t):
        return True
    # Hyphenated letter-only tokens with no digits are almost never catalog codes.
    if "-" in t and t.replace("-", "").isalpha() and not re.search(r"\d", t):
        return True
    return False


def _hyphenated_catalog_candidates(message: str) -> list[str]:
    text = message or ""
    # Hyphen/slash-separated catalog tokens (not project-no pattern).
    candidates: list[str] = []
    for m in _CATALOG_TOKEN_BOUNDED_RE.finditer(text):
        tok = m.group(0).strip()
        if not tok or _PROJECT_NUMBER_LIKE_RE.fullmatch(tok):
            continue
        if _ISO_DATE_LIKE_RE.match(tok):
            continue
        if _is_bom_feature_type_token(tok):
            continue
        # Real catalog codes almost always include a digit (reject Spreadsheet-type).
        if not re.search(r"\d", tok):
            continue
        if tok not in candidates:
            candidates.append(tok)
    return candidates


def parse_catalog_nos_from_message(message: str) -> list[str]:
    """Return one or more catalog / part numbers in user order (deduped, case-insensitive)."""
    raw = (message or "").strip()
    if not raw:
        return []
    out: list[str] = []
    seen: set[str] = set()

    def push(tok: str) -> None:
        t = (tok or "").strip()
        if not t:
            return
        k = t.lower()
        if k in seen:
            return
        if _PROJECT_NUMBER_LIKE_RE.fullmatch(t) or _ISO_DATE_LIKE_RE.match(t):
            return
        seen.add(k)
        out.append(t)

    def _push_from_json_array_string(fragment: str) -> bool:
        frag = (fragment or "").strip()
        if not frag.startswith("[") or not frag.endswith("]"):
            return False
        try:
            arr = json.loads(frag)
        except json.JSONDecodeError:
            return False
        if not isinstance(arr, list) or not arr:
            return False
        cleaned: list[str] = []
        for x in arr:
            if not isinstance(x, (str, int, float)):
                return False
            code = str(x).strip()
            if not code or not re.fullmatch(
                rf"[A-Za-z0-9]{_CATALOG_CODE_BODY}{{1,80}}", code
            ):
                return False
            if _PROJECT_NUMBER_LIKE_RE.fullmatch(code) or _ISO_DATE_LIKE_RE.match(code):
                return False
            cleaned.append(code)
        for c in cleaned:
            push(c)
        return bool(out)

    # Whole message or pasted body: ["EB27B04S", "EB25B12"]
    if _push_from_json_array_string(raw):
        return out
    for mja in re.finditer(r"\[\s*\"[^\"]+\"\s*(?:,\s*\"[^\"]+\"\s*)*\]", raw):
        if _push_from_json_array_string(mja.group(0)) and out:
            return out

    for mm in re.finditer(
        rf"catalog(?:ue)?_no\s*=\s*([{_CATALOG_CODE_CHARS}]+)", raw, flags=re.IGNORECASE
    ):
        push(mm.group(1))

    # L9-1/1/D item used in which project — code before "item"
    m_code_before_item = re.search(
        rf"\b({_CATALOG_PLAIN_FULLMATCH_RE.pattern})\s+items?\s+"
        r"(?:used\s+in|used\s+on|used\s+for|use\s+in)\b",
        raw,
        flags=re.IGNORECASE,
    )
    if m_code_before_item:
        push(m_code_before_item.group(1))
        return out

    # "catalog item/no …" multi-code list (e.g. "catalog items A, B" or "catalog no X, Y are used")
    m_catalog_list = re.search(
        r"\bcatalog(?:ue)?\s+(?:items?|no|number|#)\s+(.+)$",
        raw,
        flags=re.IGNORECASE,
    )
    if m_catalog_list:
        chunk = m_catalog_list.group(1).strip().strip(":").strip()
        _cat_split = re.compile(
            r"\s*[,，;]\s*|\s*[\u2013\u2014]\s*|\s+\band\s+\s*|\s+\baur\s+\s*",
            flags=re.IGNORECASE,
        )
        for part in _cat_split.split(chunk):
            part = _normalize_catalog_list_part(part)
            if not part:
                continue
            for c in _hyphenated_catalog_candidates(part):
                push(c)
            if _CATALOG_PLAIN_FULLMATCH_RE.fullmatch(part):
                push(part)
        if out:
            return out

    # item EB27B04S, EB25B12 used in which project(s)
    m_item_used = re.search(
        r"\bitems?\b\s+(.+?)\s*(?:used\s+in|used\s+on|used\s+for|use\s+in)\b",
        raw,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m_item_used:
        chunk = m_item_used.group(1).strip().strip(":").strip()
        _cat_split = re.compile(
            r"\s*[,，;]\s*|\s*[\u2013\u2014]\s*|\s+\band\s+\s*|\s+\baur\s+\s*",
            flags=re.IGNORECASE,
        )
        for part in _cat_split.split(chunk):
            part = _normalize_catalog_list_part(part)
            if not part:
                continue
            for c in _hyphenated_catalog_candidates(part):
                push(c)
            # Plain codes like EB27B04S (no hyphen) should be accepted too.
            if _CATALOG_PLAIN_FULLMATCH_RE.fullmatch(part):
                push(part)
        if out:
            return out

    # "Catalog 22-HIM-B1 , SF1V-6-07L ke liye ..." — list before ke liye / for
    m_pre = re.search(
        r"\bcatalog(?:ue)?s?\b\s*(?:item|items|no|number|#)?\s*[:\.]?\s*(.+?)\s+(?:ke\s+liye|ke\s+lye|keliye|for)\b",
        raw,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m_pre:
        chunk = m_pre.group(1).strip().strip(":").strip()
        # Comma / semicolon / en dash / em dash / and / aur — NOT ASCII hyphen (part numbers use -).
        _cat_split = re.compile(
            r"\s*[,，;]\s*|\s*[\u2013\u2014]\s*|\s+\band\s+\s*|\s+\baur\s+\s*",
            flags=re.IGNORECASE,
        )
        for part in _cat_split.split(chunk):
            part = _normalize_catalog_list_part(part)
            if not part:
                continue
            for c in _hyphenated_catalog_candidates(part):
                push(c)
            if _CATALOG_PLAIN_FULLMATCH_RE.fullmatch(part):
                push(part)

    for c in _hyphenated_catalog_candidates(raw):
        push(c)

    if out:
        return out

    _seg_cap = rf"([A-Za-z0-9]{_CATALOG_CODE_BODY}*{_CATALOG_SEGMENT_RE}+)"
    for pattern in (
        rf"catalog(?:ue)?\s*(?:no|number|#)\s*[:=]\s*[\"']?([{_CATALOG_CODE_CHARS}]+)",
        rf"item\s*code\s*[:=]\s*[\"']?([{_CATALOG_CODE_CHARS}]+)",
        rf"catalog\s*[:=]\s*[\"']?([{_CATALOG_CODE_CHARS}]+)",
        rf"\bitem\s+{_seg_cap}\b",
        rf"\bitem\s+({_CATALOG_PLAIN_FULLMATCH_RE.pattern})\b",
        rf"\b(?:part|sku|material)\s*(?:no|number|#|code)?\s*[:=]?\s*[\"']?{_seg_cap}\b",
        rf"\bfor\s+(?:the\s+)?(?:catalog|item|part)\s+{_seg_cap}\b",
        rf"#\s*{_seg_cap}\b",
        rf"कैटलॉग\s*(?:नंबर|नं|नो)?\s*[:=]?\s*{_seg_cap}\b",
        rf"(?:आइटम)\s*(?:कोड|code)\s*[:=]?\s*{_seg_cap}\b",
    ):
        m2 = re.search(pattern, raw, flags=re.IGNORECASE)
        if m2:
            push(m2.group(1).strip())

    m3 = re.search(
        rf'["\']([A-Za-z0-9]+{_CATALOG_SEGMENT_RE}+)["\']', raw
    )
    if m3:
        push(m3.group(1).strip())

    return out


def parse_catalog_no_from_message(message: str) -> str | None:
    """First catalog token only (compat for callers that expect a single string)."""
    xs = parse_catalog_nos_from_message(message)
    return xs[0] if xs else None


# Plain substring cues (English + Hinglish + common Hindi words in Latin script).
_ITEM_CATALOG_SUBSTRING_CUES: tuple[str, ...] = (
    "catalog",
    "catalogue",
    "item code",
    "part no",
    "part number",
    "sku",
    "material",
    "bill of material",
    "disc price",
    "discount price",
    "discounted",
    "net qty",
    "bom qty",
    "which project",
    "which projects",
    "what project",
    "what projects",
    "how many project",
    "list project",
    "list projects",
    "show project",
    "show projects",
    "find project",
    "find projects",
    "search project",
    "all project",
    "all projects",
    "project list",
    "projects for",
    "projects using",
    "projects with",
    "project using",
    "project with",
    "where used",
    "where is it used",
    "where is this used",
    "used in",
    "used on",
    "use in",
    "uses in",
    "using in",
    "usage in",
    "usage of",
    "item use",
    "item used",
    "item usage",
    "kis project",
    "kis project me",
    "kis project mein",
    "kaun se project",
    "kaunse project",
    "konse project",
    "kitne project",
    "kitna project",
    "kahan use",
    "kahan use hua",
    "kahan use hue",
    "kahan lag",
    "kahan lag raha",
    "kahan lag rahi",
    "kahan lagaya",
    "kahan use ho",
    "project me use",
    "projects me use",
    "project me kaun",
    "bom me",
    "bom discount",
    "dikhao project",
    "batao project",
    "catalog no",
    "catalog number",
    "item ke",
    "item ka",
    "item ki",
    "mujhe project",
    "project batao",
    "project dikhao",
)

# Extra intent when a hyphenated code is present (avoid matching on unrelated chats).
_ITEM_CATALOG_INTENT_REGEX: tuple[re.Pattern[str], ...] = (
    # English: question + projects + (item|use|bom|catalog|where|which)
    re.compile(
        r"\b(which|what|where|how\s+many|list|show|display|find|search|lookup|tell|give)\b.*\bprojects?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bprojects?\b.*\b(which|what|where|use|using|used|for|with|contain|have|include)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(where|which)\b.*\b(item|part|catalog|bom|sku|material)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(item|part|catalog|sku)\b.*\b(projects?|quotation|quote|bom|price|qty|quantity)\b",
        re.IGNORECASE,
    ),
    # Hindi / Hinglish (Latin script)
    re.compile(
        r"\b(project|projects)\b.*\b(me|mein|par|ke|ka|ki|use|lag|lagaa|dikhao|batao|kitne|kaun|kis)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(me|mein)\b.*\b(project|projects)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(dikhao|batao|bataye|batado|bhejo|list)\b.*\b(project|projects|item|catalog)\b",
        re.IGNORECASE,
    ),
)


def _has_item_catalog_intent_cues(message: str) -> bool:
    q = (message or "").lower()
    if not q.strip():
        return False
    if any(c in q for c in _ITEM_CATALOG_SUBSTRING_CUES):
        return True
    if re.search(r"\bbom\b", q):
        return True
    for rx in _ITEM_CATALOG_INTENT_REGEX:
        if rx.search(message or ""):
            return True
    return False


def _looks_like_project_reference_lookup_query(message: str) -> bool:
    """Detect explicit project-number lookups to avoid item-catalog misrouting."""
    q = (message or "").lower()
    if not q.strip():
        return False
    has_project_ref_label = bool(re.search(r"\bproject\s*(?:no|number|#|id)\b", q))
    if not has_project_ref_label:
        return False
    # If the user clearly asks by project number and does not mention item/catalog/BOM,
    # route to project lookup instead of projectsByItemCatalogNo.
    has_item_context = bool(re.search(r"\b(catalog|catalogue|item|part|sku|material|bom)\b", q))
    if not has_item_context:
        return True
    # "show/find ... by project no ..." should still be treated as project lookup.
    return bool(
        re.search(r"\bby\s+project\s*(?:no|number|#|id)\b", q)
        and re.search(r"\b(show|display|find|search|lookup|open|detail|details|dikhao|dikhaiye|batao)\b", q)
    )


def _looks_like_item_catalog_usage_query(message: str) -> bool:
    if _looks_like_project_reference_lookup_query(message):
        return False
    low = (message or "").lower()
    # Documentation/video asks like "Replace As-Sold BOM with Current BOM"
    # contain BOM terms but do not refer to a real catalog/item code.
    if re.search(r"\breplace\b", low) and re.search(r"\b(as[\s-]*sold|current)\b", low) and re.search(r"\bbom\b", low):
        return False
    # How-to / where-to enter notes/columns in Spreadsheet BOM for MM → RAG docs, not catalog API.
    try:
        from backend.project_list import _looks_like_documentation_question

        if _looks_like_documentation_question(message):
            return False
    except Exception:
        pass
    if re.search(r"\b(notes?|comments?)\b", low) and re.search(
        r"\b(bom|mm|material\s+management|spreadsheet|column)\b",
        low,
    ):
        return False
    cats = parse_catalog_nos_from_message(message)
    if not cats:
        return False
    if _has_item_catalog_intent_cues(message):
        return True
    # Strong signal: explicit catalog / item code label matched in parse path
    if re.search(r"catalog(?:ue)?\s*(?:no|number|#)\s*[:=]", low):
        return True
    if re.search(r"item\s*code\s*[:=]", low):
        return True
    if (
        re.search(
            rf"\bitem\s+[a-z0-9][a-z0-9_.\/-]*{_CATALOG_SEGMENT_RE}+\b", low
        )
        or re.search(
            rf"\bitem\s+{_CATALOG_PLAIN_FULLMATCH_RE.pattern}\b", low
        )
        or re.search(
            rf"\b{_CATALOG_PLAIN_FULLMATCH_RE.pattern}\s+item\s+", low
        )
    ) and re.search(
        r"\b(projects?|bom|catalog|price|disc|qty|quantity|quotation|quote)\b", low
    ):
        return True
    if "catalog_no=" in low:
        return True
    # Code present + clear “lookup” verbs (short questions)
    if re.search(
        r"\b(show|list|find|search|lookup|dikhao|batao|bataye|dekh|dikha)\b",
        low,
    ) and re.search(r"\b(projects?|bom)\b", low):
        return True
    return False


def _dedupe_raw_project_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge rows from multiple GETs: same catalog + project + quotation + date appears once."""
    seen: set[tuple[str, str, str, str]] = set()
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        key = (
            str(r.get("catalog_no") or r.get("catalogNo") or "").strip().lower(),
            str(r.get("project_no") or r.get("projectNo") or "").strip().lower(),
            str(
                r.get("quotation_number")
                or r.get("quotationNo")
                or r.get("quotation_no")
                or ""
            ).strip().lower(),
            str(r.get("date") or r.get("date_created") or r.get("dateCreated") or "").strip().lower(),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def _catalog_lookup_variants(catalog_no: str) -> list[str]:
    """Return alternate catalog tokens to try when the first lookup is empty."""
    s = (catalog_no or "").strip()
    if not s:
        return []
    variants = [s]
    # KLDR020.TXP -> KLDR020 (drawing/file suffix on BOM catalog numbers).
    m = re.match(r"^(.+?)\.([A-Za-z]{2,5})$", s)
    if m:
        base = m.group(1).strip()
        if base and base.lower() not in {v.lower() for v in variants}:
            variants.append(base)
    return variants


def _quoteplan_message_indicates_no_records(message: str) -> bool:
    msg = str(message or "").strip().lower()
    if not msg:
        return False
    return "no records" in msg or "record not found" in msg or "no record found" in msg


def _empty_catalog_no_records_answer(catalog_display: str) -> str:
    return (
        f"I could not find any projects using catalog item **{catalog_display}**. "
        "This usually means the item is not on any project BOM you can access, "
        "or the catalog number may be incorrect. Please verify the catalog number and try again."
    )


def _decode_projects_response_json(raw_body: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    try:
        qp_resp: dict[str, Any] | list[Any] = json.loads(raw_body) if raw_body else {}
    except json.JSONDecodeError:
        raise HTTPException(status_code=502, detail=_error_detail("QuotePlan returned invalid JSON"))
    if isinstance(qp_resp, list):
        return [x for x in qp_resp if isinstance(x, dict)], {}
    status = str(qp_resp.get("status") or "").lower()
    code = str(qp_resp.get("code") or "")
    if status != "success" or code not in ("200", "201"):
        msg = str(qp_resp.get("message") or qp_resp.get("detail") or "Request failed")
        if _quoteplan_message_indicates_no_records(msg):
            return [], qp_resp if isinstance(qp_resp, dict) else {}
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan error: {msg}"))
    return _extract_row_list(qp_resp), qp_resp


def _fetch_projects_catalog_post(
    catalog_nos: list[str],
    instance_name: str,
    token: str,
    username_header: str,
    api_key_header: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    url = _build_qp_url(instance_name, "/Project/projectsByItemCatalogNo")
    if "?" in url:
        url = url.split("?", 1)[0]
    body_bytes = json.dumps(catalog_nos).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + token,
        "Username": username_header,
        "Key": api_key_header,
        "Accept": "application/json",
        "Api-Call": "Via_Chatbot",
    }
    req = urlrequest.Request(
        url,
        data=body_bytes,
        method="POST",
        headers=headers,
    )
    logger.info("[item_catalog_projects] POST %s body=%s", url, body_bytes.decode("utf-8", errors="ignore"))
    try:
        with urlrequest.urlopen(req, timeout=60) as resp:
            raw_body = resp.read().decode("utf-8")
    except urlerror.HTTPError as e:
        detail = e.read().decode("utf-8", errors="ignore") or str(e)
        logger.warning(
            "[item_catalog_projects] POST HTTPError status=%s body=%s",
            getattr(e, "code", "?"),
            (detail or "")[:500],
        )
        if _quoteplan_message_indicates_no_records(detail):
            logger.info(
                "[item_catalog_projects] POST HTTPError status=%s treated as empty (no records)",
                getattr(e, "code", "?"),
            )
            return [], {}
        rows_from_error, meta_from_error = _decode_projects_response_json(detail or "")
        if rows_from_error or str((meta_from_error or {}).get("status") or "").lower() == "success":
            logger.info(
                "[item_catalog_projects] POST recovered from HTTPError status=%s using success payload",
                getattr(e, "code", "?"),
            )
            return rows_from_error, meta_from_error
        if _quoteplan_message_indicates_no_records(
            str((meta_from_error or {}).get("message") or (meta_from_error or {}).get("detail") or detail)
        ):
            return [], meta_from_error if isinstance(meta_from_error, dict) else {}
        raise HTTPException(
            status_code=502,
            detail=_error_detail(f"QuotePlan projectsByItemCatalogNo failed: {detail}"),
        ) from e
    except Exception as e:
        logger.warning("[item_catalog_projects] POST error: %s", e)
        raise HTTPException(
            status_code=502,
            detail=_error_detail(f"QuotePlan projectsByItemCatalogNo error: {e}"),
        ) from e
    logger.info("[item_catalog_projects] POST response (first 500 chars): %s", (raw_body or "")[:500])
    return _decode_projects_response_json(raw_body)


def fetch_projects_by_item_catalog_no(
    catalog_no: str | list[str],
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Call QuotePlan; return (normalized rows, total for summary).

    POST with JSON body root array, e.g. ``["CAT1"]`` or ``["CAT1", "CAT2"]``.
    """
    if isinstance(catalog_no, str):
        clean = [catalog_no.strip()] if (catalog_no or "").strip() else []
    else:
        clean = []
        seen_l: set[str] = set()
        for c in catalog_no:
            s = (str(c) if c is not None else "").strip()
            if not s:
                continue
            low = s.lower()
            if low in seen_l:
                continue
            seen_l.add(low)
            clean.append(s)
    if not clean:
        raise HTTPException(status_code=400, detail=_error_detail("catalog_no is required"))

    instance_name = _instance_name(domain_chatbot)
    if not instance_name:
        raise HTTPException(status_code=400, detail=_error_detail("Missing QuotePlan instance name (domain_chatbot)."))

    username_header = _username(username_chatbot)
    api_key_header = _api_key(api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)
    require_quoteplan_permission_rest(auth.permissions, PERM_VIEW_PROJECT)
    token = auth.token

    rows_raw, last_meta = _fetch_projects_catalog_post(
        clean, instance_name, token, username_header, api_key_header
    )

    if not rows_raw and len(clean) == 1:
        original = clean[0]
        for alt in _catalog_lookup_variants(original)[1:]:
            alt_rows, alt_meta = _fetch_projects_catalog_post(
                [alt], instance_name, token, username_header, api_key_header
            )
            if alt_rows:
                rows_raw = alt_rows
                last_meta = alt_meta
                logger.info(
                    "[item_catalog_projects] catalog %r empty; %r returned %s row(s)",
                    original,
                    alt,
                    len(alt_rows),
                )
                break

    normalized = [_normalize_row(r) for r in rows_raw]
    total_raw = len(normalized)
    if isinstance(last_meta, dict):
        tr_api = last_meta.get("totalRecords")
        if isinstance(tr_api, int) and tr_api >= 0 and len(clean) == 1:
            total_raw = max(total_raw, tr_api)
    truncated = total_raw > _MAX_ROWS_RETURNED
    if truncated:
        normalized = normalized[:_MAX_ROWS_RETURNED]
    return normalized, total_raw


def get_item_catalog_projects_answer_from_query(
    message: str,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
) -> dict[str, Any] | None:
    """If message asks for catalog-item usage across projects, fetch and return chat payload."""
    if not _looks_like_item_catalog_usage_query(message):
        return None
    cats = parse_catalog_nos_from_message(message)
    logger.info(
        "[item_catalog_projects] message=%r → parsed catalogs=%s",
        (message or "")[:200],
        cats,
    )
    if not cats:
        return None

    try:
        rows, total_raw = fetch_projects_by_item_catalog_no(
            cats,
            domain_chatbot=domain_chatbot,
            username_chatbot=username_chatbot,
            api_key_chatbot=api_key_chatbot,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("item catalog projects fetch failed")
        raise HTTPException(status_code=502, detail=_error_detail(str(e))) from e

    fetched_count = len(rows)
    ui_table_cap = _CHATBOT_TABLE_MAX_ROWS
    table_ui_capped = fetched_count > ui_table_cap or total_raw > ui_table_cap
    catalog_display = cats[0] if len(cats) == 1 else ", ".join(cats)
    payload: dict[str, Any] = {
        "catalog_no": catalog_display,
        "catalog_nos": cats,
        # Keep every fetched row so CSV export matches API results; UI still caps visible rows.
        "rows": rows,
        "totalRecords": total_raw,
        "displayRecords": fetched_count,
        "truncated": table_ui_capped,
        "initial_display_limit": _INITIAL_DISPLAY_LIMIT,
        "load_more_step": _LOAD_MORE_STEP,
        "ui_table_max_rows": ui_table_cap,
    }

    if not rows:
        answer = _empty_catalog_no_records_answer(catalog_display)
    else:
        visible = min(_INITIAL_DISPLAY_LIMIT, min(ui_table_cap, fetched_count))
        if table_ui_capped:
            suffix = (
                f" Found {total_raw} row(s). Table shows up to {ui_table_cap};"
                f" Export CSV includes all {fetched_count} row(s)."
            )
        else:
            suffix = f" ({fetched_count} row(s))."
        answer = (
            f"Projects using catalog item(s) **{catalog_display}** "
            f"(BOM net qty and discount price per project).{suffix}"
        )

    return {"answer": answer, "item_catalog_projects": payload}
