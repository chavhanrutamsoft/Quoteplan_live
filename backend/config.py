"""Application settings loaded from environment."""
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from qdrant_client import QdrantClient

# Project root: parent of backend/
PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    openai_api_key: str = ""
    doc_path: str = "final_Doc.docx"
    qdrant_path: str = "qdrant_data"
    qdrant_url: str = ""
    collection_name: str = "chatbot_docs"
    openai_chat_model: str = "gpt-4.1-mini"
    openai_intent_model: str = "gpt-4.1-mini"
    # Allow slow RAG+LLM for long answers; keep slightly under server timeout (180s)
    openai_timeout_seconds: float = 175.0
    chat_max_tokens: int = 3072  # production: enough for full procedures without truncation
    embedding_model: str = "all-mpnet-base-v2"
    embedding_dimension: int = 768
    rag_top_k: int = 16  # more candidates for reranker = better retrieval
    rag_top_k_simple: int = 8
    rag_expand_adjacent: bool = True
    rag_score_threshold: float | None = 0.30  # slightly lower to not drop edge-relevant chunks
    rag_min_score_for_context: float = 0.35  # include borderline-relevant chunks so answers aren't over-filtered
    rag_min_score_for_video: float = 0.50
    rag_expand_adjacent_min_score: float = 0.45
    rag_max_context_chunks: int = 20
    rag_include_sources: bool = True
    rag_use_mmr: bool = False
    rag_use_reranker: bool = True
    rag_reranker_model: str = "cross-encoder/ms-marco-MiniLM-L6-v2"
    rag_rerank_top_k: int = 16
    # When reranker is used: only show video if top hit is clearly best (score gap >= this). Avoids wrong video when top hit is borderline.
    rag_reranker_min_gap_for_video: float = 0.5
    # related_video_url: no longer used—we only show section-exact videos to avoid irrelevant links
    related_video_url: str = ""
    # JSON file mapping section paths to video URLs (e.g. section_videos.json)—keys must match doc headings
    section_videos_path: str = ""
    # Production: set to "production" to hide exception details in API responses
    environment: str = "development"
    # CORS: comma-separated origins, e.g. "https://yourdomain.com". Use "*" for dev only (avoid with allow_credentials in production).
    cors_origins: str = "*"
    
    quoteplan_base_url: str = "http://localhost"
    quoteplan_instance_name: str = "usa_test"
    quoteplan_api_prefix: str = "/QuotePlan"
    quoteplan_ssl_verify: bool = True
    quoteplan_username: str = "quoteplan_admin"
    quoteplan_password: str = ""
    # Env: QUOTEPLAN_API_KEY (primary) or QUOTEPLAN_CHATBOT_API_KEY (legacy / .env.example name)
    quoteplan_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("QUOTEPLAN_API_KEY", "QUOTEPLAN_CHATBOT_API_KEY"),
    )


def get_settings() -> Settings:
    return Settings()


def get_doc_path() -> Path:
    """Resolve document path relative to project root."""
    s = get_settings()
    p = Path(s.doc_path)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p


def get_qdrant_path() -> Path:
    """Resolve Qdrant data path relative to project root."""
    s = get_settings()
    p = Path(s.qdrant_path)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p


def get_qdrant_client() -> QdrantClient:
    """Return a Qdrant client. Use URL if qdrant_url is set (for multi-worker); else use local path (single process only)."""
    s = get_settings()
    url = (s.qdrant_url or "").strip()
    if url:
        return QdrantClient(url=url)
    return QdrantClient(path=str(get_qdrant_path()))


def get_section_videos_path() -> Path | None:
    """Resolve section_videos JSON path. Returns None if not set or file missing."""
    s = get_settings()
    raw = (getattr(s, "section_videos_path", None) or "").strip()
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p if p.is_file() else None


def get_video_titles_path() -> Path:
    """Path to video_titles.json used for manual video mappings.

    IMPORTANT:
    - This file is managed manually (not by ingest).
    - Ingest must never overwrite or modify this file.
    """
    return PROJECT_ROOT / "video_titles.json"
