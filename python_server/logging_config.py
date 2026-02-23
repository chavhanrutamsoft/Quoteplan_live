"""Structured logging with request_id. Replaces ad-hoc logging."""
from __future__ import annotations

import logging
import sys
from contextvars import ContextVar
from typing import Any

# Context variable for request_id (set by middleware)
request_id_ctx: ContextVar[str] = ContextVar("request_id", default="")


def get_request_id() -> str:
    return request_id_ctx.get() or ""


class RequestIdFilter(logging.Filter):
    """Add request_id to every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        setattr(record, "request_id", get_request_id())
        return True


def setup_logging(level: str = "INFO") -> None:
    """Configure root logger with JSON-like structured format and request_id."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    if not root.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(logging.DEBUG)
        fmt = logging.Formatter(
            "%(asctime)s [%(levelname)s] request_id=%(request_id)s %(name)s: %(message)s"
        )
        handler.setFormatter(fmt)
        root.addHandler(handler)

    for h in root.handlers:
        if not any(isinstance(f, RequestIdFilter) for f in h.filters):
            h.addFilter(RequestIdFilter())


def log_struct(level: int, msg: str, **kwargs: Any) -> None:
    """Emit one structured log line with request_id and extra keys."""
    rid = get_request_id()
    extra = " ".join(f"{k}={v!r}" for k, v in sorted(kwargs.items()))
    log_msg = f"request_id={rid} {msg}" + (f" {extra}" if extra else "")
    logging.getLogger(__name__).log(level, log_msg)
