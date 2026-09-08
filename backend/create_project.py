"""Create Project: QuotePlan API integration (Auth + Project/create).

All create-project related logic lives here. main.py only imports and registers the route.
"""

import json
import logging
import os
import random
import re
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlparse
from urllib.parse import urlencode
from fastapi import HTTPException
from pydantic import BaseModel
from backend.config import get_quoteplan_origin_urls, get_settings
from backend.project_scope import PROJECT_LIST_HISTORY_START_ISO
from backend.quoteplan_permissions import (
    PERM_CREATE_PROJECT,
    PERM_VIEW_CUSTOMER_SPA,
    PERM_VIEW_PROJECT,
    PERMISSION_DENIED_USER_MESSAGE,
)

logger = logging.getLogger(__name__)

# Remember which QuotePlan origin last succeeded Auth (primary may 5xx; FALLBACK_URLS apply).
_WORKING_QP_ORIGIN: dict[str, object] = {"url": "", "at": 0.0}
_WORKING_QP_ORIGIN_TTL_SECONDS = 120.0

# QuotePlan chatbot-generated style: AI-timestamp-suffix (see project_list.py).
_CHATBOT_PROJECT_NO_RE = re.compile(r"^([A-Za-z]{1,12})-(\d+)-(\d+)$")


def generate_chatbot_project_no(previous: str | None = None) -> str:
    """Return the next chatbot project number (AI- prefix, incremented suffix from previous)."""
    prefix = "AI"
    ts = int(time.time())
    suffix = random.randint(1000, 9999)
    prev = (previous or "").strip()
    m = _CHATBOT_PROJECT_NO_RE.match(prev)
    if m and m.group(1).upper() == prefix:
        try:
            last_suffix = int(m.group(3))
            suffix = last_suffix + 1
            if suffix > 9999:
                suffix = 1000
            elif suffix < 1000:
                suffix = 1000
        except ValueError:
            pass
    return f"{prefix}-{ts}-{suffix}"


# QuotePlan API configuration (Auth + Project/create + copyAndCreate)
_settings = get_settings()


def _read_qp_backend_defaults_from_chatbot_view() -> dict[str, str]:
    """Parse ServerUI/chatbot_view.php for // QP_BACKEND_DEFAULTS key=value ...

    This mirrors the same logical defaults as the PHP hidden inputs (#domain_chatbot, #username_chatbot,
    #api_key_chatbot): instance folder name, service username, and *names* of env vars for secrets.
    Live per-request values from PHP are not visible to Python; set the matching env vars on this host.
    """
    try:
        root = Path(__file__).resolve().parents[1]
        php_path = root / "ServerUI" / "chatbot_view.php"
        raw = php_path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return {}
    m = re.search(r"^\s*//\s*QP_BACKEND_DEFAULTS\s+(.+)$", raw, flags=re.MULTILINE)
    if not m:
        return {}
    tail = (m.group(1) or "").strip()
    out: dict[str, str] = {}
    for key, val in re.findall(r"(\w+)=([^\s]+)", tail):
        v = val.strip().strip('"').strip("'")
        if v:
            out[key] = v
    return out


def _read_chatbot_script_vars() -> tuple[str | None, str | None]:
    """Best-effort: read instance/user from ServerUI/chatbot-script.js.
    We primarily look for explicit assignments like:
      window.QUOTEPLAN_DOMAIN_CHATBOT = "usa_test"
      window.QUOTEPLAN_USERNAME_CHATBOT = "quoteplan_admin"
    """
    try:
        root = Path(__file__).resolve().parents[1]
        js_path = root / "ServerUI" / "chatbot-script.js"
        raw = js_path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return (None, None)

    def _extract_window_string(var_name: str) -> str | None:
        m = re.search(
            rf"""{re.escape(var_name)}\s*=\s*(['"])(?P<val>[^'"]+)\1""",
            raw,
            flags=re.IGNORECASE,
        )
        if not m:
            return None
        val = str(m.group("val") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]+", val or ""):
            return None
        return val or None

    domain = _extract_window_string("window.QUOTEPLAN_DOMAIN_CHATBOT") or _extract_window_string("QUOTEPLAN_DOMAIN_CHATBOT")
    API_KEY = _extract_window_string("window.QUOTEPLAN_API_KEY_CHATBOT") or _extract_window_string("QUOTEPLAN_API_KEY_CHATBOT")
    return (domain, API_KEY)


_domain_chatbot, _API_KEY_from_script = _read_chatbot_script_vars()
_qp_embed = _read_qp_backend_defaults_from_chatbot_view()

Username = (_qp_embed.get("username") or getattr(_settings, "quoteplan_username", "") or "").strip()

_api_key_env = (_qp_embed.get("api_key_env") or "").strip()
API_KEY = (
    (os.environ.get(_api_key_env, "").strip() if _api_key_env else "")
    or (getattr(_settings, "quoteplan_api_key", "") or "").strip()
    or (_API_KEY_from_script or "")
)


