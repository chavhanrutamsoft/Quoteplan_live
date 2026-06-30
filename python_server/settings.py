"""Production settings for chatbot API. Replaces ServerUI/config.php."""
from __future__ import annotations

import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# Project root: parent of python_server/
PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Domain / environment (for GET /config and CORS)
    domain: str = os.environ.get("QUOTEPLAN_DOMAIN", "quoteplan.ai")
    environment: str = os.environ.get("QUOTEPLAN_ENV", "production")

    # CORS: comma-separated origins (include https://quoteplan.net when chatbot runs there)
    cors_origins: str = os.environ.get("CORS_ORIGINS", "https://quoteplan.in,https://www.quoteplan.in,https://www.quoteplan.net,https://quoteplan.net")

    # Timeouts (seconds) – hard limits so server never hangs forever. 180s allows slow RAG+LLM for complex queries.
    chat_request_timeout_seconds: float = float(os.environ.get("CHAT_REQUEST_TIMEOUT", "180"))
    connect_timeout_seconds: float = float(os.environ.get("CONNECT_TIMEOUT", "15"))

    # Concurrency: max concurrent chat requests per process (backpressure)
    chat_concurrency_limit: int = int(os.environ.get("CHAT_CONCURRENCY_LIMIT", "4"))

    # Payload limits
    max_request_body_bytes: int = int(os.environ.get("MAX_REQUEST_BODY_BYTES", "256000"))  # 250KB

    # Optional IP allowlist (comma-separated); empty = allow all
    ip_allowlist: str = os.environ.get("IP_ALLOWLIST", "")

    # Live Q&A log (replaces live-qa-track.php)
    live_qa_log_path: str = os.environ.get("LIVE_QA_LOG_PATH", "")


def get_settings() -> Settings:
    return Settings()
