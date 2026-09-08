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
    # Legacy single-file path (fallback only if docs_dir has no .docx)
    doc_path: str = "final_Doc.docx"
    # Primary ingest source: folder of module-wise RAG docx files
    docs_dir: str = "docs/RAG_Based_Doc"
    # When True, if no video on retrieved doc chunks, fall back to video_titles.json (title + aliases)
    use_video_titles_json: bool = True
    # Master switch: set False / RAG_ATTACH_RELATED_VIDEOS=false to never attach related videos
    rag_attach_related_videos: bool = True
    qdrant_path: str = "qdrant_data"
    qdrant_url: str = ""
    collection_name: str = "chatbot_docs"
    openai_chat_model: str = "gpt-4o-mini"
    openai_intent_model: str = "gpt-4o-mini"
    # Allow slow RAG+LLM for long answers; keep slightly under server timeout (180s)
    openai_timeout_seconds: float = 175.0
    # Full how-to answers need headroom — do not lower for speed (steps get truncated).
    chat_max_tokens: int = 3072
    embedding_model: str = "all-mpnet-base-v2"
    embedding_dimension: int = 768
    rag_top_k: int = 16  # enough candidates so procedure steps are in the pool
    rag_top_k_simple: int = 8
    rag_expand_adjacent: bool = True
    rag_score_threshold: float | None = 0.30  # slightly lower to not drop edge-relevant chunks
    rag_min_score_for_context: float = 0.35  # include borderline-relevant chunks so answers aren't over-filtered
    rag_min_score_for_video: float = 0.50
    rag_expand_adjacent_min_score: float = 0.45
    # Keep enough chunks so Access + Steps + Notes stay in LLM context (complete answers).
    rag_max_context_chunks: int = 20
    rag_include_sources: bool = True
    rag_use_mmr: bool = False
    rag_use_reranker: bool = True
    rag_reranker_model: str = "cross-encoder/ms-marco-MiniLM-L6-v2"
    rag_rerank_top_k: int = 16
    # Extra searches capped for speed; parallel batch embed keeps latency down without cutting steps.
    rag_extra_search_cap: int = 2
    rag_extra_search_cap_special: int = 3  # modules-list / concept-explain only
    # Post-answer follow-ups: 1–2 related questions (validated against Qdrant before showing).
    rag_suggested_follow_ups: bool = True
    rag_validate_follow_ups: bool = True
    rag_validate_follow_ups_max: int = 4  # max candidates to validate per answer (latency)
    # Semantic video match embeds all catalog phrases — skip when aliases cover questions (production default).
    rag_video_semantic_match: bool = False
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
    
    # Public QuotePlan origin used to build API URLs (e.g. https://quoteplan.net or https://quoteplan.net).
    # Env: QUOTEPLAN_BASE_URL — change here once; all qp_api callers pick it up.
    quoteplan_base_url: str = "https://quoteplan.net"
    # Comma-separated fallback origins if primary fails (e.g. https://quoteplan.net,https://quoteplan.in).
    quoteplan_fallback_urls: str = ""
    # Chatbot public URL for embeds/assets (e.g. https://quoteplan.ai or https://quoteplan.ai).
    # If empty, uses https://{quoteplan_domain}.
    chatbot_public_url: str = ""
    # Hostname label for this chatbot VM (env: QUOTEPLAN_DOMAIN).
    quoteplan_domain: str = "quoteplan.net"
    # Static assets host (logo etc.), usually https://quoteplan.net
    quoteplan_assets_base_url: str = "https://quoteplan.net"
    # Optional Live QA PHP endpoint on QuotePlan server (embed only).
    quoteplan_live_qa_url: str = ""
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


def _normalize_origin(url: str) -> str:
    raw = (url or "").strip().rstrip("/")
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    return raw


def get_quoteplan_origin_urls() -> list[str]:
    """Primary QuotePlan origin then comma-separated fallbacks from .env."""
    s = get_settings()
    out: list[str] = []
    for raw in (s.quoteplan_base_url, s.quoteplan_fallback_urls):
        for part in str(raw or "").split(","):
            origin = _normalize_origin(part)
            if origin and origin not in out:
                out.append(origin)
    return out or ["https://quoteplan.net"]


def get_quoteplan_hosts() -> list[str]:
    """Hostnames for qp_api (e.g. quoteplan.net, quoteplan.in)."""
    from urllib.parse import urlparse

    hosts: list[str] = []
    for origin in get_quoteplan_origin_urls():
        host = urlparse(origin).netloc
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def get_chatbot_public_url() -> str:
    s = get_settings()
    explicit = _normalize_origin(getattr(s, "chatbot_public_url", "") or "")
    if explicit:
        return explicit
    domain = (getattr(s, "quoteplan_domain", None) or "quoteplan.ai").strip()
    return f"https://{domain}" if domain else "https://quoteplan.ai"


def get_public_chatbot_config() -> dict[str, str | list[str]]:
    """Safe public config for frontend embeds (no secrets)."""
    s = get_settings()
    origins = get_quoteplan_origin_urls()
    return {
        "chatbot_public_url": get_chatbot_public_url(),
        "quoteplan_base_url": origins[0],
        "quoteplan_fallback_urls": origins[1:],
        "quoteplan_assets_base_url": _normalize_origin(
            getattr(s, "quoteplan_assets_base_url", None) or "https://quoteplan.net"
        ),
        "quoteplan_live_qa_url": (getattr(s, "quoteplan_live_qa_url", None) or "").strip(),
        "quoteplan_instance_name": (s.quoteplan_instance_name or "usa_test").strip(),
        "quoteplan_domain": (getattr(s, "quoteplan_domain", None) or "quoteplan.ai").strip(),
    }


def get_doc_path() -> Path:
    """Resolve legacy single-document path relative to project root."""
    s = get_settings()
    p = Path(s.doc_path)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p


def get_docs_dir() -> Path:
    """Resolve module docs directory relative to project root."""
    s = get_settings()
    p = Path(s.docs_dir)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p


def get_doc_paths() -> list[Path]:
    """Return sorted list of .docx files to ingest from docs_dir.

    Skips non-content files. Falls back to legacy doc_path if the folder
    has no .docx files but the single file exists.
    """
    docs_dir = get_docs_dir()
    paths: list[Path] = []
    if docs_dir.is_dir():
        skip_names = {
            "00-FORMAT-RULES.docx",  # rules only if ever named .docx
        }
        for p in sorted(docs_dir.glob("*.docx")):
            name = p.name
            if name.startswith("~") or name.startswith("_"):
                continue
            if name in skip_names:
                continue
            if name.lower().startswith("rag_format"):
                continue
            paths.append(p)
    if paths:
        return paths
    # Fallback: single-file legacy path
    single = get_doc_path()
    if single.is_file():
        return [single]
    return []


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