def _sanitize_instance_name(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    if re.fullmatch(r"[A-Za-z0-9_-]+", raw):
        return raw
   
    try:
        parsed = urlparse(raw)
        path = (parsed.path or "").strip("/")
        if path:
            candidate = path.split("/")[0].strip()
            if re.fullmatch(r"[A-Za-z0-9_-]+", candidate):
                return candidate
    except Exception:
        pass
    return ""


def _instance_name(instance_hint: str | None = None) -> str:
    # No fallback: always require instance/domain from request context.
    return _sanitize_instance_name(instance_hint)


def _set_working_qp_origin(origin: str) -> None:
    origin = (origin or "").strip().rstrip("/")
    if not origin:
        return
    _WORKING_QP_ORIGIN["url"] = origin
    _WORKING_QP_ORIGIN["at"] = time.time()


def _quoteplan_base_url() -> str:
    """QuotePlan public origin (primary, recent working origin, or first configured)."""
    origins = get_quoteplan_origin_urls()
    try:
        at = float(_WORKING_QP_ORIGIN.get("at") or 0.0)
        cached = str(_WORKING_QP_ORIGIN.get("url") or "").strip().rstrip("/")
        if cached and cached in origins and (time.time() - at) <= _WORKING_QP_ORIGIN_TTL_SECONDS:
            return cached
    except Exception:
        pass
    return origins[0] if origins else "https://quoteplan.net"


def _build_qp_url(instance_name: str, endpoint: str, origin: str | None = None) -> str:
    base_origin = (origin or "").strip().rstrip("/") or _quoteplan_base_url()
    base = f"{base_origin}/{instance_name}/qp_api"
    endpoint_clean = endpoint if endpoint.startswith("/") else f"/{endpoint}"
    return f"{base}{endpoint_clean}"


def _username(username_hint: str | None = None) -> str:
    """QuotePlan APIs expect the logged-in user's name in the Username header.

    Prefer username from the chatbot request (PHP/embed); fall back to module default.
    Ignoring the request caused Project/create (and similar) to return Invalid Credentials
    when the env default did not match the user tied to the API key.
    """
    hint = (username_hint or "").strip()
    if hint and hint.lower() not in ("username_chatbot", "guest", "guest-user"):
        return hint
    return (Username or "").strip()


def _api_key(api_key_hint: str | None = None) -> str:
    candidate = (api_key_hint or "").strip()
    if candidate and candidate.lower() != "api_key_chatbot":
        return candidate
    return (API_KEY or "").strip()


def _auth_key_for_token(username_hint: str | None = None, api_key_hint: str | None = None) -> str:
    """Resolve Key header used by QuotePlan Auth endpoint.

    Use only key/API key from request or env for Via_Chatbot auth.
    """
    key_value = _api_key(api_key_hint)
    if key_value:
        return key_value
    return ""



class ProjectCreateRequest(BaseModel):
    """Minimal project payload coming from chatbot create-project form."""
    name: str
    customer_name: str
    project_no: str | None = None
    user_name: str | None = None
    domain_chatbot: str | None = None
    username_chatbot: str | None = None
    api_key_chatbot: str | None = None


class ProjectCreateIntent(BaseModel):
    """Parsed intent from a natural-language create-project command."""
    name: str
    customer_name: str
    user_name: str | None = None


class ProjectCreateResponse(BaseModel):
    success: bool = True
    message: str
    project: ProjectCreateRequest
    project_id: int | None = None


class ProjectCopyCreateRequest(BaseModel):
    """Payload for Copy and Create Project API."""
    copy_from_project_id: int
    name: str
    customer_name: str
    project_no: str | None = None
    quotation_no: str | None = None
    date_modify: str | None = None
    due_date: str | None = None
    date_shipped: str | None = None
    comments: str | None = None
    extra_fields: str | None = None
    status: str | None = None
    project_phase: str | None = None
    phase_completion: str | None = None
    user_id: str | None = None
    quotation_send_date: str | None = None
    contact_person_email: str | None = None
    labor_extra_fields: str | None = None
    barcode: str | None = None
    project_manager: str | None = None
    tax_exempt: str | None = None
    task: str | None = None
    domain_chatbot: str | None = None
    username_chatbot: str | None = None
    api_key_chatbot: str | None = None

class CustomerOption(BaseModel):
    customer_id: str
    name: str
    entity_type: str | None = None


class CustomersResponse(BaseModel):
    success: bool = True
    customers: list[CustomerOption] = []
    total_records: int | None = None


_CUSTOMERS_CACHE_TTL_SECONDS = 300
_CUSTOMERS_CACHE: dict[str, object] = {"at": 0.0, "data": None}


class ProjectOption(BaseModel):
    id: str
    name: str
    customer_name: str | None = None


class ProjectsResponse(BaseModel):
    success: bool = True
    projects: list[ProjectOption] = []
    total_records: int | None = None


_PROJECTS_CACHE_TTL_SECONDS = 300
_PROJECTS_CACHE: dict[str, object] = {"at": 0.0, "data": None}



def _error_detail(message: str) -> str:
    """Return user-safe, action-friendly error text for QuotePlan operations."""
    raw = str(message or "").strip()
    low = raw.lower()
    if not raw:
        return "Something went wrong while processing your request. Please try again."
    if "invalid credentials" in low or "unauthorized" in low or "authentication" in low:
        return (
            "QuotePlan authentication failed. Please verify username/API key/session and try again."
        )
    if "permission" in low or "forbidden" in low:
        return PERMISSION_DENIED_USER_MESSAGE
    if "no records" in low or "record not found" in low:
        return "No records found for the provided filters. Please change filters and try again."
    if "missing quoteplan instance" in low or "domain_chatbot" in low:
        return "QuotePlan instance/domain is missing. Please reload and try again."
    if "invalid json" in low:
        return "QuotePlan returned an invalid response. Please try again shortly."
    if "timeout" in low:
        return "QuotePlan request timed out. Please try again."
    if "date_from cannot be greater than date_to" in low:
        return "From date cannot be greater than To date."
    if "both date_from and date_to are required" in low:
        return "Please provide both From and To dates."
    if "invalid status" in low:
        return "Selected status is invalid. Please choose a valid status and retry."
    if "name and customer_name are required" in low:
        return "Project name and customer are required."
    if "copy_from_project_id is required" in low:
        return "Please select a source project to copy."
    if (get_settings().environment or "").strip().lower() == "production":
        return "Unable to process this request right now. Please try again."
    return raw


_CREATE_PROJECT_HINTS = (
    "create project",
    "make project",
    "new project",
    "project create",
)


def _clean_quoted_value(raw: str | None) -> str:
    value = (raw or "").strip()
    if not value:
        return ""
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        value = value[1:-1].strip()
    return re.sub(r"\s+", " ", value).strip()


def _extract_field_by_labels(message: str, labels: tuple[str, ...]) -> str:
    # Matches patterns like:
    # customer name "ABC"
    # customer name is ABC
    # project name: Solar Phase 1
    label_pattern = "|".join(re.escape(l) for l in labels)
    pattern = rf"(?:{label_pattern})\s*(?::|=|is|ko)?\s*(?P<value>\"[^\"]+\"|'[^']+'|[a-z0-9 _\-/&().]+)"
    m = re.search(pattern, message, flags=re.IGNORECASE)
    if not m:
        return ""
    return _clean_quoted_value(m.group("value"))


def _extract_project_name_from_for_phrase(message: str) -> str:
    # Matches "create project for me <project name>" fallback when explicit "project name" isn't present.
    m = re.search(
        r"create\s+project(?:\s+for\s+me)?\s+(?P<name>[a-z0-9 _\-/&().]+?)(?:\s+for\s+customer|\s+customer\s+name|$)",
        message,
        flags=re.IGNORECASE,
    )
    if not m:
        return ""
    return _clean_quoted_value(m.group("name"))


def parse_create_project_intent_from_query(message: str) -> ProjectCreateIntent | None:
    """Parse natural-language create-project command.

    Requires both customer and project names. Returns None when message doesn't
    look like create-project intent or required fields are missing.
    """
    normalized = re.sub(r"\s+", " ", (message or "").strip().lower())
    if not normalized:
        return None
    if not any(hint in normalized for hint in _CREATE_PROJECT_HINTS):
        return None

    customer_name = _extract_field_by_labels(
        message,
        ("customer name", "customer", "coustomer name", "client name"),
    )
    project_name = _extract_field_by_labels(
        message,
        ("project name",),
    )
    if not project_name:
        project_name = _extract_project_name_from_for_phrase(message)

    if not customer_name or not project_name:
        return None

    user_name = _extract_field_by_labels(
        message,
        ("user name", "username", "owner name", "project owner"),
    ) or None
    return ProjectCreateIntent(name=project_name, customer_name=customer_name, user_name=user_name)


def get_project_create_answer_from_query(
    message: str,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
) -> str | None:
    """Create project directly from chat command and return chatbot-ready answer."""
    intent = parse_create_project_intent_from_query(message)
    if not intent:
        return None
    created = create_project(
        ProjectCreateRequest(
            name=intent.name,
            customer_name=intent.customer_name,
            project_no=generate_chatbot_project_no(),
            user_name=intent.user_name,
            domain_chatbot=domain_chatbot,
            username_chatbot=username_chatbot,
            api_key_chatbot=api_key_chatbot,
        )
    )
    pid = f" (Project ID: {created.project_id})" if created.project_id is not None else ""
    return f"Project created successfully for customer '{intent.customer_name}' with project name '{intent.name}'{pid}."


@dataclass(frozen=True)
class QuotePlanAuthContext:
    """Result of QuotePlan POST /Auth: bearer token and userPermDetails from the same response."""

    token: str
    permissions: frozenset[str]


def _permissions_from_auth_json(data: dict) -> frozenset[str]:
    raw = (
        data.get("userPermDetails")
        or data.get("user_perm_details")
        or data.get("USER_PERM_DETAILS")
    )
    if not isinstance(raw, list):
        return frozenset()
    out: set[str] = set()
    for x in raw:
        if isinstance(x, str):
            s = x.strip()
            if s:
                out.add(s)
    return frozenset(out)


def has_quoteplan_permission(perms: frozenset[str], *candidates: str) -> bool:
    """True if at least one permission string is present in perms."""
    if not candidates:
        return True
    return any(c in perms for c in candidates)


def require_quoteplan_permission_rest(perms: frozenset[str], *candidates: str) -> None:
    """Raise HTTP 403 when none of the required permission strings are in perms."""
    if not has_quoteplan_permission(perms, *candidates):
        # Do not pass through _error_detail: users must always see a clear permission message.
        raise HTTPException(status_code=403, detail=PERMISSION_DENIED_USER_MESSAGE)


def _get_quoteplan_auth(
    instance_name: str, username_hint: str | None = None, api_key_hint: str | None = None
) -> QuotePlanAuthContext:
    """Call QuotePlan Auth API to obtain TOKEN and userPermDetails.

    Tries QUOTEPLAN_BASE_URL first, then QUOTEPLAN_FALLBACK_URLS when the primary
    host returns transport/5xx failures (e.g. quoteplan.in 500 while .net is healthy).
    """
    auth_key_header = _auth_key_for_token(username_hint, api_key_hint)
    if not auth_key_header:
        raise HTTPException(status_code=502, detail=_error_detail("QuotePlan Auth key is missing"))
    headers = {
        "Authorization": "Basic " + auth_key_header,
        "Key": auth_key_header,
        "Accept": "*/*",
        "User-Agent": "Thunder Client (https://www.thunderclient.com)",
        "Api-Call": "Via_Chatbot",
    }

    origins = get_quoteplan_origin_urls()
    # Prefer a recently working origin first to avoid repeated 5xx on a dead primary.
    preferred = _quoteplan_base_url()
    if preferred in origins:
        origins = [preferred] + [o for o in origins if o != preferred]

    last_detail = "QuotePlan Auth rejected request"
    for origin in origins:
        auth_url = _build_qp_url(instance_name, "/Auth", origin=origin)
        req = urlrequest.Request(
            auth_url,
            data=None,
            method="POST",
            headers=headers,
        )
        try:
            with urlrequest.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8")
        except urlerror.HTTPError as e:
            detail = e.read().decode("utf-8", errors="ignore") or str(e)
            last_detail = f"QuotePlan Auth failed: {detail}"
            logger.warning("QuotePlan Auth HTTP %s at %s: %s", e.code, auth_url, detail[:200])
            # Retry other origins on gateway/server errors; stop on auth rejection bodies later.
            if e.code in (500, 502, 503, 504) and len(origins) > 1:
                continue
            raise HTTPException(status_code=502, detail=_error_detail(last_detail))
        except Exception as e:
            last_detail = f"QuotePlan Auth error: {e}"
            logger.warning("QuotePlan Auth error at %s: %s", auth_url, e)
            if len(origins) > 1:
                continue
            raise HTTPException(status_code=502, detail=_error_detail(last_detail))

        try:
            data = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            last_detail = "QuotePlan Auth returned invalid JSON"
            if len(origins) > 1:
                continue
            raise HTTPException(status_code=502, detail=_error_detail(last_detail))

        auth_status = str(data.get("status") or "").strip().lower()
        auth_code = str(data.get("code") or "").strip()
        if auth_status != "success" or auth_code not in ("200", "201"):
            auth_msg = (
                data.get("message")
                or data.get("token")
                or data.get("detail")
                or "QuotePlan Auth rejected request"
            )
            last_detail = f"QuotePlan Auth failed: {auth_msg}"
            # Credential/business rejection is the same on all hosts — do not burn fallbacks.
            raise HTTPException(status_code=502, detail=_error_detail(last_detail))

        token = data.get("TOKEN") or data.get("token") or data.get("Token")
        if not token:
            last_detail = "QuotePlan Auth did not return TOKEN"
            if len(origins) > 1:
                continue
            raise HTTPException(status_code=502, detail=_error_detail(last_detail))

        _set_working_qp_origin(origin)
        if origin != (get_quoteplan_origin_urls()[0] if get_quoteplan_origin_urls() else ""):
            logger.info("QuotePlan Auth succeeded via fallback origin %s", origin)
        perms = _permissions_from_auth_json(data if isinstance(data, dict) else {})
        return QuotePlanAuthContext(token=str(token), permissions=perms)

    raise HTTPException(status_code=502, detail=_error_detail(last_detail))


def _get_quoteplan_token(instance_name: str, username_hint: str | None = None, api_key_hint: str | None = None) -> str:
    """Call QuotePlan Auth API to obtain a fresh TOKEN (permissions discarded)."""
    return _get_quoteplan_auth(instance_name, username_hint, api_key_hint).token


def _get_customers_cached() -> CustomersResponse | None:
    try:
        at = float(_CUSTOMERS_CACHE.get("at") or 0.0)
        data = _CUSTOMERS_CACHE.get("data")
    except Exception:
        return None
    if not data or not isinstance(data, CustomersResponse):
        return None
    if time.time() - at > _CUSTOMERS_CACHE_TTL_SECONDS:
        return None
    return data


def _set_customers_cache(data: CustomersResponse) -> None:
    _CUSTOMERS_CACHE["at"] = float(time.time())
    _CUSTOMERS_CACHE["data"] = data


def _get_projects_cached() -> ProjectsResponse | None:
    try:
        at = float(_PROJECTS_CACHE.get("at") or 0.0)
        data = _PROJECTS_CACHE.get("data")
    except Exception:
        return None
    if not data or not isinstance(data, ProjectsResponse):
        return None
    if time.time() - at > _PROJECTS_CACHE_TTL_SECONDS:
        return None
    return data


def _set_projects_cache(data: ProjectsResponse) -> None:
    _PROJECTS_CACHE["at"] = float(time.time())
    _PROJECTS_CACHE["data"] = data


def _to_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    s = str(value).strip()
    if not s or not re.fullmatch(r"[+-]?\d+", s):
        return None
    try:
        return int(s)
    except Exception:
        return None


def _resolve_customer_total_pages(qp_resp: dict) -> int | None:
    for key in ("totalPages", "total_pages", "pageCount", "pages"):
        v = _to_int(qp_resp.get(key))
        if v is not None and v > 0:
            return v

    total_records = _to_int(qp_resp.get("totalRecords"))
    display_records = _to_int(qp_resp.get("displayRecords"))
    if total_records is not None and display_records is not None and display_records > 0:
        return max(1, (total_records + display_records - 1) // display_records)
    return None


def _quoteplan_customer_data_url_for_page(page: int | None, instance_name: str | None = None) -> str:
    """Build customerData URL for a page number (QuotePlan instances vary in param naming)."""
    effective_instance = _instance_name(instance_name)
    base_url = _build_qp_url(effective_instance, "/BusinessEntity/customerData")
    if not page or page <= 1:
        return base_url
    params = {"page": str(page), "currentPage": str(page)}
    return base_url + "?" + urlencode(params)


def _fetch_customer_data_page(
    *,
    page: int,
    instance_name: str,
    headers: dict[str, str],
) -> dict:
    """Fetch exactly one customerData page; blocks until the full response body is read."""
    customer_data_url = _quoteplan_customer_data_url_for_page(page, instance_name=instance_name)
    req = urlrequest.Request(customer_data_url, data=None, method="GET", headers=headers)

    try:
        with urlrequest.urlopen(req, timeout=120) as resp:
            raw_body = resp.read().decode("utf-8")
    except urlerror.HTTPError as e:
        detail = e.read().decode("utf-8", errors="ignore") or str(e)
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan customerData failed: {detail}"))
    except Exception as e:
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan customerData error: {e}"))

    try:
        qp_resp = json.loads(raw_body) if raw_body else {}
    except json.JSONDecodeError:
        raise HTTPException(
            status_code=502,
            detail=_error_detail("QuotePlan customerData returned invalid JSON"),
        )

    if not isinstance(qp_resp, dict):
        raise HTTPException(
            status_code=502,
            detail=_error_detail("QuotePlan customerData returned unexpected payload"),
        )

    status = (qp_resp.get("status") or "").lower()
    code = str(qp_resp.get("code") or "")
    if status != "success" or code not in ("200", "201"):
        message = qp_resp.get("message") or "Failed to fetch customers."
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan error: {message}"))

    resp_page = _to_int(qp_resp.get("currentPage"))
    if resp_page is not None and resp_page != page:
        logger.warning(
            "customerData requested page %s but API returned currentPage=%s",
            page,
            resp_page,
        )

    return qp_resp


def get_customers(
    force_refresh: bool = False,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
) -> CustomersResponse:
    """Fetch customers from QuotePlan BusinessEntity/customerData.

    Returns customer_id, name, and entity_type for the UI dropdown.
    Fetches all pages when totalPages > 1 (best-effort).
    """
    instance_name = _instance_name(domain_chatbot)
    if not instance_name:
        raise HTTPException(status_code=400, detail="Missing QuotePlan instance name (domain_chatbot).")
    username_header = _username(username_chatbot)
    api_key_header = _api_key(api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)

    if not force_refresh:
        cached = _get_customers_cached()
        if cached:
            return cached

    token = auth.token
    headers = {
        "Authorization": "Bearer " + token,
        "Username": username_header,
        "Key": api_key_header,
        "Accept": "application/json",
        "Api-Call": "Via_Chatbot",
    }

    customers: list[CustomerOption] = []
    seen_ids: set[str] = set()
    total_records_val: int | None = None

    page = 1
    total_pages = 1
    while page <= total_pages:
        qp_resp = _fetch_customer_data_page(page=page, instance_name=instance_name, headers=headers)

        if total_records_val is None:
            total_records_candidate = _to_int(qp_resp.get("totalRecords"))
            if total_records_candidate is not None:
                total_records_val = total_records_candidate

        total_pages_candidate = _resolve_customer_total_pages(qp_resp)
        if total_pages_candidate is not None and total_pages_candidate > 0:
            total_pages = total_pages_candidate

        details = qp_resp.get("customerDetails") or []
        page_rows_added = 0
        if isinstance(details, list):
            for row in details:
                if not isinstance(row, dict):
                    continue
                cid = str(row.get("customer_id") or "").strip()
                name = str(row.get("name") or "").strip()
                entity_type = str(row.get("entity_type") or "").strip() or None
                if not cid or not name:
                    continue
                if cid in seen_ids:
                    continue
                seen_ids.add(cid)
                customers.append(CustomerOption(customer_id=cid, name=name, entity_type=entity_type))
                page_rows_added += 1

        logger.info(
            "customerData page %s/%s fully loaded (%s records on page, %s customers total)",
            page,
            total_pages,
            page_rows_added,
            len(customers),
        )

        # Current page is complete — only then request the next page.
        if page >= total_pages:
            break
        page += 1

        if page > 50:
            logger.warning("customerData pagination safety limit reached at page %s", page)
            break

    # Stable sort by name for nicer dropdown UX
    customers.sort(key=lambda c: c.name.lower())

    resp_obj = CustomersResponse(
        success=True,
        customers=customers,
        total_records=total_records_val,
    )
    _set_customers_cache(resp_obj)
    return resp_obj


def _quoteplan_project_list_url_for_page(
    page: int | None,
    instance_name: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    customer_name: str | None = None,
    status: str | list[str] | tuple[str, ...] | set[str] | None = None,
    extra_query_params: dict[str, str | list[str] | tuple[str, ...] | set[str] | None] | None = None,
) -> str:
    """Build a project list URL for a page number.

    QuotePlan instances vary in query param naming; we try common ones.
    """
    effective_instance = _instance_name(instance_name)
    base_url = _build_qp_url(effective_instance, "/Project")
    params: dict[str, str | list[str]] = {}
    if page and page > 1:
        # Primary filter documented by API is `page`.
        # Keep `currentPage` too for backward compatibility with older instances.
        params["page"] = str(page)
        params["currentPage"] = str(page)
    if date_from:
        params["from"] = date_from
    if date_to:
        params["to"] = date_to
    if customer_name:
        params["customer_name"] = str(customer_name).strip()
    if status:
        status_values: list[str]
        if isinstance(status, str):
            status_values = [status]
        else:
            status_values = [str(v or "").strip() for v in status]
        status_values = [v for v in status_values if v]
        if status_values:
            # For multi-status, emit: ...&status=a&status=b
            params["status"] = status_values
    if extra_query_params:
        for key, raw_value in (extra_query_params or {}).items():
            k = str(key or "").strip()
            if not k:
                continue
            if raw_value is None:
                continue
            if isinstance(raw_value, str):
                v = raw_value.strip()
                if v:
                    params[k] = v
                continue
            if isinstance(raw_value, (list, tuple, set)):
                values = [str(v or "").strip() for v in raw_value]
                values = [v for v in values if v]
                if values:
                    params[k] = values
                continue
            v = str(raw_value).strip()
            if v:
                params[k] = v

    if not params:
        return base_url
    return base_url + "?" + urlencode(params, doseq=True)


def get_projects(
    force_refresh: bool = False,
    domain_chatbot: str | None = None,
    username_chatbot: str | None = None,
    api_key_chatbot: str | None = None,
) -> ProjectsResponse:
    """Fetch projects from QuotePlan Project/ listing.

    Returns only {id, name} for dropdown.
    Fetches all pages when totalPages > 1 (best-effort).
    """
    instance_name = _instance_name(domain_chatbot)
    if not instance_name:
        raise HTTPException(status_code=400, detail="Missing QuotePlan instance name (domain_chatbot).")
    username_header = _username(username_chatbot)
    api_key_header = _api_key(api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)
    require_quoteplan_permission_rest(auth.permissions, PERM_VIEW_PROJECT)

    if not force_refresh:
        cached = _get_projects_cached()
        if cached:
            return cached

    token = auth.token
    headers = {
        "Authorization": "Bearer " + token,
        "Username": username_header,
        "Key": api_key_header,
        "Accept": "application/json",
        "Api-Call": "Via_Chatbot",
    }

    projects: list[ProjectOption] = []
    seen_ids: set[str] = set()
    total_records_val: int | None = None

    page = 1
    total_pages = 1
    today_s = date.today().isoformat()
    while True:
        url = _quoteplan_project_list_url_for_page(
            page,
            instance_name=instance_name,
            date_from=PROJECT_LIST_HISTORY_START_ISO,
            date_to=today_s,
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

        status = (qp_resp.get("status") or "").lower()
        code = str(qp_resp.get("code") or "")
        if status != "success" or code not in ("200", "201"):
            message = qp_resp.get("message") or "Failed to fetch projects."
            raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan error: {message}"))

        if total_records_val is None and isinstance(qp_resp.get("totalRecords"), int):
            total_records_val = int(qp_resp.get("totalRecords"))
        if isinstance(qp_resp.get("totalPages"), int):
            total_pages = max(1, int(qp_resp.get("totalPages")))

        listing = qp_resp.get("project_listing") or []
        if isinstance(listing, list):
            for row in listing:
                if not isinstance(row, dict):
                    continue
                pid = str(row.get("id") or "").strip()
                name = str(row.get("name") or "").strip()
                customer_name = str(row.get("customer_name") or "").strip()
                if not pid or not name:
                    continue
                if pid in seen_ids:
                    continue
                seen_ids.add(pid)
                projects.append(ProjectOption(id=pid, name=name, customer_name=(customer_name or None)))

        if page >= total_pages:
            break
        page += 1

        # Safety break to avoid unexpected infinite loops
        if page > 50:
            break

    projects.sort(key=lambda p: p.name.lower())
    resp_obj = ProjectsResponse(success=True, projects=projects, total_records=total_records_val)
    _set_projects_cache(resp_obj)
    return resp_obj


def copy_and_create_project(body: ProjectCopyCreateRequest) -> ProjectCreateResponse:
    """Copy and create project using QuotePlan Project/copyAndCreate API."""
    name = (body.name or "").strip()
    customer_name = (body.customer_name or "").strip()
    if not name or not customer_name:
        raise HTTPException(status_code=400, detail="name and customer_name are required")
    if not body.copy_from_project_id:
        raise HTTPException(status_code=400, detail="copy_from_project_id is required")

    logger.info(
        "copy-and-create-project: copy_from_project_id=%s name=%s customer_name=%s",
        body.copy_from_project_id,
        name,
        customer_name,
    )

    instance_name = _instance_name(body.domain_chatbot)
    if not instance_name:
        raise HTTPException(status_code=400, detail="Missing QuotePlan instance name (domain_chatbot).")
    username_header = _username(body.username_chatbot)
    api_key_header = _api_key(body.api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)
    require_quoteplan_permission_rest(auth.permissions, PERM_CREATE_PROJECT)
    token = auth.token
    project_copy_url = _build_qp_url(instance_name, "/Project/copyAndCreate")

    qp_payload = {
        "copy_from_project_id": body.copy_from_project_id,
        "name": name,
        "quotation_no": (body.quotation_no or "").strip(),
        "customer_name": customer_name,
        "date_modify": (body.date_modify or "").strip(),
        "due_date": (body.due_date or "").strip(),
        "date_shipped": (body.date_shipped or "").strip(),
        "comments": (body.comments or "").strip(),
        "extra_fields": (body.extra_fields or "").strip(),
        "status": (body.status or "active").strip(),
        "project_phase": (body.project_phase or "").strip(),
        "phase_completion": (body.phase_completion or "").strip(),
        "user_id": (body.user_id or "").strip(),
        "quotation_send_date": (body.quotation_send_date or "").strip(),
        "contact_person_email": (body.contact_person_email or "").strip(),
        "labor_extra_fields": (body.labor_extra_fields or "").strip(),
        "barcode": (body.barcode or "").strip(),
        "project_manager": (body.project_manager or "").strip(),
        "tax_exempt": (body.tax_exempt or "No").strip(),
        "task": (body.task or "").strip(),
    }


    _project_no = (body.project_no or "").strip()
    qp_payload["project_no"] = _project_no or generate_chatbot_project_no()

    # Similarly, avoid inheriting quotation number unless explicitly provided
    _quotation_no = (body.quotation_no or "").strip()
    qp_payload["quotation_no"] = _quotation_no if _quotation_no else ""

    qp_body = [qp_payload]

    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + token,
        "Username": username_header,
        "Key": api_key_header,
        "Accept": "*/*",
        "Api-Call": "Via_Chatbot",
    }

    req = urlrequest.Request(
        project_copy_url,
        data=json.dumps(qp_body).encode("utf-8"),
        method="POST",
        headers=headers,
    )

    raw_body = ""
    copy_and_create_error: str | None = None
    try:
        with urlrequest.urlopen(req, timeout=60) as resp:
            raw_body = resp.read().decode("utf-8")
    except urlerror.HTTPError as e:
        copy_and_create_error = e.read().decode("utf-8", errors="ignore") or str(e)
    except Exception as e:
        copy_and_create_error = str(e)

    qp_resp: dict = {}
    if raw_body:
        try:
            qp_resp = json.loads(raw_body)
        except json.JSONDecodeError:
            qp_resp = {}

    status = str(qp_resp.get("status") or "").lower()
    code = str(qp_resp.get("code") or "")
    message = qp_resp.get("message") or "Project copied and created successfully. BOM will be opened automatically, after adding item click on save button !"

    # QuotePlan response key name can vary (project_id vs projectId vs id).
    _project_id_raw = (
        qp_resp.get("project_id")
        or qp_resp.get("projectId")
        or qp_resp.get("projectID")
        or qp_resp.get("id")
    )

    if status == "success" and code in ("200", "201"):
        return ProjectCreateResponse(
            success=True,
            message=message,
            project=ProjectCreateRequest(name=name, customer_name=customer_name),
            project_id=(
                int(_project_id_raw)
                if isinstance(_project_id_raw, int)
                or (isinstance(_project_id_raw, str) and _project_id_raw.isdigit())
                else None
            ),
        )

    logger.warning(
        "QuotePlan copyAndCreate returned non-usable response; attempting legacy fallback. request=%s raw=%r parsed=%s err=%s",
        qp_body,
        raw_body[:500] if isinstance(raw_body, str) else raw_body,
        qp_resp,
        copy_and_create_error,
    )

    # Fallback flow:
    # 1) Create project via qp_api/Project/create
    # 2) Copy essentials/BOM via /project/search_json_project_essential
    create_url = _build_qp_url(instance_name, "/Project/create")
    create_payload = {
        "name": name,
        "project_no": (body.project_no or "").strip() or generate_chatbot_project_no(),
        "customer_name": customer_name,
        "date_modify": (body.date_modify or "").strip(),
        "due_date": (body.due_date or "").strip(),
        "date_shipped": (body.date_shipped or "").strip(),
        "comments": (body.comments or "").strip(),
        "project_phase": (body.project_phase or "").strip(),
        "phase_completion": (body.phase_completion or "").strip(),
        "status": (body.status or "active").strip(),
        "user_id": (body.user_id or "").strip(),
        "quotation_number": (body.quotation_no or "").strip(),
        "quotation_send_date": (body.quotation_send_date or "").strip(),
        "contact_person_email": (body.contact_person_email or "").strip(),
        "labor_extra_fields": (body.labor_extra_fields or "").strip(),
        "barcode": (body.barcode or "").strip(),
        "project_manager": (body.project_manager or "").strip(),
        "tax_exempt": (body.tax_exempt or "No").strip(),
    }
    create_body = [create_payload]
    create_req = urlrequest.Request(
        create_url,
        data=json.dumps(create_body).encode("utf-8"),
        method="POST",
        headers=headers,
    )
    try:
        with urlrequest.urlopen(create_req, timeout=60) as create_resp:
            create_raw = create_resp.read().decode("utf-8")
    except urlerror.HTTPError as e:
        detail = e.read().decode("utf-8", errors="ignore") or str(e)
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan Project/create failed: {detail}"))
    except Exception as e:
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan Project/create error: {e}"))

    try:
        create_qp_resp = json.loads(create_raw) if create_raw else {}
    except json.JSONDecodeError:
        raise HTTPException(status_code=502, detail=_error_detail("QuotePlan Project/create returned invalid JSON"))

    create_status = str(create_qp_resp.get("status") or "").lower()
    create_code = str(create_qp_resp.get("code") or "")
    create_message = str(create_qp_resp.get("message") or "Project created successfully.").strip()
    if create_status != "success" or create_code not in ("200", "201"):
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan error: {create_message}"))

    create_project_id_raw = (
        create_qp_resp.get("project_id")
        or create_qp_resp.get("projectId")
        or create_qp_resp.get("projectID")
        or create_qp_resp.get("id")
    )
    create_project_id: int | None = None
    if isinstance(create_project_id_raw, int):
        create_project_id = int(create_project_id_raw)
    elif isinstance(create_project_id_raw, str) and create_project_id_raw.isdigit():
        create_project_id = int(create_project_id_raw)
    else:
        m = re.search(r"project\s*id\s*[:#]?\s*(\d+)", create_message, flags=re.IGNORECASE)
        if m:
            create_project_id = int(m.group(1))

    if not create_project_id:
        raise HTTPException(
            status_code=502,
            detail=_error_detail("Project created, but project ID was missing in QuotePlan response."),
        )

    legacy_copy_url = f"{_quoteplan_base_url()}/{instance_name}/project/search_json_project_essential"
    legacy_copy_form = urlencode(
        {
            "q": str(create_project_id),
            "copyfrom": str(body.copy_from_project_id),
            "pro_name": name,
        }
    ).encode("utf-8")
    legacy_headers = {
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Authorization": "Bearer " + token,
        "Username": username_header,
        "Key": api_key_header,
        "Accept": "*/*",
        "Api-Call": "Via_Chatbot",
    }
    legacy_req = urlrequest.Request(
        legacy_copy_url,
        data=legacy_copy_form,
        method="POST",
        headers=legacy_headers,
    )
    try:
        with urlrequest.urlopen(legacy_req, timeout=60) as legacy_resp:
            legacy_raw = legacy_resp.read().decode("utf-8")
    except urlerror.HTTPError as e:
        detail = e.read().decode("utf-8", errors="ignore") or str(e)
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan legacy copy failed: {detail}"))
    except Exception as e:
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan legacy copy error: {e}"))

    try:
        legacy_qp_resp = json.loads(legacy_raw) if legacy_raw else {}
    except json.JSONDecodeError:
        raise HTTPException(status_code=502, detail=_error_detail("QuotePlan legacy copy returned invalid JSON"))

    legacy_status = str(legacy_qp_resp.get("status") or "").lower()
    if legacy_status != "success":
        legacy_message = str(legacy_qp_resp.get("message") or "Failed to copy BOM from source project.").strip()
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan error: {legacy_message}"))

    return ProjectCreateResponse(
        success=True,
        message="Project copied and created successfully. If you want to add more items, drag and drop from the left panel to the right panel and click Save.",
        project=ProjectCreateRequest(name=name, customer_name=customer_name),
        project_id=create_project_id,
    )


def create_project(body: ProjectCreateRequest) -> ProjectCreateResponse:
    """Handle Create Project: validate, get token, call QuotePlan Project/create, return response."""
    name = (body.name or "").strip()
    customer_name = (body.customer_name or "").strip()
    user_name = (body.user_name or "").strip() if getattr(body, "user_name", None) is not None else ""
    if not name or not customer_name:
        raise HTTPException(status_code=400, detail="name and customer_name are required")

    logger.info("create-project: name=%s customer_name=%s user_name=%s", name, customer_name, user_name)

    instance_name = _instance_name(body.domain_chatbot)
    if not instance_name:
        raise HTTPException(status_code=400, detail="Missing QuotePlan instance name (domain_chatbot).")
    username_header = _username(body.username_chatbot)
    api_key_header = _api_key(body.api_key_chatbot)
    auth = _get_quoteplan_auth(instance_name, username_header, api_key_header)
    require_quoteplan_permission_rest(auth.permissions, PERM_CREATE_PROJECT)
    token = auth.token
    project_url = _build_qp_url(instance_name, "/Project/create")

    project_no = (body.project_no or "").strip() or generate_chatbot_project_no()

    qp_payload = {
        "name": name,
        "project_no": project_no,
        "customer_name": customer_name,
        "date_modify": "",
        "due_date": "",
        "date_shipped": "",
        "comments": "",
        "project_phase": "",
        "phase_completion": "",
        "status": "quotation",
        "user_id": "", 
        "user_name": user_name,
        "quotation_number": "",
        "quotation_send_date": "",
        "contact_person_email": "",
        "labor_extra_fields": "",
        "barcode": "",
        "project_manager": "",
        "tax_exempt": "Yes",
    }

    qp_body = [qp_payload]

    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + token,
        "Username": username_header,
        "Key": api_key_header,
        "Accept": "*/*",
        "Api-Call": "Via_Chatbot",
    }

    req = urlrequest.Request(
        project_url,
        data=json.dumps(qp_body).encode("utf-8"),
        method="POST",
        headers=headers,
    )

    try:
        with urlrequest.urlopen(req, timeout=60) as resp:
            raw_body = resp.read().decode("utf-8")
    except urlerror.HTTPError as e:
        detail = e.read().decode("utf-8", errors="ignore") or str(e)
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan Project/create failed: {detail}"))
    except Exception as e:
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan Project/create error: {e}"))

    try:
        qp_resp = json.loads(raw_body) if raw_body else {}
    except json.JSONDecodeError:
        raise HTTPException(status_code=502, detail=_error_detail("QuotePlan Project/create returned invalid JSON"))

    status = (qp_resp.get("status") or "").lower()
    code = str(qp_resp.get("code") or "")
    message = qp_resp.get("message") or "Project created successfully."
    project_id = qp_resp.get("project_id")

    if status != "success" or code not in ("200", "201"):
        raise HTTPException(status_code=502, detail=_error_detail(f"QuotePlan error: {message}"))

    return ProjectCreateResponse(
        success=True,
        message=message,
        project=body,
        project_id=(
            int(project_id)
            if isinstance(project_id, int) or (isinstance(project_id, str) and project_id.isdigit())
            else None
        ),
    )
