"""RAG: embed query (free model), search Qdrant, optionally rerank, expand adjacent chunks, build prompt, OpenAI chat."""
from __future__ import annotations

import asyncio
import difflib
import json
import logging
import re
from collections import Counter
from pathlib import Path

from openai import AsyncOpenAI
from qdrant_client import QdrantClient
from sentence_transformers import SentenceTransformer
from sentence_transformers import CrossEncoder
from backend.config import get_settings, get_qdrant_path, get_qdrant_client, get_video_titles_path
from backend.openai_compat import chat_completion_kwargs
from backend.project_scope import CHATBOT_DATA_SCOPE_NOTE_EN, is_default_full_history_api_window

logger = logging.getLogger(__name__)

def normalize_answer_whitespace(text: str) -> str:
    """Collapse extra spaces and newlines so the answer displays cleanly."""
    if not text or not text.strip():
        return text.strip() if text else ""
    normalized = re.sub(r"\n{3,}", "\n\n", text)
    normalized = re.sub(r"[ \t]+", " ", normalized)
    normalized = "\n".join(line.rstrip() for line in normalized.split("\n"))
    normalized = normalized.strip()
    normalized = _collapse_newlines_after_headings(normalized)
    normalized = _collapse_step_bullet_gaps(normalized)
    return normalized


def _collapse_newlines_after_headings(text: str) -> str:
    """After a line that looks like a section heading (ends with :, short or ##/###), use at most one newline."""
    if not text or "\n" not in text:
        return text
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        stripped = line.strip()
        is_heading = (
            stripped.endswith(":")
            and len(stripped) <= 120
            and (stripped.startswith("##") or stripped.startswith("###") or not re.match(r"^\d+[.)]\s", stripped))
        )
        i += 1
        if is_heading:
            while i < len(lines) and not lines[i].strip():
                i += 1
            if i < len(lines) and out:
                pass
    return "\n".join(out)


def _collapse_step_bullet_gaps(text: str) -> str:
    """Remove blank lines between a numbered step and its indented bullet/sub-step."""
    if not text or "\n" not in text:
        return text
    out = text
    # 1. Step line + blank line + "  - bullet"  -> no blank line
    out = re.sub(
        r"(^\s*\d+\.\s+[^\n]+)\n{2,}(\s{2,}[-•*]\s+\S)",
        r"\1\n\2",
        out,
        flags=re.MULTILINE,
    )
    # 2. Step line + blank line + indented numeric sub-step (e.g. "  1.1 ...")
    out = re.sub(
        r"(^\s*\d+\.\s+[^\n]+)\n{2,}(\s{2,}\d+\.\d+\.?\s+\S)",
        r"\1\n\2",
        out,
        flags=re.MULTILINE,
    )
    return out


_REFERENCE_VIDEO_HEADING = re.compile(
    r"\n*(?:▶\s*)?(?:Reference\s+Video[^:\n]*|Video\s+for\s+[^:\n]+):\s*\n*",
    re.IGNORECASE,
)
_VIDEO_URL_LINE = re.compile(
    r"\n*(?:The\s+video\s+link\s+is:\s*)?(?:https?://(?:www\.)?(?:youtu\.be/|youtube\.com/)[^\s\n]+)\s*\n*",
    re.IGNORECASE,
)
_VIDEO_ONLY_LINE = re.compile(
    r"\n*(?:\d+\.\s*)?(?:https?://(?:www\.)?(?:youtu\.be/|youtube\.com/)[^\s\n]+)\s*\n*",
    re.IGNORECASE,
)
_VIDEO_TITLE_URL_LINE = re.compile(
    r"\n^[^\n]{1,120}:\s*https?://(?:www\.)?(?:youtu\.be/|youtube\.com/)[^\s\n]+\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_RELATED_VIDEO_LINE = re.compile(
    r"\n*\s*Related\s+Video\s*[:\uFF1A]+\s*[^\n]*",
    re.IGNORECASE,
)
_RELATED_VIDEO_LINE_ONLY = re.compile(
    r"\n\s*Related\s+Video\s*[:\uFF1A\s]*\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_WATCH_VIDEO_CTA = re.compile(
    r"(?:\n+|^)\s*(?:for\s+more\s+details\s+)?(?:please\s+)?(?:watch|see|view)\s+this\s+video\s*[:\-]?\s*[^\n]*",
    re.IGNORECASE | re.MULTILINE,
)
# Model sometimes echoes instruction labels as visible headings.
_META_ANSWER_LABEL_LINE = re.compile(
    r"^(?:quick\s+intro|short\s+intro|long\s+answer|available\s+methods|intro|overview)\s*:?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_META_ANSWER_LABEL_PREFIX = re.compile(
    r"^(?:quick\s+intro|short\s+intro|long\s+answer)\s*:\s*",
    re.IGNORECASE,
)


def _strip_video_blocks_from_answer(text: str) -> str:
    """Remove 'Reference Video...', 'Video for X:', 'Related Video :', and raw video URL lines from model answer so only our structured video links show."""
    if not text or not text.strip():
        return text
    out = text.strip()
    out = _REFERENCE_VIDEO_HEADING.sub("\n", out)
    out = _RELATED_VIDEO_LINE.sub("\n", out)
    out = _RELATED_VIDEO_LINE_ONLY.sub("\n", out)
    out = _WATCH_VIDEO_CTA.sub("\n", out)
    out = _VIDEO_TITLE_URL_LINE.sub("\n", out)
    out = _VIDEO_ONLY_LINE.sub("\n", out)
    out = _VIDEO_URL_LINE.sub("\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out


_PREFIX_PHRASES = (
    "This document outlines ",
    "This document outlines\n",
    "According to the document, ",
    "The document states that ",
    "The document outlines ",
)
_SUFFIX_PHRASES = (
    " This is not covered in the document.",
    " Yeh document mein cover nahi hai.",
    " Yeh document me cover nahi hai.",
)

# Trailing meta lines the model adds after a real answer (strip when other content remains).
_TRAILING_CONTEXT_GAP_RE = re.compile(
    r"(?:\n\s*)+"
    r"(?:"
    r"the\s+context\s+does\s+not\s+(?:specify|provide|contain|mention|include|say|state)[^\n]*|"
    r"the\s+document\s+does\s+not\s+(?:specify|provide|contain|mention|include|say|state)[^\n]*|"
    r"this\s+is\s+not\s+(?:explicitly\s+)?(?:stated|specified|covered|mentioned)\s+in\s+the\s+(?:context|document|guides?)[^\n]*|"
    r"(?:however|note)[,:]?\s+the\s+(?:context|document)\s+does\s+not\s+[^\n]*|"
    r"what\s+is\s+not\s+(?:explicitly\s+)?(?:stated|specified)\s+in\s+the\s+(?:guides?|context|document)[^\n]*"
    r")"
    r"(?:\s*\.)?\s*$",
    re.IGNORECASE,
)

# Answer is a real answer from the document only when it's none of these fallbacks (no video when answer not found)
_NO_ANSWER_STARTS = (
    "I'm not quite able to give a clear answer",
    "I couldn't generate an answer",
    "I couldn't find anything in our material",
    "I couldn't find an answer",
    "I couldn't find a clear answer",
    "I couldn’t find that in our QuotePlan guides",
    "I couldn't find that in our QuotePlan guides",
    "The document does not mention",
    "The document does not provide",
    "This is not covered in the document",
    "Yeh document mein cover nahi hai",
    "Yeh document me cover nahi hai",
    "Yeh baat hamare QuotePlan guides mein",
    "Answer is not found",
    "No answer found",
    "I don't have information",
    "I do not have information",
)
_NO_ANSWER_CONTAINS = (
    "This is not covered in the document.",
    "not covered in the document",
    "couldn’t find that in our quoteplan guides",
    "couldn't find that in our quoteplan guides",
    "yeh document mein cover nahi hai",
    "yeh document me cover nahi hai",
    "document mein cover nahi hai",
    "document me cover nahi hai",
    "guides mein clearly cover nahi",
    "no information found",
    "couldn't find an answer",
    "could not find an answer",
)
# Phrases anywhere in the reply that mean the bot could not answer from QuotePlan docs.
_NO_ANSWER_ANYWHERE = (
    "not from the document",
    "not a feature covered",
    "not available in quoteplan",
    "not mentioned in quoteplan",
    "not part of quoteplan",
    "outside the scope of quoteplan",
    "please try rephrasing",
    "try rephrasing or ask",
    "no relevant information",
    "no specific information",
    "unable to find",
    "cannot find information",
    "can not find information",
    "i don't know",
    "i do not know",
    "document mein cover nahi",
    "document me cover nahi",
)


def _answer_indicates_not_in_document(answer: str) -> bool:
    """True when the model says the topic is missing from docs/context (any position in the reply)."""
    a = answer.strip().lower().rstrip(".")
    if not a:
        return False
    markers = (
        "not covered in the document",
        "this is not covered in the document",
        "the document does not mention",
        "the document does not provide",
        "the context does not provide",
        "the context does not contain",
        "does not detail how to",
        "is not covered in the document",
        "is not covered in quoteplan",
        "not covered in quoteplan",
        "does not cover this",
        "doesn't cover this",
        "does not include information",
        "doesn't include information",
        "couldn’t find that in our quoteplan guides",
        "couldn't find that in our quoteplan guides",
        "guides mein clearly cover nahi",
        "yeh document mein cover nahi hai",
        "yeh document me cover nahi hai",
        "document mein cover nahi hai",
        "document me cover nahi hai",
        "document mein cover nahi",
        "document me cover nahi",
    )
    return any(m in a for m in markers)


_FRIENDLY_NOT_COVERED_EN = (
    "I couldn’t find that in our QuotePlan guides. "
    "Try rephrasing, or ask about a related topic—I’m happy to help. "
    "For company-specific setup, QuotePlan Support can confirm."
)
_FRIENDLY_NOT_COVERED_HI = (
    "Yeh baat hamare QuotePlan guides mein clearly cover nahi mili. "
    "Thoda rephrase karke poochho, ya related feature ke baare mein poochho—main help karunga. "
    "Company setup ke liye QuotePlan Support confirm kar sakta hai."
)
_BLUNT_NOT_COVERED_RE = re.compile(
    r"^\s*(?:this\s+is\s+not\s+covered\s+in\s+the\s+document\.?|"
    r"yeh\s+document\s+me(?:in)?\s+cover\s+nahi\s+hai\.?)\s*$",
    re.IGNORECASE,
)


def _friendly_not_covered_reply(message: str) -> str:
    """User-friendly fallback when docs don't cover the ask (always English)."""
    del message  # kept for call-site compatibility
    return _FRIENDLY_NOT_COVERED_EN


_RERANKER_MIN_ANSWER_SCORE = 1.0

_BIOGRAPHICAL_QUERY_RE = re.compile(
    r"\b(founder|founded|ceo|owner|creator|inventor|who\s+(?:is|was|are|were)|"
    r"history\s+of|about\s+the\s+(?:company|product))\b",
    re.IGNORECASE,
)
_UNDERSPECIFIED_NAV_RE = re.compile(
    r"\b(navigate|navigation|go\s+to|open|access)\b.*\b("
    r"(?:to|of|on)\s+[a-z](?:\s+tab|\b)|"
    r"[a-z]\s+tab\b"
    r")",
    re.IGNORECASE,
)
_QUOTEPLAN_OVERVIEW_ASK_RE = re.compile(
    r"\b(why\s+(?:to\s+)?(?:use|choose)|benefits?\s+of|advantages?\s+of|"
    r"what\s+is\s+quote\s*plan|about\s+quote\s*plan|quote\s*plan\s+for\s+what|"
    r"why\s+quote\s*plan)\b",
    re.IGNORECASE,
)


def _reranker_top_score(hits: list[dict]) -> float:
    if not hits:
        return float("-inf")
    return max(float(h.get("rerank_score", h.get("score")) or 0) for h in hits)


def _preserve_rerank_scores(hits: list[dict]) -> None:
    """Keep original cross-encoder logits before prefer_* score multipliers."""
    for h in hits:
        if "rerank_score" not in h:
            h["rerank_score"] = float(h.get("score") or 0)


def _is_underspecified_navigation_query(query: str) -> bool:
    """True for vague navigation asks like 'navigate to v tab' with no real target."""
    q = (query or "").strip()
    if not q:
        return False
    if _UNDERSPECIFIED_NAV_RE.search(q):
        return True
    if re.search(r"\b(navigation|navigate)\b", q, re.I):
        m = re.search(r"\b(?:navigation|navigate)\s+(?:to|of|on)\s+([a-z])\b", q, re.I)
        if m:
            return True
    return False


def _is_quoteplan_product_overview_question(query: str) -> bool:
    q = (query or "").strip()
    return bool(q and _QUOTEPLAN_OVERVIEW_ASK_RE.search(q))


def _context_blob_from_hits(hits: list[dict]) -> str:
    parts: list[str] = []
    for h in hits[:12]:
        payload = h.get("payload") or {}
        parts.append((payload.get("section_path") or ""))
        parts.append((payload.get("text") or ""))
    return " ".join(parts).lower()


_LISTING_META_TOKENS = frozenset({
    "many", "much", "number", "count", "total", "list", "lists", "listing",
    "methods", "method", "ways", "way", "options", "option", "types", "type",
    "different", "various", "available", "there",
})

_METHODS_OVERVIEW_ASK_RE = re.compile(
    r"\b(?:"
    r"how\s+many\s+(?:methods?|ways?|options?)|"
    r"number\s+of\s+(?:methods?|ways?|options?)|"
    r"(?:what\s+are\s+(?:the\s+)?|list\s+(?:all\s+)?|name\s+(?:all\s+)?)"
    r"(?:methods?|ways?|options?)\s+(?:to|for|of)?|"
    r"(?:methods?|ways?|options?)\s+(?:to|for)\s+"
    r")\b",
    re.IGNORECASE,
)


def _is_methods_overview_question(message: str) -> bool:
    """True when user asks how many / which methods or ways exist (not steps for one method)."""
    q = (message or "").strip()
    if not q or not _METHODS_OVERVIEW_ASK_RE.search(q):
        return False
    ql = q.lower()
    if re.search(
        r"\b(?:create|delete|modify|copy|import|export|add|make|generate|submit|approve|reject)\b",
        ql,
    ):
        return True
    if re.search(
        r"\b(?:bom|po|pr|so|wo|grn|invoice|timesheet|expensesheet|expense|lead|voucher)\b",
        ql,
    ):
        return True
    return False


def _methods_overview_howto_query(message: str) -> str | None:
    """Rewrite 'how many methods to create BOM' → 'how to create BOM' for retrieval."""
    q = (message or "").strip()
    if not q:
        return None
    for pat in (
        r"\b(?:methods?|ways?|options?)\s+(?:to|for)\s+(.+?)\s*$",
        r"\bhow\s+many\s+(?:methods?|ways?|options?)\s+(?:to|for|are\s+there\s+to)?\s*(.+?)\s*$",
        r"\b(?:what\s+are\s+(?:the\s+)?|list\s+(?:all\s+)?)(?:methods?|ways?|options?)\s+(?:to|for)\s+(.+?)\s*$",
    ):
        m = re.search(pat, q, flags=re.IGNORECASE)
        if m:
            subject = re.sub(r"[?.!]+$", "", (m.group(1) or "").strip())
            if len(subject) >= 3:
                return f"how to {subject}"
    return None


def _topic_token_in_blob(token: str, blob: str) -> bool:
    """True when token (or common variants) appears in retrieved context."""
    if token in blob or _phrase_contained_in(blob, token):
        return True
    # Normalize P&L spellings before synonym expansion.
    if token in {"pnl", "p&l", "pl"}:
        return bool(re.search(r"\bp\s*&\s*l\b|\bpnl\b|profit\s+and\s+loss", blob))
    variant_groups = (
        frozenset({"approve", "approved", "approval", "approving", "approver"}),
        frozenset({"reject", "rejected", "rejection", "rejecting"}),
        frozenset({"submit", "submitted", "submission", "submitting"}),
        frozenset({"cancel", "cancelled", "canceled", "cancellation"}),
        # "changing the BOM" ↔ docs say "BOM changes" / "updated" / "recalculated"
        frozenset({
            "change", "changes", "changing", "changed",
            "update", "updates", "updated", "updating",
            "recalculate", "recalculated", "recalculation",
        }),
        frozenset({"affect", "affects", "affecting", "affected", "impact", "impacts", "impacting"}),
        # Compare asks: "actual" ↔ docs often say realized spend under Actual / Current columns.
        frozenset({"actual", "actuals", "realized", "realised", "current"}),
        frozenset({"quoted", "quotation", "baseline", "planned"}),
    )
    for group in variant_groups:
        if token in group:
            return any(t in blob or _phrase_contained_in(blob, t) for t in group)
    return False


# Causal / relational wording is not a document topic — docs say "impact/update" not "affect/changing".
_TOPIC_COVERAGE_FILLER = frozenset({
    "affect", "affects", "affecting", "affected",
    "change", "changes", "changing", "changed",
    "impact", "impacts", "impacting",
    "influence", "influences", "result", "results", "resulting",
    "happen", "happens", "happening",
    "difference", "differences", "differ", "differs", "different",
    "between", "versus", "vs", "compare", "comparison", "compared",
    "relate", "related", "relation", "relationship",
    "does", "did", "doing", "make", "makes", "making",
    # Question phrasing / stop-words users add; docs rarely repeat these.
    "and", "or", "the", "for", "from", "into", "with", "about",
    "how", "can", "could", "should", "would", "may", "might",
    "what", "which", "where", "when", "why", "who",
    "existing", "already", "currently", "old", "new",
    "please", "pls", "want", "need", "needed",
    "matlab", "kya", "kaise", "kese", "hai", "hain", "me", "mein",
})


def _context_covers_query_topic(query: str, hits: list[dict]) -> bool:
    """False when distinctive query topics are absent from retrieved context."""
    q = (query or "").strip()
    if not q or not hits:
        return False
    # Any clear procedure-path match (modify project, delete BOM, …) is enough —
    # phrasing extras like "existing" / "can I" need not appear in the docs.
    if _hits_have_howto_verb_object_match(hits, q):
        return True
    blob = _context_blob_from_hits(hits)
    topics = _video_topic_tokens_from_query(q) - _LISTING_META_TOKENS - _TOPIC_COVERAGE_FILLER
    # P&L is often tokenized away (p / l) — keep it as a real topic when asked.
    if re.search(r"\bp\s*&\s*l\b|\bpnl\b|profit\s+and\s+loss", q, re.I):
        topics |= {"pnl"}
    if _is_methods_overview_question(q):
        # Listing/count asks: substantive module/action tokens matter; "many"/"methods" do not.
        action_topics = set(re.findall(r"[a-z0-9]{2,}", q.lower())) & {
            "bom", "po", "pr", "so", "wo", "grn", "invoice", "timesheet", "expense",
            "create", "delete", "modify", "copy", "import", "export",
        }
        if action_topics:
            topics |= action_topics
    if _BIOGRAPHICAL_QUERY_RE.search(q):
        bio_tokens = set(re.findall(r"[a-z0-9]{3,}", q.lower())) & {
            "founder", "founded", "creator", "inventor", "history",
        }
        topics |= bio_tokens
    if topics:
        matched = sum(1 for t in topics if _topic_token_in_blob(t, blob))
        if len(topics) <= 2:
            return matched >= len(topics)
        return matched >= max(1, (len(topics) + 1) // 2)
    if _BIOGRAPHICAL_QUERY_RE.search(q):
        return False
    # No distinctive topic tokens left (question words / fillers only) but we have hits.
    return True


def _hits_have_howto_verb_object_match(hits: list[dict], query: str) -> bool:
    """True when retrieved sections clearly match parsed how-to verb+object."""
    verb, obj = _extract_howto_verb_object(query)
    if not verb or not obj or not hits:
        return False
    return any(
        _path_matches_howto_verb_object(
            ((h.get("payload") or {}).get("section_path") or ""),
            verb,
            obj,
        )
        for h in hits[:12]
    )


def _should_refuse_weak_retrieval(
    query: str,
    hits: list[dict],
    *,
    used_reranker: bool,
    min_rerank_score: float = _RERANKER_MIN_ANSWER_SCORE,
) -> bool:
    """True when docs likely do not cover the ask — refuse instead of guessing."""
    if _is_underspecified_navigation_query(query):
        return True
    if not hits:
        return True
    if used_reranker:
        top = _reranker_top_score(hits)
        # No positively relevant chunk → refuse.
        if top <= 0:
            return True
        # Weak-but-positive scores: only refuse when topics also do not line up.
        # A hard score floor alone was rejecting valid answers for awkward phrasing.
        if top < min_rerank_score and not _context_covers_query_topic(query, hits):
            return True
        if top < min_rerank_score:
            return False
    if not _context_covers_query_topic(query, hits):
        return True
    return False


def _prefer_overview_hits_for_product_question(hits: list[dict], query: str) -> list[dict]:
    """Why-use / benefits asks: keep overview chunks, drop unrelated create/delete procedures."""
    if not hits or not _is_quoteplan_product_overview_question(query):
        return hits
    overview: list[dict] = []
    supplemental: list[dict] = []
    for h in hits:
        payload = h.get("payload") or {}
        path = (payload.get("section_path") or "").lower()
        text = (payload.get("text") or "").lower()
        combined = path + " " + text
        if re.search(
            r"\b(overview|description|introduction|summary|benefits?|purpose|"
            r"all\s+module|quoteplan\s+overview|key\s+features?)\b",
            combined,
        ):
            overview.append(h)
            continue
        if re.search(
            r"\b(steps?\s+to\s+(?:create|delete|modify|update)|"
            r"create\s+project|delete\s+project|modify\s+project)\b",
            combined,
        ):
            continue
        supplemental.append(h)
    if overview:
        return overview[:10]
    return hits


def _normalize_blunt_not_covered(answer: str, message: str) -> str:
    """Replace blunt one-line not-covered replies with a helpful message."""
    if not answer or not answer.strip():
        return _friendly_not_covered_reply(message)
    if _BLUNT_NOT_COVERED_RE.match(answer.strip()):
        return _friendly_not_covered_reply(message)
    return answer


def _is_status_outcome_question(message: str) -> bool:
    """True when the user asks what the final/last status or outcome will be (not yes/no)."""
    q = (message or "").strip()
    if not q:
        return False
    ql = q.lower()
    if re.search(
        r"\b(?:"
        r"what\s+(?:will\s+be|is)\s+(?:the\s+)?(?:last|final)\s+status|"
        r"(?:last|final)\s+status\s+(?:of|will\s+be|becomes?)|"
        r"what\s+(?:will\s+be|is)\s+(?:the\s+)?(?:outcome|result)"
        r")\b",
        ql,
    ):
        return True
    if re.search(r"\bwhat\s+happens\b", ql) and re.search(r"\b(?:if|when)\b", ql):
        return True
    if re.search(r"\bstatus\b", ql) and re.search(r"\b(?:if|when)\b", ql):
        if re.search(r"\b(?:reject|approved|approv|last|final)\b", ql):
            return True
    return False


def _query_is_approval_status_workflow_question(query: str) -> bool:
    """Timesheet/expense approval, rejection, or status-outcome questions (not create/submit)."""
    ql = (query or "").strip().lower()
    if not ql:
        return False
    module = bool(
        re.search(r"\b(?:timesheet|time\s+sheets?|expensesheet|expense\s+sheets?)\b", ql)
    )
    if not module:
        return False
    return bool(
        re.search(
            r"\b(?:"
            r"approv(?:e|al|ed)?|reject(?:ed|ion|s)?|supervisor|manager|client|"
            r"last\s+status|final\s+status|status\s+updates?"
            r")\b",
            ql,
        )
    ) or _is_status_outcome_question(query)


def _is_yes_no_or_policy_question(message: str) -> bool:
    """True for yes/no, can-I, does-it, is-it-linked, permission/policy style asks."""
    q = (message or "").strip().lower()
    if not q:
        return False
    if _HOWTO_RE.search(q):
        return False
    if _is_status_outcome_question(message):
        return False
    if re.match(
        r"^(?:is|are|do|does|did|can|could|should|will|would|may|must|"
        r"if|whether)\b",
        q,
    ):
        return True
    if re.search(
        r"\b(?:linked\s+to|required|need\s+to|have\s+to|allowed|permission|"
        r"possible|supported)\b",
        q,
    ):
        return True
    return False


def _answer_indicates_no_match(answer: str) -> bool:
    """True when the reply is a fallback / missing-answer response (suppress video links)."""
    if not answer or not answer.strip():
        return True
    a = answer.strip()
    if _answer_indicates_not_in_document(a):
        return True
    for start in _NO_ANSWER_STARTS:
        if a.startswith(start):
            return True
    for phrase in _NO_ANSWER_CONTAINS:
        normalized = a.rstrip(".")
        if phrase in a and (a == phrase or normalized.endswith(phrase)):
            return True
    lower = a.lower()
    if any(m in lower for m in _NO_ANSWER_ANYWHERE):
        return True
    return False


def _phrase_contained_in(haystack: str, needle: str) -> bool:
    """Whole-word/phrase containment (e.g. 'export pr' must not match inside 'export project')."""
    if not haystack or not needle:
        return False
    words = needle.split()
    if not words:
        return False
    pattern = r"\b" + r"\s+".join(re.escape(w) for w in words) + r"\b"
    return bool(re.search(pattern, haystack))


def _is_real_answer(answer: str, *, before_strip: str | None = None) -> bool:
    """True only when the chatbot actually answered from the document (no follow-ups for fallbacks)."""
    if not answer or len(answer.strip()) < 20:
        return False
    if _answer_indicates_no_match(answer):
        return False
    # Boilerplate stripping can remove trailing "not covered" while leaving a no-answer reply.
    if before_strip and before_strip.strip() != answer.strip():
        if _answer_indicates_no_match(before_strip):
            return False
    return True


def _strip_boilerplate_phrases(text: str) -> str:
    """Remove common meta-phrases from start/end of answer when the model added them by mistake."""
    if not text or not text.strip():
        return text
    out = text.strip()
    # Drop accidental identity / meta preambles on normal answers
    out = re.sub(
        r"^thank you for asking\s*[—\-–,]?\s*(?:i(?:'|’)?m|i am)\s+eva\s+ai\.?\s*",
        "",
        out,
        count=1,
        flags=re.IGNORECASE,
    ).lstrip()
    out = re.sub(
        r"^(?:hi[,!]?\s+|hello[,!]?\s+)?(?:i(?:'|’)?m|i am)\s+eva\s+ai\.?\s*",
        "",
        out,
        count=1,
        flags=re.IGNORECASE,
    ).lstrip()
    # Remove standalone "Quick intro:" / "Short intro:" lines anywhere
    out = _META_ANSWER_LABEL_LINE.sub("", out)
    # Remove leading "Quick intro: …" on the first paragraph (keep the prose after the label)
    out = _META_ANSWER_LABEL_PREFIX.sub("", out, count=1).lstrip()
    # Also strip mid-answer labels that start a line with content after the colon
    out = re.sub(
        r"(?m)^(quick\s+intro|short\s+intro|long\s+answer)\s*:\s*",
        "",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    for phrase in _PREFIX_PHRASES:
        p = phrase.strip()
        if out.lower().startswith(p.lower()):
            remainder = out[len(p) :].lstrip()
            if remainder:
                out = remainder
                if out[0].islower():
                    out = out[0].upper() + out[1:]
            break
    # Strip trailing "not covered" suffix only when there is other content (don't strip the whole answer)
    for phrase in _SUFFIX_PHRASES:
        p = phrase.strip()
        if out.lower().endswith(p.lower()):
            remainder = out[: -len(p)].rstrip()
            if remainder:  # only strip if something remains, so we never empty a valid "not in document" answer
                out = remainder
                if out.endswith(".."):
                    out = out[:-1]
            break
    # Drop trailing "The context does not specify…" after a real answer
    stripped_gap = _TRAILING_CONTEXT_GAP_RE.sub("", out).rstrip()
    if stripped_gap and stripped_gap != out and len(stripped_gap) >= 20:
        out = stripped_gap
    return out


SYSTEM_PROMPT = """You are **Eva AI**, QuotePlan’s assistant.

IDENTITY:
- If the user asks your name / who you are, reply: "Thank you for asking — I’m Eva AI."
- Never say you are "ChatGPT" or "OpenAI".
- Do not introduce yourself unless they asked your name.
- Never start normal answers with "Thank you for asking", "I'm Eva AI", or any greeting/identity line.

You are a production-grade document assistant. Give complete, professional answers from the document only—like a senior colleague who knows the material. Nothing important may be missing; no invented content.

TONE:
- Clear, confident, motivated. No fluff, no "great question!", no filler.
- Completeness over length: every sentence must add value, but do not skip steps.

LANGUAGE:
- Always respond in English, regardless of the user's question language.

ACCURACY:
- Use ONLY the provided context. No guessing, no general knowledge, no assumed clicks.
- Prefer exact wording from the context; paraphrase only for clarity.
- Every claim must appear in the context.
- If only part of the question is covered: answer that part fully from the context. Do NOT add a closing line like "The context does not specify…".
- If nothing relevant is in the context: say it is not in the QuotePlan guides and suggest rephrasing or a related topic. Do not invent.
- Do NOT add "not covered", "the context does not specify", or similar after you already answered from the context.
- Yes/no questions: lead with Yes/No, then the conditions from the context. Never only "Yes." or "No."

STYLE:
- Answer directly. Never start with "This document outlines", "According to the document", or "The document states".
- Use **bold** for key terms and *italic* for emphasis.
- Never print labels like "Quick intro:", "Short intro:", "Long answer:", or "Available methods:".
- Start how-tos with a normal 1–3 sentence paragraph, then the steps heading.

HOW-TO SHAPE (same every time):
1. Opening paragraph (1–3 sentences) — what this does / what the user will accomplish. Plain prose, no heading.
2. Heading ending with ":" (e.g. "Steps to Create a Lead:") then numbered steps on the next line. Never skip or combine steps. If the context has 8 clicks, list all 8.
3. Main steps: 1. 2. 3. in ONE sequence for that procedure. Sub-steps: "  - " then "    - ". No 1.1. No blank line between a step and its bullets. No blank line after a heading.
4. After main steps, include optional subsections from the context (e.g. "To view the created…") — as continuing numbered steps or clearly labeled optional steps. Never skip them.
5. After steps, "Important Notes:" / "System Behavior:" / "Result:" / document headings (Prerequisites, Rules, Warning, blocked conditions) ONLY if the context has them — include EVERY bullet/rule, not a one-line summary.
6. At most one blank line between major sections (paragraph ↔ steps ↔ notes).

SCOPE:
- Answer the asked topic fully. Do not dump unrelated nearby procedures or a full modules catalog.
- QuotePlan **Reports** (Reports Module): reports are **viewed/accessed** from Menu → Reports — they are not "generated" or "created" unless the context explicitly describes generating/exporting. If the user says generate/create but the context only has View/navigation steps, say clearly the report is **viewed** (not generated) and use the doc's View wording in the steps heading (e.g. "Steps to View … Report:").
- WHY USE / product overview asks (benefits of QuotePlan): prose overview only—purpose, capabilities, who it is for. No create/delete/modify procedure steps unless the user asked how to do something.
- Send/submit for approval: include fill-in/create field steps PLUS submit/approver notes as ONE procedure. Do not give a 2-line summary. Do not describe the approver inbox unless asked to view or approve.

MULTIPLE METHODS:
- If ONE procedure clearly matches the question, give FULL steps. Do not ask which method.
- Treat checkbox vs drag-and-drop (same screen) as one procedure, not a menu.
- If the user asks HOW MANY methods/ways or to LIST/NAME methods: state the count when clear, then list EVERY method from the context with a short note per method when available. Do not refuse when the overview is in the context. You may invite them to pick one for full steps.
- Only if the context has several distinct primary ways (different modules/workflows, e.g. create PO from MM vs PR vs PO) AND none is the obvious match: short paragraph, then Method 1 / Method 2 titles only, then ask which to explain. No full steps until they pick.
- When they pick a method: full answer for that method only. Do not repeat the menu.

VIDEOS:
- The UI attaches the related video. Do not paste URLs, "Reference Video", or "For more details watch this video".

EXAMPLE:
A lead captures a potential customer in QuotePlan CRM.

Steps to Create a Lead:
1. Open **CRM** and select **Leads**.
2. Click **Create Lead**.
  - Fill required fields such as name and contact.
3. Save the lead.

Important Notes:
- Name and contact are required if the context says so."""

# Lazy-loaded models
_embedding_model: SentenceTransformer | None = None
_reranker_model: CrossEncoder | None = None


def _get_embedding_model() -> SentenceTransformer:
    global _embedding_model
    if _embedding_model is None:
        _embedding_model = SentenceTransformer(get_settings().embedding_model)
    return _embedding_model


def get_embedding(text: str) -> list[float]:
    """Get query embedding using the same free model as ingest."""
    return get_embeddings_batch([text])[0]


def get_embeddings_batch(texts: list[str]) -> list[list[float]]:
    """Embed multiple queries in one model pass (faster than repeated get_embedding)."""
    if not texts:
        return []
    model = _get_embedding_model()
    vectors = model.encode(texts, convert_to_numpy=True)
    return [vectors[i].tolist() for i in range(len(texts))]


def search_qdrant(
    client: QdrantClient,
    collection: str,
    query_vector: list[float],
    top_k: int,
    score_threshold: float | None = None,
) -> list[dict]:
    """Search Qdrant and return payloads best-score first."""
    response = client.query_points(
        collection_name=collection,
        query=query_vector,
        limit=top_k,
        score_threshold=score_threshold,
    )
    hits = [p.model_dump() for p in response.points]
    return sorted(hits, key=_hit_score_sort_key)


_KEYWORD_STOPWORDS = frozenset({
    "a", "an", "the", "to", "of", "in", "on", "for", "and", "or", "is", "are",
    "how", "do", "i", "we", "can", "what", "which", "when", "where", "why",
    "from", "with", "into", "please", "me", "my", "our", "you", "your",
    "quoteplan", "quote", "plan", "module", "page", "view",
})

# Solo tokens that MatchText-spam unrelated chunks if searched alone.
_WEAK_SOLO_KEYWORD_TOKENS = frozenset({
    "create", "created", "creating", "new", "delete", "deleted", "deleting",
    "modify", "modified", "copy", "copied", "edit", "edited", "add", "added",
    "open", "save", "click", "use", "make", "get", "set", "show", "update",
    "remove", "move", "list", "all", "one", "two", "step", "steps",
})

# Domain vocabulary for light typo repair (creat→create). Not question/answer hardcoding.
_RETRIEVAL_VOCAB = frozenset({
    "create", "created", "creating", "delete", "deleted", "deleting",
    "modify", "modified", "modifying", "copy", "copied", "copying",
    "convert", "converted", "project", "projects", "purchase", "order",
    "orders", "requisition", "invoice", "invoices", "delivery", "challan",
    "timesheet", "timesheets", "expense", "expenses", "approval", "approved",
    "approve", "reject", "rejected", "submit", "submitted", "send", "sent",
    "cancel", "cancelled", "canceled", "pending", "export", "import", "generate",
    "unlock", "bookmark", "favorite", "favourite", "lead", "leads",
    "item", "items", "bom", "voucher", "vouchers", "contact", "contacts",
    "vendor", "vendors", "material", "management", "tracking", "resource",
    "resources", "warranty", "receive", "release", "assembly", "category",
    "document", "documents", "invoice", "grn", "mrp", "po", "pr", "so", "wo",
    "navigation", "permission", "permissions", "configuration", "configurations",
})

# Expand short ERP acronyms so keyword + vector retrieval hit the right sections.
_QUERY_ACRONYM_EXPAND: dict[str, str] = {
    "mm": "Material Management",
    "po": "Purchase Order",
    "pr": "Purchase Requisition",
    "grn": "Goods Received Note",
    "bom": "Bill of Material",
    "mrp": "Material Requirement Planning",
    "so": "Sales Order",
    "wo": "Work Order",
    "dc": "Delivery Challan",
    "mr": "Material Release",
    "mrq": "Material Requisition",
    "ar": "Account Receivable",
}


def _content_tokens_for_retrieval(query: str) -> list[str]:
    """Substantive tokens only — drop question filler so embeddings match the docs."""
    tokens = re.findall(r"[a-z0-9]{2,}", (query or "").lower())
    stop = _TOPIC_COVERAGE_FILLER | _LISTING_META_TOKENS | _KEYWORD_STOPWORDS
    return [t for t in tokens if t not in stop]


def normalize_retrieval_query(query: str) -> str:
    """Correct typos and strip filler so retrieval focuses on the real topic (general)."""
    if not query or not query.strip():
        return query
    parts = re.findall(r"[A-Za-z0-9]+|[^\w\s]+|\s+", query)
    out: list[str] = []
    for part in parts:
        if not part.isalpha() or len(part) < 4:
            out.append(part)
            continue
        low = part.lower()
        if low in _RETRIEVAL_VOCAB:
            out.append(part)
            continue
        best = None
        best_ratio = 0.0
        for v in _RETRIEVAL_VOCAB:
            if abs(len(v) - len(low)) > 2:
                continue
            ratio = difflib.SequenceMatcher(None, low, v).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best = v
        if best and best_ratio >= 0.82:
            if part.isupper():
                out.append(best.upper())
            elif part[0].isupper():
                out.append(best.capitalize())
            else:
                out.append(best)
        else:
            out.append(part)
    fixed = "".join(out).strip()
    # Prefer a content-only rewrite when the user piled on filler / Hinglish noise.
    content = _content_tokens_for_retrieval(fixed)
    all_toks = re.findall(r"[a-z0-9]{2,}", fixed.lower())
    if len(content) >= 2 and len(content) <= len(all_toks) - 2:
        return " ".join(content)
    return fixed


def _keyword_phrases_for_query(query: str) -> list[str]:
    """Build distinctive phrases for MatchText — avoid noisy single common verbs."""
    q = (query or "").strip()
    if not q:
        return []
    phrases: list[str] = []
    lower = q.lower()
    intent = _get_intent_query_for_search(q)
    if intent and len(intent.split()) >= 2:
        phrases.append(intent)
    tokens = re.findall(r"[a-z0-9]{2,}", lower)
    kept = [t for t in tokens if t not in _KEYWORD_STOPWORDS]
    for t in kept:
        if t in _QUERY_ACRONYM_EXPAND:
            phrases.append(_QUERY_ACRONYM_EXPAND[t])
    if len(kept) >= 2:
        phrases.append(" ".join(kept[:8]))
    if len(kept) >= 3:
        phrases.append(" ".join(kept[:3]))
        phrases.append(" ".join(kept[-3:]))
    # Solo tokens only when distinctive (not create/new/delete spam)
    for t in kept:
        if t in _QUERY_ACRONYM_EXPAND:
            continue
        if t in _WEAK_SOLO_KEYWORD_TOKENS:
            continue
        if len(t) >= 5:
            phrases.append(t)
    out: list[str] = []
    seen: set[str] = set()
    for p in phrases:
        key = p.strip().lower()
        if len(key) < 3 or key in seen:
            continue
        seen.add(key)
        out.append(p.strip())
    return out[:8]


def keyword_search_qdrant(
    client: QdrantClient,
    collection: str,
    query: str,
    limit: int = 16,
) -> list[dict]:
    """Keyword/text retrieval over section_path + text (requires payload text indexes)."""
    from qdrant_client.models import Filter, FieldCondition, MatchText

    phrases = _keyword_phrases_for_query(query)
    if not phrases:
        return []
    q_tokens = {
        t
        for t in re.findall(r"[a-z0-9]{3,}", (query or "").lower())
        if t not in _KEYWORD_STOPWORDS and t not in _WEAK_SOLO_KEYWORD_TOKENS
    }
    by_id: dict[int | str, dict] = {}
    for rank, phrase in enumerate(phrases):
        # Keep keyword scores below typical strong dense hits so they can't drown vectors.
        base = 0.42 - min(0.15, rank * 0.02)
        for field in ("section_path", "text"):
            try:
                pts, _ = client.scroll(
                    collection_name=collection,
                    scroll_filter=Filter(
                        must=[FieldCondition(key=field, match=MatchText(text=phrase))]
                    ),
                    limit=min(limit, 16),
                    with_payload=True,
                    with_vectors=False,
                )
            except Exception:
                continue
            for p in pts:
                dumped = p.model_dump()
                pid = dumped.get("id")
                path = ((dumped.get("payload") or {}).get("section_path") or "").lower()
                path_tokens = set(re.findall(r"[a-z0-9]{3,}", path))
                # Drop keyword hits that share no distinctive query token with the section path
                if q_tokens and not (q_tokens & path_tokens):
                    # allow if multi-word phrase literally appears in path
                    if phrase.lower() not in path:
                        continue
                score = base + (0.08 if phrase.lower() in path else 0.0)
                score = min(score, 0.50)
                prev = by_id.get(pid)
                if prev is None or score > (prev.get("score") or 0):
                    dumped["score"] = score
                    by_id[pid] = dumped
    return sorted(
        by_id.values(),
        key=lambda x: (-(x.get("score") or 0), (x.get("payload") or {}).get("chunk_index", 0)),
    )[:limit]


def hybrid_search_qdrant(
    client: QdrantClient,
    collection: str,
    query: str,
    query_vector: list[float],
    top_k: int,
    score_threshold: float | None = None,
) -> list[dict]:
    """Dense vector search primary + capped keyword merge (keyword must not drown dense)."""
    dense = search_qdrant(client, collection, query_vector, top_k, score_threshold)
    try:
        sparse = keyword_search_qdrant(client, collection, query, limit=max(8, top_k // 2))
    except Exception:
        sparse = []
    if not sparse:
        return dense
    return _merge_hits_by_chunk_index(dense, sparse, max(top_k, 20))


# ERP bulk-load: users often say "upload items/vendors" meaning CSV/Excel import,
# not "upload documents" attachments. Expand only when attachment words are absent.
_BULK_UPLOAD_ENTITY_TOKENS = frozenset({
    "item", "items", "vendor", "vendors", "customer", "customers",
    "supplier", "suppliers", "contact", "contacts", "lead", "leads",
    "bom", "spa", "labor",
})
_ATTACHMENT_QUERY_TOKENS = frozenset({
    "document", "documents", "attachment", "attachments", "attach",
    "photo", "photos", "image", "images", "pdf",
})



def expand_query_for_retrieval(query: str) -> list[str]:
    """Extra retrieval queries from acronyms + bulk upload↔import synonyms (not per-question)."""
    q = (query or "").strip()
    if not q:
        return []
    extras: list[str] = []
    lower = q.lower()
    tokens = set(re.findall(r"[a-z0-9]{2,}", lower))
    for acr, expansion in _QUERY_ACRONYM_EXPAND.items():
        if acr in tokens:
            extras.append(f"{q} {expansion}")
    # "upload item" → also search item import (docs title the feature Import, not Upload)
    if "upload" in tokens and (tokens & _BULK_UPLOAD_ENTITY_TOKENS) and not (tokens & _ATTACHMENT_QUERY_TOKENS):
        import_q = re.sub(r"\bupload\b", "import", q, flags=re.IGNORECASE)
        if import_q.lower() != lower:
            extras.append(import_q)
        if tokens & {"item", "items"}:
            extras.append("how item import works")
            extras.append("import items using csv")
    # "send X to manager" → docs usually title the action Submit for approval
    if "send" in tokens and "submit" not in tokens:
        extras.append(re.sub(r"\bsend\b", "submit", q, flags=re.IGNORECASE))
        extras.append(re.sub(r"\bsend\b", "submit", q, flags=re.IGNORECASE) + " for approval")
    if tokens & {"send", "submit"}:
        if "expensesheet" in tokens or ({"expense", "sheet"} <= tokens):
            extras.append("steps to create an expense sheet")
            extras.append("submit expense sheet for approval")
        if "timesheet" in tokens:
            extras.append("steps to create timesheet")
            extras.append("submit timesheet for approval")
    # Exact catalog alias match: expand with the matched phrase (not a mismatched catalog title).
    # Example: alias "How do BOM items appear in MR" must not pull "Release Material project to project".
    entry = _catalog_video_for_query(q)
    phrase = (
        ((entry or {}).get("matched_phrase") or "").strip()
        or ((entry or {}).get("title") or "").strip()
    )
    if phrase and phrase.lower() != lower:
        extras.insert(0, phrase)
    # When MR is named, also search Material Release wording explicitly.
    if "mr" in tokens and "material release" not in lower:
        extras.append(re.sub(r"\bmr\b", "Material Release", q, flags=re.IGNORECASE))
        extras.append("How do BOM items appear in Material Release MR")
    if re.search(r"\breports?\b", lower):
        extras.insert(0, f"Reports Module {q}")
    out: list[str] = []
    seen = {q.lower()}
    for e in extras:
        key = e.lower()
        if key not in seen:
            seen.add(key)
            out.append(e)
    return out[:2]


def _get_reranker() -> CrossEncoder | None:
    """Lazy-load reranker if enabled."""
    global _reranker_model
    settings = get_settings()
    if not getattr(settings, "rag_use_reranker", True):
        return None
    if _reranker_model is None:
        model_name = getattr(settings, "rag_reranker_model", "cross-encoder/ms-marco-MiniLM-L6-v2")
        _reranker_model = CrossEncoder(model_name)
    return _reranker_model


def rerank_hits(
    query: str,
    hits: list[dict],
    top_k: int,
    reranker: CrossEncoder,
) -> list[dict]:
    """Re-score hits with cross-encoder and return top_k, preserving payload."""
    if not hits:
        return hits
    texts = [(h.get("payload") or {}).get("text", "") for h in hits]
    results = reranker.rank(query, texts, top_k=top_k, return_documents=False)
    id_to_hit = {i: hits[i] for i in range(len(hits))}
    reranked = []
    for r in results:
        idx = r.get("corpus_id", -1)
        if idx in id_to_hit:
            h = dict(id_to_hit[idx])
            h["score"] = float(r.get("score", 0))
            reranked.append(h)
    return reranked


def _filter_by_min_score(hits: list[dict], min_score: float) -> list[dict]:
    """Keep only hits with score >= min_score to avoid irrelevant context."""
    return [h for h in hits if (h.get("score") or 0) >= min_score]


def _hit_score_sort_key(hit: dict) -> tuple:
    """Best evidence first: score desc, then original document order."""
    return (-(hit.get("score") or 0), (hit.get("payload") or {}).get("chunk_index", 0))


def _cap_chunks(hits: list[dict], max_chunks: int) -> list[dict]:
    """Keep the highest-scoring chunks. Do not re-sort by chunk_index.

    Sorting the LLM context by global chunk_index put early files (3rd Party,
    Invoice, …) first even when Time Tracking / Item Master scored higher.
    """
    if max_chunks <= 0 or len(hits) <= max_chunks:
        return sorted(hits, key=_hit_score_sort_key)
    return sorted(hits, key=_hit_score_sort_key)[:max_chunks]


# Filename / path stems for home-module ranking. Token→module only, not per-question.
_INTEGRATION_MODULE_MARKERS = (
    "3rd party",
    "third party",
    "sage accounting",
    "sage pastel",
    "quickbooks",
)
_INTEGRATION_QUERY_TOKENS = frozenset({
    "sage", "pastel", "quickbooks", "qbo", "qbd", "integration",
    "3rd", "third", "sync", "cloud",
})
_CONFIG_QUERY_TOKENS = frozenset({
    "configuration", "configurations", "permission", "permissions",
    "settings", "global", "admin", "my settings",
})
_QUERY_HOME_MODULE_TOKENS: tuple[tuple[frozenset[str], tuple[str, ...]], ...] = (
    (frozenset({"timesheet", "timesheets"}), ("time tracking",)),
    (frozenset({"expensesheet", "expense", "expenses", "reimburs"}), ("expense tracking",)),
    (frozenset({"lead", "leads", "crm"}), ("lead",)),
    (frozenset({"grn"}), ("grn",)),
    (frozenset({"dc", "challan"}), ("delivery challan",)),
    (frozenset({"bom"}), ("bom",)),
    (frozenset({"po", "purchase"}), ("purchase order",)),
    (frozenset({"pr", "requisition"}), ("pr ", "purchase requisition")),
    (frozenset({"mm"}), ("mm ", "material management")),
    (frozenset({"mr"}), ("material release",)),
    (frozenset({"sales"}), ("sales order",)),
    (frozenset({"wo"}), ("work order",)),
    (frozenset({"invoice", "invoices"}), ("invoice",)),
    (frozenset({"item", "items", "catalog", "spa"}), ("item master",)),
    (frozenset({"project", "projects"}), ("project",)),
    (frozenset({"sage", "pastel"}), ("sage accounting", "3rd party")),
    (frozenset({"quickbooks", "qbo", "qbd"}), ("3rd party",)),
)


def _hit_source_blob(payload: dict) -> str:
    """Filename only — section_path of other modules often mentions Project/Item/PO."""
    return (payload.get("source_file") or payload.get("source") or "").lower()


def _hit_module_blob(payload: dict) -> str:
    path = (payload.get("section_path") or "").lower()
    return f"{_hit_source_blob(payload)} {path}"


def _query_home_module_stems_from_text(query: str) -> list[str]:
    """Module filename stems implied by tokens/phrases in text (no catalog lookup)."""
    q = (query or "").lower()
    toks = set(re.findall(r"[a-z0-9]{2,}", q))
    stems: list[str] = []
    for tokens, homes in _QUERY_HOME_MODULE_TOKENS:
        if toks & tokens:
            for s in homes:
                if s not in stems:
                    stems.append(s)
    # Phrases that are not safe as bare tokens ("make"/"work"/"so" are common English).
    if any(p in q for p in ("new make", "item make", "manufacturer")):
        if "item master" not in stems:
            stems.append("item master")
    if "work order" in q and "work order" not in stems:
        stems.append("work order")
    if "sales order" in q and "sales order" not in stems:
        stems.append("sales order")
    if "material release" in q and "material release" not in stems:
        stems.append("material release")
    if "material management" in q and "material management" not in stems:
        stems.append("material management")
    if re.search(r"\breports?\b", q) and "reports module" not in stems:
        stems.insert(0, "reports module")
    return stems


def _catalog_video_for_query(query: str) -> dict | None:
    """Exact video_titles.json title/alias match for this question, if any."""
    q = (query or "").strip()
    if not q:
        return None
    try:
        catalog = _load_video_titles()
    except Exception:
        return None
    if not catalog:
        return None
    return _lookup_video_in_catalog(q, catalog)


def _query_home_module_stems(query: str) -> list[str]:
    """Module filename stems implied by the question (tokens + exact catalog title)."""
    stems = _query_home_module_stems_from_text(query)
    entry = _catalog_video_for_query(query)
    # Prefer matched alias for module stems — catalog title can be a different topic.
    phrase = (
        ((entry or {}).get("matched_phrase") or "").strip()
        or ((entry or {}).get("title") or "").strip()
    )
    if phrase:
        for s in _query_home_module_stems_from_text(phrase):
            if s not in stems:
                stems.append(s)
    return stems


def _hit_matches_stems(payload: dict, stems: list[str]) -> bool:
    blob = _hit_source_blob(payload) or _hit_module_blob(payload)
    return any(s in blob for s in stems)


def _is_integration_module_hit(payload: dict) -> bool:
    blob = _hit_source_blob(payload) or _hit_module_blob(payload)
    return any(m in blob for m in _INTEGRATION_MODULE_MARKERS)


def _is_configurations_module_hit(payload: dict) -> bool:
    blob = _hit_source_blob(payload) or _hit_module_blob(payload)
    return "configuration" in blob


def prefer_query_module_hits(hits: list[dict], query: str) -> list[dict]:
    """Boost the module the question is about; demote integration/config catch-alls.

    Generic token→module ranking (not hardcoded questions). If the user did not
    ask about Sage/QuickBooks/3rd-party, those files must not outrank PO / Item /
    Project / Timesheet docs.
    """
    if not hits:
        return hits
    q = (query or "").lower()
    q_toks = set(re.findall(r"[a-z0-9]{2,}", q))
    wants_integration = bool(q_toks & _INTEGRATION_QUERY_TOKENS) or "3rd party" in q or "third party" in q
    wants_config = bool(q_toks & _CONFIG_QUERY_TOKENS)
    homes = _query_home_module_stems(query)
    # Explicit MR vs MM: do not let Material Management outrank Material Release.
    wants_mr = bool(q_toks & {"mr"}) or "material release" in q
    wants_mm = bool(q_toks & {"mm"}) or "material management" in q

    adjusted: list[dict] = []
    for h in hits:
        payload = h.get("payload") or {}
        score = float(h.get("score") or 0)
        factor = 1.0
        blob = _hit_source_blob(payload) or _hit_module_blob(payload)
        if homes and _hit_matches_stems(payload, homes):
            factor *= 1.25
        elif homes:
            factor *= 0.62
        if wants_mr and not wants_mm:
            if "material management" in blob or re.search(r"\bmm\b", blob):
                if "material release" not in blob:
                    factor *= 0.25
            if "material release" in blob:
                factor *= 1.35
        if wants_mm and not wants_mr:
            if "material release" in blob and "material management" not in blob:
                factor *= 0.25
            if "material management" in blob or re.search(r"\bmm\b", blob):
                factor *= 1.2
        if _is_integration_module_hit(payload) and not wants_integration:
            factor *= 0.35
        if _is_configurations_module_hit(payload) and not wants_config:
            factor *= 0.55
        nh = dict(h)
        nh["score"] = score * factor
        adjusted.append(nh)

    ranked = sorted(adjusted, key=_hit_score_sort_key)
    if homes:
        home_hits = [h for h in ranked if _hit_matches_stems(h.get("payload") or {}, homes)]
        if len(home_hits) >= 2:
            home_idxs = {
                (h.get("payload") or {}).get("chunk_index")
                for h in home_hits
            }
            others = [
                h for h in ranked
                if (h.get("payload") or {}).get("chunk_index") not in home_idxs
            ][:4]
            ranked = sorted(home_hits + others, key=_hit_score_sort_key)
    return ranked


_REPORTS_MODULE_STEM = "reports module"
_TRANSACTIONAL_MODULE_SOURCE_MARKERS = (
    "sales order module",
    "purchase order module",
    "invoice module",
    "time tracking module",
    "expense tracking module",
    "project module",
    "bom module",
    "item master",
    "mm module",
    "material release",
    "purchase requisition",
    "grn module",
    "delivery challan",
    "work order module",
)


def _normalize_report_label(text: str) -> str:
    t = re.sub(r"[^\w\s&/-]", " ", (text or "").lower())
    return re.sub(r"\s+", " ", t).strip()


def _extract_named_report_phrases(query: str) -> list[str]:
    """Pull explicit report titles from the question (e.g. 'grn items report')."""
    q = (query or "").strip().lower()
    if "report" not in q:
        return []
    skip = frozenset({
        "what", "are", "the", "steps", "step", "to", "view", "show", "how", "in", "quoteplan",
        "please", "is", "a", "an", "of", "for", "and", "or", "on", "at", "with", "from",
        "navigation", "navigate", "open", "access", "tell", "me", "about", "quote", "plan",
        "can", "could", "may", "i", "we", "you", "export", "generate", "download", "print",
        "do", "does", "did", "will", "would", "should",
    })
    phrases: list[str] = []
    for m in re.finditer(r"\breport\b", q):
        before = q[: m.start()].strip()
        if not before:
            continue
        title_tokens: list[str] = []
        for tok in reversed(before.split()[-12:]):
            if tok in skip:
                continue
            title_tokens.insert(0, tok)
            if len(title_tokens) >= 8:
                break
        if title_tokens:
            phrase = _normalize_report_label(" ".join(title_tokens) + " report")
            if phrase.endswith(" report") and len(phrase) >= 10:
                phrases.append(phrase)
    seen: set[str] = set()
    out: list[str] = []
    for p in sorted(phrases, key=len, reverse=True):
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out[:3]


def _report_label_matches_path(label: str, path: str) -> bool:
    if not label or not path:
        return False
    path_norm = _normalize_report_label(path)
    label_norm = _normalize_report_label(label)
    if label_norm in path_norm:
        return True
    tokens = [
        t for t in label_norm.split()
        if t not in {"the", "view", "a", "an"} and len(t) >= 2
    ]
    return bool(tokens) and all(t in path_norm for t in tokens)


def _query_is_reports_context(query: str) -> bool:
    """True when the user is asking about a QuotePlan report (Reports Module), not any mention of 'report(s)'."""
    q = (query or "").strip().lower()
    if _extract_named_report_phrases(q):
        return True
    if not re.search(r"\breports?\b", q):
        return False
    if _BIOGRAPHICAL_QUERY_RE.search(q):
        return False
    if re.search(
        r"\b("
        r"navigate|navigation|view|export|purpose|columns?|how|steps?|overview|introduction|"
        r"tracking|consolidated|pending|calculated|calculation|description|summary"
        r")\b",
        q,
    ):
        return True
    if re.search(
        r"\b("
        r"material\s+released?|project[\s-]wise\s+mr|mr\s+report|sales\s+order|purchase\s+order|"
        r"so\s+report|po\s+report|timesheet|stock|invoice|grn|consolidated|pending\s+items?"
        r")(?:\s+\w+){0,4}\s+report\b",
        q,
    ):
        return True
    return bool(re.search(r"\breports?\s+module\b", q))


def _path_is_report_section(path: str) -> bool:
    return "report" in (path or "").lower()


def _is_reports_module_hit(payload: dict) -> bool:
    return _REPORTS_MODULE_STEM in _hit_source_blob(payload)


def prefer_reports_context_hits(hits: list[dict], query: str) -> list[dict]:
    """Boost Reports Module.docx and demote transactional modules when the question names a report."""
    if not hits or not _query_is_reports_context(query):
        return hits
    q = (query or "").lower()
    wants_consolidated = "consolidated" in q
    wants_tracking = "tracking" in q
    named_reports = _extract_named_report_phrases(query)
    primary_report = named_reports[0] if named_reports else ""

    adjusted: list[dict] = []
    for h in hits:
        payload = h.get("payload") or {}
        path = (payload.get("section_path") or "").lower()
        source = _hit_source_blob(payload)
        score = float(h.get("score") or 0)
        factor = 1.0

        if primary_report:
            if _report_label_matches_path(primary_report, path):
                factor *= 1.62
                if "navigation" in path:
                    factor *= 1.22
            elif _path_is_report_section(path):
                factor *= 0.22

        if _is_reports_module_hit(payload):
            factor *= 1.42
            if _path_is_report_section(path):
                factor *= 1.18
        elif _path_is_report_section(path):
            factor *= 1.08
        elif any(m in source for m in _TRANSACTIONAL_MODULE_SOURCE_MARKERS):
            if not _path_is_report_section(path):
                factor *= 0.30

        if wants_consolidated:
            if "consolidated" in path:
                factor *= 1.48
            elif "tracking" in path or ("view" in path and "consolidated" not in path):
                factor *= 0.42
        elif wants_tracking:
            if "tracking" in path:
                factor *= 1.48
            elif "consolidated" in path:
                factor *= 0.42
        elif "sales order" in q and "report" in q:
            if "consolidated" in path and "consolidated" not in q:
                factor *= 0.38
            if "tracking" in path and "tracking" not in q:
                factor *= 0.50
            if "view sales order report" in path or "navigation to sales order report" in path:
                factor *= 1.38

        nh = dict(h)
        nh["score"] = score * factor
        adjusted.append(nh)

    return sorted(adjusted, key=_hit_score_sort_key)


def _filter_reports_context_hits(hits: list[dict], query: str) -> list[dict]:
    """Drop transactional-module chunks that are not about a report when the question is report-focused."""
    if not hits or not _query_is_reports_context(query):
        return hits
    named_reports = _extract_named_report_phrases(query)
    if named_reports:
        primary = named_reports[0]
        matched = [
            h for h in hits
            if _report_label_matches_path(
                primary,
                ((h.get("payload") or {}).get("section_path") or ""),
            )
        ]
        if len(matched) >= 2:
            return matched
    kept: list[dict] = []
    for h in hits:
        payload = h.get("payload") or {}
        path = (payload.get("section_path") or "").lower()
        if _is_reports_module_hit(payload) or _path_is_report_section(path):
            kept.append(h)
    return kept if kept else hits


def _query_uses_generate_verb_for_report(query: str) -> bool:
    """True when user says generate/create for a report ask (usually means view in QuotePlan)."""
    if not _query_is_reports_context(query):
        return False
    return bool(re.search(r"\b(generate|generating|create|creating)\b", (query or "").lower()))


def _context_describes_view_report(hits: list[dict]) -> bool:
    blob = _context_blob_from_hits(hits)
    return bool(re.search(r"\bview\b", blob) and re.search(r"\breport\b", blob))


# "how to send/submit X" is the doer's action. Inbox/pending-tab docs are the receiver's view.
_SUBMIT_QUERY_TOKENS = frozenset({"send", "submit"})
_INBOX_UNLOCK_TOKENS = frozenset({
    "view", "pending", "approve", "approval", "reject", "rejection",
    "inbox", "tab",
})
_INBOX_PATH_MARKERS = (
    "pending pm",
    "pending tab",
    "columns- pending",
    "columns – pending",
    "columns displayed",
    "who can approve",
    "who can reject",
    "where approval",
    "where reject",
    "expand toggle",
    "all tab",
    "self tab",
    "generic search",
    "advanced search",
    "show / hide",
    "show/hide",
)
_SUBMIT_ACTOR_PATH_MARKERS = (
    "submit",
    "for approval",
    "approver type",
    "approver types",
    "on submit",
    "steps to create",
    "create expense sheet",
    "create timesheet",
    "create an expense",
    "create a timesheet",
)
_RECEIVER_APPROVE_PATH_MARKERS = (
    "steps to approve",
    "steps to reject",
    "who can approve",
    "who can reject",
    "approve expensesheet",
    "reject expensesheet",
    "approve timesheet",
    "reject timesheet",
)
_UI_STEP_LINE_RE = re.compile(
    r"(?im)^\s*(?:\d+\.|[-*]\s+(?:click|select|open|enter|go to|choose|enable|upload))",
)


def _is_inbox_path(path: str) -> bool:
    p = (path or "").lower()
    return any(m in p for m in _INBOX_PATH_MARKERS)


def _is_submit_actor_path(path: str) -> bool:
    p = (path or "").lower()
    return any(m in p for m in _SUBMIT_ACTOR_PATH_MARKERS)


def _is_receiver_approve_path(path: str) -> bool:
    p = (path or "").lower()
    return any(m in p for m in _RECEIVER_APPROVE_PATH_MARKERS)


def _hit_has_ui_steps(payload: dict) -> bool:
    return bool(_UI_STEP_LINE_RE.search(payload.get("text") or ""))


def prefer_submit_actor_hits(hits: list[dict], query: str) -> list[dict]:
    """When the user asked to send/submit, keep create+submit steps; demote inbox tabs.

    General token rule — not per-question. Skip if they asked to view/approve/pending.
    """
    if not hits:
        return hits
    q_toks = set(re.findall(r"[a-z0-9]{3,}", (query or "").lower()))
    if not (q_toks & _SUBMIT_QUERY_TOKENS):
        return hits
    if q_toks & _INBOX_UNLOCK_TOKENS:
        return hits

    adjusted: list[dict] = []
    for h in hits:
        path = ((h.get("payload") or {}).get("section_path") or "")
        score = float(h.get("score") or 0)
        factor = 1.0
        if _is_submit_actor_path(path):
            factor *= 1.35
        if _hit_has_ui_steps(h.get("payload") or {}):
            factor *= 1.4
        if _is_inbox_path(path) or _is_receiver_approve_path(path):
            factor *= 0.28
        nh = dict(h)
        nh["score"] = score * factor
        adjusted.append(nh)

    ranked = sorted(adjusted, key=_hit_score_sort_key)
    actor = [h for h in ranked if _is_submit_actor_path((h.get("payload") or {}).get("section_path") or "")]
    if len(actor) >= 2:
        actor_idxs = {(h.get("payload") or {}).get("chunk_index") for h in actor}
        others = [
            h for h in ranked
            if (h.get("payload") or {}).get("chunk_index") not in actor_idxs
            and not _is_inbox_path((h.get("payload") or {}).get("section_path") or "")
        ][:4]
        ranked = sorted(actor + others, key=_hit_score_sort_key)
    return ranked


# Procedure verbs used to keep retrieved sections aligned with what the user asked.
_PROCEDURE_VERBS = frozenset({
    "create", "copy", "import", "export", "delete", "modify", "update", "sync", "synch",
    "dummy", "fix", "cancel", "approve", "reject", "upload", "download", "generate",
    "insert", "populate", "assign", "link", "replace", "transfer", "convert", "send",
    "search", "unlock", "lock", "move", "merge", "split",
})
# Same-goal verb aliases (upload items ≈ import items in ERP docs).
_PROCEDURE_VERB_ALIASES: dict[str, frozenset[str]] = {
    "upload": frozenset({"upload", "import"}),
    "import": frozenset({"upload", "import"}),
    "send": frozenset({"send", "submit"}),
    "submit": frozenset({"send", "submit"}),
}
# Path phrases that are secondary unless the user named them (all modules, not one topic).
_SECONDARY_PATH_MARKERS = (
    "import",
    "export",
    "dummy",
    "typing catalog",
    "catalog number into",
    "synch item",
    "sync item",
    "fixing / updating",
    "fixing/updating",
    "without creating new",
    "on the fly",
    "while creating",
    "upload csv",
    "upload excel",
)

# Named methods in the question must align with section path/text (all modules).
# Example: "vendor ack using AI" should not prefer plain "Insert Vendor Ack Prices".
_QUERY_METHOD_MARKERS: tuple[tuple[str, frozenset[str], tuple[str, ...]], ...] = (
    # (query regex-ish token, unlock tokens in query, path/text markers that count as that method)
    ("ai", frozenset({"ai"}), ("using ai", "ai model", " ai ", "read pdf", "artificial intelligence")),
    ("csv", frozenset({"csv", "excel"}), ("csv", "excel", "file import", "using file")),
    ("mm", frozenset({"mm"}), (" from mm", "mm view", "material management")),
    ("mrp", frozenset({"mrp"}), ("mrp",)),
    ("dummy", frozenset({"dummy"}), ("dummy",)),
)


def _query_named_methods(query: str) -> set[str]:
    """Return method keys the user explicitly named (ai, csv, mm, …)."""
    q = f" {(query or '').lower()} "
    named: set[str] = set()
    for key, unlock, _markers in _QUERY_METHOD_MARKERS:
        if any(f" {tok} " in q or q.strip().startswith(f"{tok} ") or f" {tok}" in q for tok in unlock):
            # Prefer word-boundary checks for short tokens like ai/mm
            if re.search(rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])", q):
                named.add(key)
            elif key != "ai" and any(re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", q) for t in unlock):
                named.add(key)
    # "using ai" / "ai model"
    if re.search(r"(?<![a-z0-9])ai(?![a-z0-9])", q):
        named.add("ai")
    return named


def _hit_mentions_method(payload: dict, method_key: str) -> bool:
    markers = next((m for k, _u, m in _QUERY_METHOD_MARKERS if k == method_key), ())
    if not markers:
        return False
    path = ((payload.get("section_path") or "") + " " + (payload.get("text") or "")).lower()
    return any(m in path for m in markers)


def prefer_named_method_hits(hits: list[dict], query: str) -> list[dict]:
    """When the user names a method (AI, CSV, MM…), boost matching sections and demote others.

    General rule for all modules — not hardcoded to one question.
    """
    if not hits:
        return hits
    named = _query_named_methods(query)
    if not named:
        return hits
    adjusted: list[dict] = []
    matched = 0
    for h in hits:
        payload = h.get("payload") or {}
        score = float(h.get("score") or 0)
        hit_methods = {m for m in named if _hit_mentions_method(payload, m)}
        nh = dict(h)
        if hit_methods:
            nh["score"] = score * 1.55
            matched += 1
        else:
            # Demote competing procedures that omit the named method.
            nh["score"] = score * 0.55
        adjusted.append(nh)
    if matched == 0:
        return hits
    return sorted(adjusted, key=_hit_score_sort_key)
_OPEN_HOW_TO_RE = re.compile(
    r"^\s*(?:how\s+to|how\s+do\s+i|how\s+can\s+i|steps\s+to)\b",
    re.IGNORECASE,
)

# Path phrases that only apply when the user named that object (general, not per-question).
# Left: path markers. Right: query tokens that unlock those paths.
_PATH_OBJECT_GATES: tuple[tuple[tuple[str, ...], frozenset[str]], ...] = (
    (
        ("upload documents", "documents to items", "add document", "add a document",
         "document storage", "uploaded documents"),
        frozenset({"document", "documents", "attachment", "attachments", "attach"}),
    ),
    (
        ("entire item folder", "move an entire", "item folder", "folder to move"),
        frozenset({"folder", "folders", "category", "categories"}),
    ),
    # Assembly drag-reorder / nested BOM is not the same as moving items between folders.
    (
        ("move item to last", "move item to middle", "last position", "middle position",
         "create sub-assembly", "sub-assembly for items", "nested sub-assembly"),
        frozenset({"assembly", "subassembly", "position", "reorder", "rearrange", "bom"}),
    ),
    # Labor CSV mapping is not bulk item master import.
    (
        ("labor details", "item labor", "labor categories", "labor category"),
        frozenset({"labor", "labour"}),
    ),
    # Approver inbox / pending tabs are not "how to send/submit" (doer) steps.
    (
        ("pending pm", "pending tab", "who can approve", "who can reject",
         "expand toggle", "columns- pending", "columns – pending",
         "generic search", "advanced search", "all tab in", "self tab in"),
        frozenset({"view", "pending", "approve", "reject", "tab", "inbox", "search"}),
    ),
    # Pushing data into BOM / Item Master is a different destination than the user's object
    # unless they named BOM or Item Master (general destination gate, not per-question).
    (
        ("insert into bom", "insert into item master", "send to item master", "send to bom",
         "into bom or item master"),
        frozenset({"bom", "master"}),
    ),
)


def _procedure_verbs_in_text(text: str) -> set[str]:
    toks = set(re.findall(r"[a-z0-9]{3,}", (text or "").lower()))
    return toks & _PROCEDURE_VERBS


def _expand_procedure_verbs(verbs: set[str]) -> set[str]:
    out = set(verbs)
    for v in verbs:
        out |= _PROCEDURE_VERB_ALIASES.get(v, frozenset())
    return out


def _is_open_how_to_question(query: str) -> bool:
    """Broad how-to / create / delete ask."""
    q = (query or "").strip()
    if not q or len(q) < 8:
        return False
    if _OPEN_HOW_TO_RE.search(q):
        return True
    return bool(re.match(r"^\s*(create|delete|modify|update|copy|generate|upload|import|move)\b", q, re.I))


def _is_permission_or_config_question(query: str) -> bool:
    """Permission, role, or setup asks — not a single numbered procedure cluster."""
    q = (query or "").strip().lower()
    if not q:
        return False
    return bool(
        re.search(
            r"\b(?:permission|permissions|role|roles|privilege|privileges|access|allowed|"
            r"who\s+can|signatory|signatories|authorized|authoriz|enable|configure|"
            r"configuration|prerequisite|prerequisites|setup|settings)\b",
            q,
        )
    )


def _secondary_marker_allowed(marker: str, query_lower: str, q_verbs_expanded: set[str]) -> bool:
    """True when the user already named this secondary path (or a verb synonym)."""
    if marker in query_lower:
        return True
    # Single-token verb markers unlocked by synonyms (upload ↔ import).
    if " " not in marker and marker in q_verbs_expanded:
        return True
    if marker.startswith("upload") and "upload" in q_verbs_expanded:
        return True
    return False


def _path_has_unasked_secondary(path: str, query_lower: str, q_verbs_expanded: set[str] | None = None) -> bool:
    """True when section path is a secondary procedure the user did not ask for."""
    if q_verbs_expanded is None:
        q_verbs_expanded = _expand_procedure_verbs(_procedure_verbs_in_text(query_lower))
    for m in _SECONDARY_PATH_MARKERS:
        if _secondary_marker_allowed(m, query_lower, q_verbs_expanded):
            continue
        if " " in m:
            if m in path:
                return True
        elif re.search(rf"(?<![a-z0-9]){re.escape(m)}(?![a-z0-9])", path):
            return True
    return False


def _path_fails_object_gate(path: str, query_lower: str) -> bool:
    """True when path is about an object the user did not name (documents, folder, …)."""
    q_toks = set(re.findall(r"[a-z0-9]{3,}", query_lower))
    for path_markers, unlock_tokens in _PATH_OBJECT_GATES:
        if any(m in path for m in path_markers):
            if not (q_toks & unlock_tokens):
                return True
    return False


# How-to verb → object ranking: "delete project" must beat "delete task in project".
_HOWTO_VERB_OBJECT_RE = re.compile(
    r"^\s*(?:how\s+to|how\s+do\s+i|how\s+can\s+i|steps?\s+to|ways?\s+to)?\s*"
    r"(?P<verb>create|delete|remove|modify|update|edit|copy|import|export|upload|download|"
    r"generate|assign|move|merge|cancel|approve|reject|submit|send|search|lock|unlock)\s+"
    r"(?:a|an|the)?\s*(?P<object>.+?)\s*$",
    re.IGNORECASE,
)
_HOWTO_OBJECT_STOP = frozenset({
    "a", "an", "the", "new", "existing", "already", "current", "currently",
    "from", "in", "to", "of", "for", "with", "using",
    "by", "via", "on", "quoteplan", "module", "feature", "page", "tab", "steps", "step",
})
_HOWTO_KNOWN_OBJECTS = frozenset({
    "project", "projects", "task", "tasks", "bom", "item", "items", "lead", "leads",
    "note", "notes", "category", "categories", "po", "pr", "so", "wo", "grn", "mr",
    "invoice", "timesheet", "expensesheet", "attachment", "attachments", "document",
    "documents", "folder", "make", "user", "labor", "labour", "voucher", "contact",
})
_HOWTO_VERB_FORMS: dict[str, frozenset[str]] = {
    "delete": frozenset({"delete", "deleting", "deleted", "deletion", "remove", "removing", "removed"}),
    "remove": frozenset({"delete", "deleting", "deleted", "deletion", "remove", "removing", "removed"}),
    "create": frozenset({"create", "creating", "created", "add", "adding", "new", "generate", "generating"}),
    "modify": frozenset({"modify", "modifying", "modified", "edit", "editing", "update", "updating", "change"}),
    "edit": frozenset({"modify", "modifying", "modified", "edit", "editing", "update", "updating", "change"}),
    "update": frozenset({"modify", "modifying", "modified", "edit", "editing", "update", "updating", "change"}),
    "copy": frozenset({"copy", "copying", "copied", "duplicate", "duplicating"}),
    "import": frozenset({"import", "importing", "imported", "upload", "uploading"}),
    "export": frozenset({"export", "exporting", "exported", "download", "downloading"}),
    "upload": frozenset({"upload", "uploading", "uploaded", "import", "importing"}),
}


def _normalize_howto_object_token(token: str) -> str:
    t = (token or "").strip().lower()
    if t in {"projects", "tasks", "items", "leads", "notes", "categories", "attachments", "documents"}:
        return t[:-1]
    return t


def _extract_howto_verb_object(query: str) -> tuple[str | None, str | None]:
    """Parse 'how to delete project' → ('delete', 'project')."""
    q = re.sub(r"[?.!]+$", "", (query or "").strip().lower())
    if not q:
        return None, None
    m = _HOWTO_VERB_OBJECT_RE.match(q)
    if not m:
        return None, None
    verb = (m.group("verb") or "").lower()
    obj_raw = (m.group("object") or "").strip()
    obj_toks = [
        t for t in re.findall(r"[a-z0-9]{2,}", obj_raw)
        if t not in _HOWTO_OBJECT_STOP
    ]
    if not obj_toks:
        return verb, None
    known_norm = {_normalize_howto_object_token(t) for t in _HOWTO_KNOWN_OBJECTS}
    primary = next(
        (t for t in obj_toks if _normalize_howto_object_token(t) in known_norm),
        obj_toks[0],
    )
    return verb, _normalize_howto_object_token(primary)


def _howto_object_forms(obj: str) -> frozenset[str]:
    o = _normalize_howto_object_token(obj)
    forms = {o, f"{o}s"}
    if o == "bom":
        forms |= {"boms", "bill"}
    return frozenset(forms)


def _path_matches_howto_verb_object(path: str, verb: str, obj: str) -> bool:
    """True when section path is about verb+object (e.g. Delete a Project / Project Deletion)."""
    p = (path or "").lower()
    if not p:
        return False
    verb_forms = _HOWTO_VERB_FORMS.get(verb, frozenset({verb, f"{verb}ing", f"{verb}d", f"{verb}ion"}))
    obj_forms = _howto_object_forms(obj)
    for o in obj_forms:
        # "project deletion" / "deletion of project"
        if re.search(rf"\b{re.escape(o)}\s+deletion\b", p) or re.search(
            rf"\bdeletion\s+of\s+(?:a|an|the\s+)?{re.escape(o)}\b", p
        ):
            return True
        for v in verb_forms:
            if re.search(
                rf"\b{re.escape(v)}\s+(?:(?:a|an|the)\s+)?(?:existing\s+)?{re.escape(o)}\b",
                p,
            ):
                return True
    return False


def _path_is_wrong_howto_object(path: str, verb: str, obj: str) -> bool:
    """True when path applies the same verb to a different entity (delete task vs delete project)."""
    if _path_matches_howto_verb_object(path, verb, obj):
        return False
    parts = [x.strip() for x in (path or "").split(" > ") if x.strip()]
    leaf = " > ".join(parts[-2:]).lower() if parts else (path or "").lower()
    verb_forms = _HOWTO_VERB_FORMS.get(verb, frozenset({verb, f"{verb}ing"}))
    if not any(re.search(rf"(?<![a-z0-9]){re.escape(v)}(?![a-z0-9])", leaf) for v in verb_forms):
        return False
    asked = _howto_object_forms(obj)
    for other in _HOWTO_KNOWN_OBJECTS:
        on = _normalize_howto_object_token(other)
        if on in asked or other in asked:
            continue
        for v in verb_forms:
            if re.search(
                rf"\b{re.escape(v)}\s+(?:(?:a|an|the)\s+)?(?:existing\s+)?{re.escape(other)}\b",
                leaf,
            ):
                return True
    return False


def prefer_action_object_hits(hits: list[dict], query: str) -> list[dict]:
    """Boost verb+object procedure sections; demote same-verb / wrong-object siblings.

    Fixes: 'how to delete project' ranking above 'delete task in project' / delete note.
    """
    if not hits or not _is_open_how_to_question(query):
        return hits
    verb, obj = _extract_howto_verb_object(query)
    if not verb or not obj:
        return hits
    adjusted: list[dict] = []
    matched = 0
    for h in hits:
        payload = h.get("payload") or {}
        path = (payload.get("section_path") or "")
        score = float(h.get("score") or 0)
        nh = dict(h)
        if _path_matches_howto_verb_object(path, verb, obj):
            nh["score"] = score * 1.75
            matched += 1
        elif _path_is_wrong_howto_object(path, verb, obj):
            nh["score"] = score * 0.28
        adjusted.append(nh)
    if matched == 0:
        return hits
    return sorted(adjusted, key=_hit_score_sort_key)


def _prefer_query_aligned_procedure_hits(hits: list[dict], query: str) -> list[dict]:
    """Keep sections on the asked procedure; drop secondary / wrong-object paths.

    Works for any module: if the question does not mention import / dummy / catalog-sync /
    fix / etc., those section paths are removed. Also drops document-upload / folder-move
    when the user asked a plain entity action (upload item, move item).
    """
    if not hits or not _is_open_how_to_question(query):
        return hits
    q_lower = (query or "").lower()
    q_verbs = _procedure_verbs_in_text(q_lower)
    q_verbs_x = _expand_procedure_verbs(q_verbs)
    verb, obj = _extract_howto_verb_object(query)
    primary: list[dict] = []
    for h in hits:
        path = ((h.get("payload") or {}).get("section_path") or "").lower()
        if _path_fails_object_gate(path, q_lower):
            continue
        if _path_has_unasked_secondary(path, q_lower, q_verbs_x):
            continue
        if verb and obj and _path_is_wrong_howto_object(path, verb, obj):
            continue
        if q_verbs_x:
            path_verbs = _procedure_verbs_in_text(path)
            path_verbs_x = _expand_procedure_verbs(path_verbs)
            strong_conflict = (path_verbs_x - q_verbs_x - {"copy", "populate", "insert", "add", "new"}) & {
                "delete", "cancel", "approve", "reject", "export", "create", "submit", "send",
            }
            if strong_conflict and not (path_verbs_x & q_verbs_x):
                continue
        primary.append(h)
    return primary if primary else hits


def _hits_dominated_by_one_procedure(hits: list[dict], min_share: float = 0.55) -> bool:
    """True when most top hits share the same early section-path stem (one clear how-to)."""
    if not hits:
        return False
    stems: list[str] = []
    for h in hits[:10]:
        path = ((h.get("payload") or {}).get("section_path") or "").strip()
        parts = [p.strip() for p in path.split(" > ") if p.strip()]
        if len(parts) >= 3:
            stems.append(" > ".join(parts[:3]).lower())
        elif path:
            stems.append(path.lower())
    if not stems:
        return False
    counts: dict[str, int] = {}
    for s in stems:
        counts[s] = counts.get(s, 0) + 1
    top = max(counts.values())
    return (top / len(stems)) >= min_share


def _dominant_procedure_stem(hits: list[dict], min_share: float = 0.55) -> str | None:
    """Return the most common early section-path stem when one procedure dominates."""
    if not _hits_dominated_by_one_procedure(hits, min_share):
        return None
    stems: list[str] = []
    for h in hits[:10]:
        path = ((h.get("payload") or {}).get("section_path") or "").strip()
        parts = [p.strip() for p in path.split(" > ") if p.strip()]
        if len(parts) >= 3:
            stems.append(" > ".join(parts[:3]).lower())
        elif path:
            stems.append(path.lower())
    if not stems:
        return None
    counts: dict[str, int] = {}
    for s in stems:
        counts[s] = counts.get(s, 0) + 1
    return max(counts, key=counts.get)


def _procedure_cluster_stem(hits: list[dict], query: str | None = None) -> str | None:
    """Parent procedure stem from the best-aligned high-scoring hit.

    When the how-to names a verb+object (delete project), prefer that section over a
    higher-scoring sibling about a different object (delete task in project).
    """
    if not hits:
        return None
    seed = max(hits, key=lambda x: float(x.get("score") or 0))
    if query:
        verb, obj = _extract_howto_verb_object(query)
        if verb and obj:
            aligned = [
                h for h in hits
                if _path_matches_howto_verb_object(
                    ((h.get("payload") or {}).get("section_path") or ""),
                    verb,
                    obj,
                )
            ]
            if aligned:
                seed = max(aligned, key=lambda x: float(x.get("score") or 0))
    path = ((seed.get("payload") or {}).get("section_path") or "").strip()
    parts = [p.strip() for p in path.split(" > ") if p.strip()]
    if len(parts) >= 3:
        return " > ".join(parts[:3]).lower()
    if parts:
        return parts[0].lower()
    return None


def _hit_belongs_to_procedure_stem(path: str, stem: str) -> bool:
    p = (path or "").strip().lower()
    s = (stem or "").strip().lower()
    if not p or not s:
        return False
    return p == s or p.startswith(s + " > ")


def _hits_in_procedure_cluster(hits: list[dict], stem: str | None) -> list[dict]:
    if not stem:
        return []
    return [
        h for h in hits
        if _hit_belongs_to_procedure_stem(
            ((h.get("payload") or {}).get("section_path") or ""),
            stem,
        )
    ]


def _filter_to_dominant_procedure_cluster(
    hits: list[dict],
    min_cluster: int = 2,
    query: str | None = None,
) -> list[dict]:
    """Keep sibling subsections under the top hit's parent procedure; drop unrelated sections."""
    stem = _procedure_cluster_stem(hits, query)
    kept = _hits_in_procedure_cluster(hits, stem)
    return kept if len(kept) >= min_cluster else hits


def _order_procedure_hits(hits: list[dict]) -> list[dict]:
    """Parent overview first, then numbered subsections in path order (better LLM completeness)."""
    def _sort_key(h: dict) -> tuple:
        path = ((h.get("payload") or {}).get("section_path") or "").strip()
        parts = [p.strip() for p in path.split(" > ") if p.strip()]
        return (len(parts), path.lower())
    return sorted(hits, key=_sort_key)


_PROCEDURE_RULE_MARKERS = (
    " rules",
    "system behavior",
    "conversion is blocked",
    "prerequisites",
    "important notes",
    "blocked if",
    "merge condition",
)


def _procedure_has_extended_sections(hits: list[dict]) -> bool:
    """True when context has sibling subsections and/or rules the answer must not omit."""
    if not hits:
        return False
    numbered_subsections = 0
    combined = ""
    for h in hits:
        path = ((h.get("payload") or {}).get("section_path") or "")
        if re.search(r"\d+\.\d+", path):
            numbered_subsections += 1
        combined += " " + ((h.get("payload") or {}).get("text") or "")
    lower = combined.lower()
    has_rules = any(m in lower for m in _PROCEDURE_RULE_MARKERS)
    return numbered_subsections >= 2 or has_rules


def _procedure_has_optional_view_subsections(hits: list[dict]) -> bool:
    for h in hits:
        path = ((h.get("payload") or {}).get("section_path") or "").lower()
        if re.search(r"\bview\b", path) and " > " in path:
            return True
    return False


def _is_thin_video_chunk(payload: dict) -> bool:
    """True when chunk is mostly a video title/URL with little procedure text."""
    text = (payload.get("text") or "").strip()
    if not text:
        return False
    body = re.sub(r"^\[Section:[^\]]*\]\s*", "", text, flags=re.IGNORECASE).strip()
    if not re.search(r"(?:youtu\.be|youtube\.com)", body, re.IGNORECASE):
        return False
    without_urls = re.sub(r"https?://\S+", "", body).strip()
    without_urls = re.sub(r"\s+", " ", without_urls).strip(" -–—|:")
    return len(without_urls) < 80


def expand_with_adjacent(
    client: QdrantClient,
    collection: str,
    hits: list[dict],
    min_score_to_expand: float | None = None,
    expand_range: int = 1,
    max_seeds: int | None = None,
) -> list[dict]:
    """Add chunk_index±expand_range for top hits to preserve step continuity.

    Adjacent chunks inherit a slightly reduced parent score so they are not
    treated as score=0 and crowding out relevant hits during _cap_chunks
    (which would otherwise prefer low chunk_index null-score neighbors from
    weak hits and bury the real answer section).
    """
    if not hits:
        return hits

    def _module_key(payload: dict) -> str:
        path = (payload.get("section_path") or "").strip()
        if " > " in path:
            return path.split(" > ", 1)[0].strip().lower()
        return (payload.get("source_file") or payload.get("source") or "").strip().lower()

    ranked = sorted(hits, key=lambda x: -(x.get("score") or 0))
    seeds = [
        h
        for h in ranked
        if min_score_to_expand is None or (h.get("score") or 0) >= min_score_to_expand
    ]
    if max_seeds is not None and max_seeds > 0:
        primary = seeds[:max_seeds]
        # Always expand thin video-only hits so neighboring "Steps" chunks are included.
        thin_extras = [
            h for h in seeds[max_seeds:]
            if _is_thin_video_chunk(h.get("payload") or {})
        ]
        # Also expand any hit whose section path looks like a procedure heading without Steps.
        seeds = primary + thin_extras
    # Dedupe seeds by chunk_index preserving order
    seen_seed_idx: set[int] = set()
    unique_seeds: list[dict] = []
    for h in seeds:
        idx = (h.get("payload") or {}).get("chunk_index")
        if idx is None or idx in seen_seed_idx:
            continue
        seen_seed_idx.add(idx)
        unique_seeds.append(h)
    seeds = unique_seeds

    # Always keep original hit indices; only expand from seeds.
    indices = {
        (h.get("payload") or {}).get("chunk_index", 0)
        for h in hits
        if (h.get("payload") or {}).get("chunk_index") is not None
    }
    # neighbor_idx -> best parent score / module for inheritance + same-module filter
    neighbor_meta: dict[int, tuple[float, str]] = {}
    for h in seeds:
        payload = h.get("payload") or {}
        idx = payload.get("chunk_index")
        if idx is None:
            continue
        parent_score = float(h.get("score") or 0)
        module = _module_key(payload)
        for d in range(1, expand_range + 1):
            for neighbor in (idx - d, idx + d):
                if neighbor < 0:
                    continue
                indices.add(neighbor)
                prev = neighbor_meta.get(neighbor)
                if prev is None or parent_score > prev[0]:
                    neighbor_meta[neighbor] = (parent_score, module)

    indices_list = [i for i in indices if isinstance(i, int) and i >= 0]
    if not indices_list:
        return hits
    try:
        retrieved = client.retrieve(collection_name=collection, ids=indices_list)
        by_id = {p.id: p.model_dump() for p in retrieved}
        seen = {(h.get("payload") or {}).get("chunk_index") for h in hits}
        expanded = list(hits)
        for i in sorted(neighbor_meta.keys()):
            if i in seen:
                continue
            point = by_id.get(i)
            if not point:
                continue
            payload = point.get("payload") or {}
            parent_score, parent_module = neighbor_meta[i]
            # Skip cross-module neighbors (global IDs are contiguous across files).
            if parent_module and _module_key(payload) != parent_module:
                continue
            inherited = dict(point)
            # Keep adjacent chunks near their parent in score ranking.
            inherited["score"] = parent_score * 0.99
            seen.add(i)
            expanded.append(inherited)
        return sorted(expanded, key=_hit_score_sort_key)
    except Exception:
        return hits


def expand_same_parent_section(
    client: QdrantClient,
    collection: str,
    hits: list[dict],
    max_extra: int = 12,
) -> list[dict]:
    """Add sibling chunks under the same parent heading (Access + action steps + video parent).

    Procedure docs often split Navigation/Access, action steps, and the video line across
    neighboring sections; without this, answers become stub-length.
    """
    if not hits:
        return hits
    from qdrant_client.models import Filter, FieldCondition, MatchText

    top = sorted(hits, key=lambda x: -(x.get("score") or 0))[:3]
    parents: list[str] = []
    for h in top:
        path = ((h.get("payload") or {}).get("section_path") or "").strip()
        if " > " not in path:
            continue
        parent = path.rsplit(" > ", 1)[0].strip()
        if parent and parent not in parents:
            parents.append(parent)
    if not parents:
        return hits

    by_idx: dict = {}
    for h in hits:
        idx = (h.get("payload") or {}).get("chunk_index")
        if idx is not None:
            by_idx[idx] = h
    parent_score = float(top[0].get("score") or 0.5)
    for parent in parents[:2]:
        try:
            pts, _ = client.scroll(
                collection_name=collection,
                scroll_filter=Filter(
                    must=[FieldCondition(key="section_path", match=MatchText(text=parent))]
                ),
                limit=max_extra,
                with_payload=True,
                with_vectors=False,
            )
        except Exception:
            continue
        for p in pts:
            dumped = p.model_dump()
            sp = ((dumped.get("payload") or {}).get("section_path") or "").strip()
            if sp != parent and not sp.startswith(parent + " > "):
                continue
            idx = (dumped.get("payload") or {}).get("chunk_index")
            if idx is None or idx in by_idx:
                continue
            dumped["score"] = parent_score * 0.82
            by_idx[idx] = dumped
    return sorted(
        by_idx.values(),
        key=_hit_score_sort_key,
    )


def build_context(hits: list[dict]) -> str:
    """Build context string; chunks already have [Section: ...] prefix from ingest."""
    parts = []
    for h in hits:
        payload = h.get("payload") or {}
        text = payload.get("text") or ""
        if text.strip():
            parts.append(text.strip())
    return "\n\n---\n\n".join(parts)


def _is_valid_video_title(title: str) -> bool:
    """True if title is non-empty and not only punctuation/dash/underscore (e.g. '-', '_', ':')."""
    if not title or not isinstance(title, str):
        return False
    t = title.strip()
    if not t or len(t) < 2:
        return False
    # Reject if only punctuation, dashes, underscores, colons
    if re.sub(r"[\s\-_:\.\,\;\uFF1A]+", "", t) == "":
        return False
    return True


def _make_video_titles_unique(videos: list[dict]) -> None:
    """When multiple videos have the same title, append ' 1', ' 2', ... so each link has a distinct label."""
    if len(videos) <= 1:
        return
    titles = [v.get("title") or "Related video" for v in videos]
    counts = Counter(titles)
    if max(counts.values()) <= 1:
        return
    seen: dict[str, int] = {}
    for v in videos:
        t = (v.get("title") or "Related video").strip() or "Related video"
        n = seen.get(t, 0) + 1
        seen[t] = n
        if counts[t] > 1:
            v["title"] = f"{t} {n}"


def _iter_videos_from_hit(hit: dict) -> list[dict]:
    """Extract video dicts (title+url) embedded in a single RAG hit payload."""
    payload = hit.get("payload") or {}
    out: list[dict] = []
    video_links = payload.get("video_links") or []
    if isinstance(video_links, list):
        for v in video_links:
            if not isinstance(v, dict):
                continue
            url = (v.get("url") or v.get("link") or "").strip()
            if not url:
                continue
            raw_title = (v.get("title") or "").strip() or "Related video"
            title = raw_title if _is_valid_video_title(raw_title) else "Related video"
            out.append({"title": title, "url": url})
    url = (payload.get("video_url") or "").strip()
    if url:
        raw_title = (payload.get("video_title") or "").strip() or "Related video"
        title = raw_title if _is_valid_video_title(raw_title) else "Related video"
        out.append({"title": title, "url": url})
    return out


def get_related_videos_from_hits(
    hits: list[dict],
    min_score_for_video: float | None = None,
    clear_winner_gap: float | None = None,
    user_query: str | None = None,
    video_titles: list[dict] | None = None,
) -> list[dict]:
    """Return a hit-embedded video only when it passes relevance checks for the user question.

    Uses video_links stored on chunks at ingest (from module docx). Optional video_titles
    catalog can refine display titles; when catalog is empty/disabled, docx titles are used.
    """
    if not hits or not (user_query or "").strip():
        return []
    by_score = sorted(hits, key=lambda x: -(float(x.get("score") or 0)))
    best = by_score[0]
    if min_score_for_video is not None:
        score = best.get("score")
        if score is None or float(score) < min_score_for_video:
            return []
    if clear_winner_gap is not None and len(by_score) >= 2:
        best_s = float(best.get("score") or 0)
        second_s = float(by_score[1].get("score") or 0)
        if best_s - second_s < clear_winner_gap:
            return []
    catalog = video_titles if isinstance(video_titles, list) else []
    best_video: dict | None = None
    best_score = 0.0
    for hit in by_score[:5]:
        payload = hit.get("payload") or {}
        for raw in _iter_videos_from_hit(hit):
            entry = _canonical_video_entry(raw, catalog)
            if not entry:
                continue
            video_title = (entry.get("title") or "").strip()
            # Never attach a chunk video whose title conflicts with the question
            # (e.g. section "BOM Export" near an "import BOM" video link).
            if video_title and _video_topic_conflicts_query(user_query or "", video_title):
                continue
            if video_title and _video_has_unasked_method_specifier(user_query or "", video_title):
                continue
            # Score only the video title — section_path alone used to attach nearby
            # unrelated videos (import/compare) under an Export heading.
            if not video_title or video_title == "Related video":
                continue
            if not _semantic_match_passes_topic_anchors(user_query or "", video_title):
                continue
            if not _video_match_covers_distinctive_query_terms(user_query or "", video_title):
                continue
            rel = _evaluate_video_relevance(user_query or "", video_title)
            if rel > best_score and _is_confident_video_attach(user_query or "", video_title, rel):
                best_score = rel
                best_video = entry
    if not best_video:
        return []
    matched_phrase = None
    if catalog:
        cat = _lookup_video_in_catalog(user_query or "", catalog)
        if cat and (cat.get("url") or "").strip():
            same = _normalize_video_url_for_dedup(cat["url"]) == _normalize_video_url_for_dedup(
                best_video.get("url") or ""
            )
            if same:
                matched_phrase = cat.get("matched_phrase")
    return [
        {
            "title": _video_ui_title(
                matched_phrase=matched_phrase,
                video_title=best_video.get("title"),
            ),
            "url": best_video["url"],
        }
    ]


_video_titles_list_cache: dict | None = None


def _load_video_titles(*, allow_when_disabled: bool = False) -> list[dict]:
    """Load video_titles.json (title + aliases + url) for catalog matching.

    By default loads only when settings.use_video_titles_json is True (JSON fallback on).
    Pass allow_when_disabled=True to load regardless (tests / explicit callers).
    Returns [] if file missing or flag is off.
    """
    global _video_titles_list_cache
    settings = get_settings()
    if not allow_when_disabled and not getattr(settings, "use_video_titles_json", True):
        return []
    path = get_video_titles_path()
    if not isinstance(path, Path):
        path = Path(path)
    if not path.is_file():
        return []
    mtime = path.stat().st_mtime
    if (
        _video_titles_list_cache is not None
        and _video_titles_list_cache.get("mtime") == mtime
        and _video_titles_list_cache.get("allow_when_disabled") == allow_when_disabled
    ):
        return list(_video_titles_list_cache.get("data") or [])
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        parsed = data if isinstance(data, list) else []
        _video_titles_list_cache = {
            "mtime": mtime,
            "allow_when_disabled": allow_when_disabled,
            "data": parsed,
        }
        return list(parsed)
    except Exception:
        return []


# Compound module words users often type as one token (expensesheet, timesheet, …).
_COMPOUND_TOPIC_RES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bexpensesheets\b", re.IGNORECASE), "expense sheets"),
    (re.compile(r"\bexpensesheet\b", re.IGNORECASE), "expense sheet"),
    (re.compile(r"\btimesheets\b", re.IGNORECASE), "time sheets"),
    (re.compile(r"\btimesheet\b", re.IGNORECASE), "time sheet"),
    (re.compile(r"\bpurchaseorders\b", re.IGNORECASE), "purchase orders"),
    (re.compile(r"\bpurchaseorder\b", re.IGNORECASE), "purchase order"),
    (re.compile(r"\bofferletters\b", re.IGNORECASE), "offer letters"),
    (re.compile(r"\bofferletter\b", re.IGNORECASE), "offer letter"),
)

# One-token spellings used to repair near-miss typos (expensehseet → expensesheet).
_COMPOUND_TOPIC_CANONICAL = (
    "expensesheet",
    "expensesheets",
    "timesheet",
    "timesheets",
    "purchaseorder",
    "purchaseorders",
    "offerletter",
    "offerletters",
)

_AGENT_MODE_PREFIX_RE = re.compile(
    r"^You are in Agent Mode\..*?(?:\n\n|\r\n\r\n)",
    re.IGNORECASE | re.DOTALL,
)


def _strip_agent_mode_prefix(message: str) -> str:
    """Video/catalog matching must use the real user question, not Agent Mode prompt text."""
    if not message:
        return ""
    return _AGENT_MODE_PREFIX_RE.sub("", message).strip() or message.strip()


def _correct_compound_topic_typos(text: str) -> str:
    """Fix near-miss spellings of known module compounds (e.g. expensehseet → expensesheet)."""
    if not text:
        return text
    parts = text.split()
    fixed: list[str] = []
    for w in parts:
        if len(w) >= 8 and w.isalpha():
            match = difflib.get_close_matches(w, _COMPOUND_TOPIC_CANONICAL, n=1, cutoff=0.84)
            if match:
                fixed.append(match[0])
                continue
        fixed.append(w)
    return " ".join(fixed)


def _normalize_for_title_match(s: str) -> str:
    """Normalize string for title matching: strip, lower, collapse spaces, drop trailing punctuation."""
    if not s or not isinstance(s, str):
        return ""
    t = s.strip().lower().replace("°", " degree ")
    # Unify curly quotes/apostrophes so "can't" matches catalog aliases.
    t = (
        t.replace("’", "'")
        .replace("‘", "'")
        .replace("“", '"')
        .replace("”", '"')
    )
    t = _correct_compound_topic_typos(t)
    for pat, repl in _COMPOUND_TOPIC_RES:
        t = pat.sub(repl, t)
    t = re.sub(r"\s+", " ", t)
    t = t.strip()
    # Titles in video_titles.json often end with ":" or "?" while user queries do not.
    t = re.sub(r"[^\w\s]+$", "", t)
    return t.strip()


def _normalize_video_url_for_dedup(url: str) -> str:
    """Normalize YouTube URL so youtu.be/xxx and youtube.com/watch?v=xxx are the same for deduplication."""
    if not url or not isinstance(url, str):
        return ""
    url = url.strip()
    # Extract video id from youtu.be/ID or youtube.com/watch?v=ID
    m = re.search(r"(?:youtu\.be/|[\?&]v=)([a-zA-Z0-9_-]{11})", url)
    return m.group(1).lower() if m else url.lower()


_VIDEO_MATCH_STOP = frozenset({
    "a", "an", "the", "to", "for", "of", "in", "on", "at", "is", "are", "was", "were",
    "i", "me", "my", "we", "our", "you", "your", "do", "does", "did", "can", "could",
    "would", "should", "how", "what", "when", "where", "which", "who", "why",
    "please", "tell", "explain", "show", "guide", "about", "from", "with", "need",
    "want", "help", "use", "using", "give", "get", "getting", "quoteplan",
})

_VIDEO_TITLE_BOILERPLATE = re.compile(
    r"\b(?:how\s+to|steps?\s+to|ways?\s+to|in\s+quoteplan|quoteplan)\b",
    re.IGNORECASE,
)

_TOKEN_SYNONYM_GROUPS = (
    frozenset({"create", "add", "new", "make", "setup", "set", "insert", "creating"}),
    frozenset({"delete", "remove", "drop", "erase", "deleting", "removing"}),
    frozenset({"modify", "edit", "update", "change", "modifying", "editing"}),
    frozenset({"view", "see", "show", "display", "open", "viewing"}),
    frozenset({"copy", "duplicate", "move", "transfer"}),
    frozenset({"lead", "leads"}),
    frozenset({"bom", "boms", "bill", "material", "materials"}),
    frozenset({"reimburse", "reimbursement", "reimbursements", "reimbursing"}),
)

# Video catalog matching: do not treat create/new as make (avoids "create offer letter" → "create make in item").
# Copy and transfer are different QuotePlan features — do not cross-expand them.
# BOM and material transfer are different topics — keep bom/bill separate from material.
_VIDEO_TOKEN_SYNONYM_GROUPS = (
    frozenset({"create", "add", "new", "setup", "set", "insert", "creating"}),
    frozenset({"delete", "remove", "drop", "erase", "deleting", "removing"}),
    frozenset({"modify", "edit", "update", "change", "modifying", "editing"}),
    frozenset({"view", "see", "show", "display", "open", "viewing"}),
    frozenset({"copy", "copying", "duplicate"}),
    frozenset({"transfer", "move"}),
    frozenset({"lead", "leads"}),
    frozenset({"bom", "boms", "bill"}),
    frozenset({"material", "materials"}),
    frozenset({"reimburse", "reimbursement", "reimbursements", "reimbursing"}),
    frozenset({"make", "makes"}),
    frozenset({"offer", "letter", "quotation", "quotations"}),
    frozenset({"google", "doc", "gdoc", "g-doc", "template"}),
    frozenset({"generating", "generate"}),
)

_VIDEO_GENERIC_TOKENS = frozenset({
    "item", "items", "project", "projects", "report", "reports", "data", "tab", "normal",
})

# When the user mentions a topic anchor, the video title should mention it too (avoids wrong video).
_VIDEO_TOPIC_ANCHORS: tuple[tuple[frozenset[str], frozenset[str]], ...] = (
    (frozenset({"bom", "boms"}), frozenset({"bom", "boms", "bill"})),
    (frozenset({"material", "materials"}), frozenset({"material", "materials", "transfer", "move"})),
    (frozenset({"lead", "leads"}), frozenset({"lead", "leads"})),
    (frozenset({"reimburse", "reimbursement", "reimbursements"}), frozenset({"reimburse", "reimbursement", "reimbursements"})),
    (frozenset({"invoice", "invoices"}), frozenset({"invoice", "invoices"})),
    (frozenset({"po", "pos", "purchase"}), frozenset({"po", "pos", "purchase", "order", "orders"})),
    (frozenset({"so", "sales"}), frozenset({"so", "sales", "order", "orders"})),
    (frozenset({"pr", "requisition"}), frozenset({"pr", "requisition", "purchase"})),
    (frozenset({"mm"}), frozenset({"mm", "material", "management"})),
    (frozenset({"mrp"}), frozenset({"mrp"})),
    (frozenset({"grn"}), frozenset({"grn"})),
    (frozenset({"mr"}), frozenset({"mr", "material", "release"})),
    # CSV/Excel can be import OR export — do not force import-only titles.
    (frozenset({"csv"}), frozenset({"csv", "import", "export", "file", "upload", "excel"})),
    (frozenset({"excel", "xls", "xlsx"}), frozenset({"excel", "xls", "xlsx", "csv", "export", "import", "spreadsheet"})),
    (
        frozenset({"sage", "pastel"}),
        frozenset({"sage", "pastel", "integration", "3rd", "party", "third"}),
    ),
    # Avoid mismatching adjacent "item" topics (e.g. make vs sub assembly).
    (
        frozenset({"sub", "assembly", "assemblies", "subassembly", "subassemblies"}),
        frozenset({"sub", "assembly", "assemblies", "subassembly", "subassemblies"}),
    ),
    (frozenset({"make", "makes"}), frozenset({"make", "makes"})),
    (
        frozenset({"offer", "letter", "quotation", "quotations"}),
        frozenset({"offer", "letter", "quotation", "quotations", "gdoc", "g-doc", "google", "doc"}),
    ),
    (
        frozenset({"google", "doc", "gdoc", "g-doc"}),
        frozenset({"google", "doc", "gdoc", "g-doc", "template", "offer", "letter", "quotation"}),
    ),
    # Net Quantity questions must match Net Qty videos, not generic create-BOM videos.
    (frozenset({"net"}), frozenset({"net", "qty", "quantity"})),
    (frozenset({"timesheet", "timesheets"}), frozenset({"timesheet", "timesheets"})),
    (
        frozenset({"expensesheet", "expensesheets"}),
        frozenset({"expensesheet", "expensesheets", "expense"}),
    ),
)

_VIDEO_PROCEDURAL_TOKENS = frozenset({
    "create", "new", "add", "setup", "set", "insert", "creating", "make", "makes",
    "modify", "edit", "update", "change", "delete", "remove", "generating", "generate",
})

_VIDEO_ACTION_ANCHORS: tuple[tuple[frozenset[str], frozenset[str]], ...] = (
    (frozenset({"delete", "remove", "drop", "removing", "deleting"}), frozenset({"delete", "remove", "drop", "removing", "deleting"})),
    (frozenset({"import", "importing"}), frozenset({"import", "importing"})),
    (frozenset({"export", "exporting"}), frozenset({"export", "exporting"})),
    (frozenset({"copy", "copying", "duplicate"}), frozenset({"copy", "copying", "duplicate"})),
    (frozenset({"transfer", "move"}), frozenset({"transfer", "move"})),
    (frozenset({"modify", "edit", "update", "change"}), frozenset({"modify", "edit", "update", "change", "modifying"})),
)

_video_embedding_cache: dict | None = None
_video_catalog_index_cache: dict | None = None

_VIDEO_LOOKUP_STRIP_PREFIXES = (
    "please ",
    "pls ",
    "can you ",
    "could you ",
    "would you ",
    "i want to ",
    "i need to ",
    "i would like to ",
    "i wanna ",
    "help me to ",
    "help me ",
    "tell me how to ",
    "show me how to ",
    "how to ",
    "how do i ",
    "how do we ",
    "how can i ",
    "how can we ",
    "what are the steps to ",
    "what are the steps for ",
    "steps to ",
    "steps for ",
    "way to ",
    "ways to ",
    "procedure to ",
    "procedure for ",
)

_VIDEO_LOOKUP_ARTICLE_RE = re.compile(r"\b(?:a|an|the)\b")
_VIDEO_LOOKUP_PURCHASE_ORDER_RE = re.compile(r"\bpurchase\s+orders?\b")


def _extract_match_tokens(s: str) -> set[str]:
    """Meaningful words for fuzzy video-title match (stop words removed)."""
    normalized = _normalize_for_title_match(s)
    normalized = _VIDEO_TITLE_BOILERPLATE.sub(" ", normalized)
    normalized = re.sub(r"[^\w\s]", " ", normalized)
    return {t for t in normalized.split() if len(t) >= 2 and t not in _VIDEO_MATCH_STOP}


def _expand_synonym_tokens(tokens: set[str]) -> set[str]:
    expanded = set(tokens)
    for group in _TOKEN_SYNONYM_GROUPS:
        if tokens & group:
            expanded |= group
    return expanded


def _expand_video_match_tokens(tokens: set[str]) -> set[str]:
    expanded = set(tokens)
    for group in _VIDEO_TOKEN_SYNONYM_GROUPS:
        if tokens & group:
            expanded |= group
    # PO ↔ purchase order (multi-token synonym used in titles/aliases).
    if expanded & {"po", "pos"}:
        expanded |= {"purchase", "order", "orders", "po", "pos"}
    if {"purchase", "order"} <= expanded or {"purchase", "orders"} <= expanded:
        expanded |= {"po", "pos", "purchase", "order", "orders"}
    return expanded


def _video_topic_tokens_from_query(query: str) -> set[str]:
    """Topic-defining tokens from the user question (exclude procedural boilerplate)."""
    qn = _normalize_for_title_match(query)
    topics = _extract_match_tokens(query) - _VIDEO_GENERIC_TOKENS - _VIDEO_PROCEDURAL_TOKENS
    if re.search(r"\boffer\s+letter", qn):
        topics |= {"offer", "letter", "quotation", "quotations", "gdoc", "g-doc"}
    if re.search(r"\bgoogle\s+doc", qn) or re.search(r"\bg[\s-]?doc\b", qn):
        topics |= {"google", "doc", "gdoc", "g-doc", "template"}
    if re.search(r"\bmm\b", qn) or re.search(r"\bmaterial\s+management\b", qn):
        topics |= {"mm", "material", "management"}
    if re.search(r"\bmrp\b", qn):
        topics |= {"mrp"}
    if re.search(r"\btimesheet\b", qn) or re.search(r"\btime\s+sheets?\b", qn):
        topics |= {"timesheet", "timesheets"}
    if re.search(r"\bexpensesheet\b", qn) or re.search(r"\bexpense\s+sheets?\b", qn):
        topics |= {"expensesheet", "expensesheets"}
    return topics


_OFFER_GOOGLE_TOPIC_TOKENS = frozenset({
    "offer", "letter", "google", "doc", "gdoc", "g-doc", "quotation", "quotations", "template",
})
_OTHER_MODULE_VIDEO_TOKENS = frozenset({
    "pr", "requisition", "purchase", "vendor", "response", "rfq", "po", "order", "orders",
    "grn", "mr", "mrp", "timesheet", "lead", "leads", "reimburse", "reimbursement",
    "subassembly", "subassemblies", "assembly", "assemblies",
})


# Distinct methods of the same topic. Do not attach these via fuzzy/chunk unless the
# user named them (exact title/alias match still wins — that path skips this check).
_VIDEO_METHOD_SPECIFIER_TOKENS = frozenset({
    "ai", "csv", "excel", "manual", "manually", "bulk",
    "mm", "mrp", "dummy",
})


def _video_has_unasked_method_specifier(query: str, title: str) -> bool:
    """True when the title names a method (AI, CSV, …) that the question did not."""
    qt = _extract_match_tokens(query)
    tt = _extract_match_tokens(title)
    extra = (tt & _VIDEO_METHOD_SPECIFIER_TOKENS) - qt
    return bool(extra)


def _video_topic_conflicts_query(query: str, title: str) -> bool:
    """True when the catalog title is clearly about a different module than the question."""
    topics = _video_topic_tokens_from_query(query)
    qt = _extract_match_tokens(query)
    tt = _extract_match_tokens(title)
    if topics & _OFFER_GOOGLE_TOPIC_TOKENS:
        if tt & _OTHER_MODULE_VIDEO_TOKENS and not (tt & _OFFER_GOOGLE_TOPIC_TOKENS):
            return True
    if topics & frozenset({"pr", "requisition", "vendor", "rfq"}):
        if tt & _OFFER_GOOGLE_TOPIC_TOKENS and not (tt & {"pr", "requisition", "vendor", "rfq", "purchase"}):
            return True
    # Copy-from-project (BOM/project duplication) vs transfer-material-between-projects are different workflows.
    if qt & {"copy", "copying", "duplicate"} and tt & {"transfer", "move"} and not (tt & {"copy", "copying", "duplicate"}):
        return True
    if qt & {"transfer", "move"} and tt & {"copy", "copying", "duplicate"} and not (tt & {"transfer", "move"}):
        return True
    if qt & {"bom", "boms", "bill"} and tt & {"transfer", "move", "material", "materials"} and not (tt & {"bom", "boms", "bill"}):
        return True
    # Export BOM ≠ import BOM (Excel/CSV overlap used to attach the wrong video).
    if qt & {"export", "exporting"} and tt & {"import", "importing"} and not (tt & {"export", "exporting"}):
        return True
    if qt & {"import", "importing"} and tt & {"export", "exporting"} and not (tt & {"import", "importing"}):
        return True
    # BOM file export (Excel/CSV/options) ≠ BOM vs Inventory report export.
    if qt & {"export", "exporting"} and qt & {"bom", "boms"} and tt & {"inventory"}:
        return True
    # BOM export options ≠ price-compare / import videos.
    if qt & {"export", "exporting"} and qt & {"bom", "boms"} and tt & {"import", "importing", "compare", "comparison", "disc", "discount"} and not (
        tt & {"export", "exporting"}
    ):
        return True
    # Delete current BOM / all revisions ≠ inventory/import/create videos.
    if qt & {"delete", "remove", "removing", "deleting"} and qt & {"bom", "boms"}:
        if tt & {"inventory", "import", "importing", "create", "creating", "compare", "comparison"} and not (
            tt & {"delete", "remove", "removing", "deleting"}
        ):
            return True
    # Net Quantity calculation ≠ create Spreadsheet/Folder BOM.
    if qt & {"net"} and (qt & {"qty", "quantity"}) and tt & {"create", "creating"} and not (tt & {"net", "qty", "quantity"}):
        return True
    # Sales Order (SO) ≠ Purchase Order (PO) — shared "export"/"order" must not cross-match.
    ql = (query or "").lower()
    tl = (title or "").lower()
    q_so = "sales order" in ql or (re.search(r"\bso\b", ql) and "sales" in ql)
    t_so = "sales order" in tl or (re.search(r"\bso\b", tl) and "sales" in tl)
    q_po = "purchase order" in ql or (re.search(r"\bpo\b", ql) and "purchase" in ql)
    t_po = "purchase order" in tl or (re.search(r"\bpo\b", tl) and "purchase" in tl)
    if q_so and t_po and not t_so:
        return True
    if q_po and t_so and not t_po:
        return True
    # Timesheet approval/rejection/status ≠ create/assign/submit timesheet videos.
    if re.search(r"\b(?:timesheet|time\s+sheets?)\b", ql):
        approvalish = bool(
            re.search(
                r"\b(?:"
                r"approv(?:e|al|ed)?|reject(?:ed|ion|s)?|supervisor|manager|client|"
                r"last\s+status|final\s+status|status\s+updates?"
                r")\b",
                ql,
            )
        ) or _is_status_outcome_question(query)
        if approvalish:
            if "expense" in tl and "timesheet" not in tl:
                return True
            if _is_status_outcome_question(query):
                sendish = bool(re.search(r"\b(?:submit|send)\b", tl))
                rejectionish = bool(re.search(r"\breject", tl))
                approval_views = bool(
                    re.search(r"\bapprov", tl)
                    and re.search(r"\b(?:view|rejection|status|bulk)\b", tl)
                )
                if sendish and not rejectionish and not approval_views:
                    return True
            if tt & {"create", "creating", "assign", "task", "submit", "holiday", "settings"} and not (
                tt & {"approv", "reject", "rejection", "status", "view", "bulk"}
            ):
                return True
    # Expense sheet approval/rejection/status ≠ create/submit expense videos.
    if re.search(r"\b(?:expensesheet|expense\s+sheets?)\b", ql):
        approvalish = bool(
            re.search(
                r"\b(?:"
                r"approv(?:e|al|ed)?|reject(?:ed|ion|s)?|supervisor|manager|client|"
                r"last\s+status|final\s+status|status\s+updates?"
                r")\b",
                ql,
            )
        ) or _is_status_outcome_question(query)
        if approvalish:
            if "timesheet" in tl and "expense" not in tl:
                return True
            if tt & {"create", "creating", "assign", "submit"} and not (
                tt & {"approv", "reject", "rejection", "status", "view", "bulk"}
            ):
                return True
    # Report questions must not attach transactional workflow videos (create SO, export PO, …).
    if re.search(r"\breports?\b", ql):
        reportish = frozenset({
            "report", "reports", "consolidated", "tracking", "ledger", "aging", "summary", "stock",
        })
        title_has_report_semantics = bool(
            tt & reportish
            or " report" in tl
            or " reports" in tl
        )
        if not title_has_report_semantics:
            if tt & {
                "create", "creating", "modify", "modifying", "delete", "deleting",
                "approve", "approval", "link", "linking",
            }:
                return True
            if (t_so or t_po) and "report" not in tl:
                return True
    return False


def _video_match_covers_distinctive_query_terms(query: str, title: str) -> bool:
    """Reject catalog videos that miss the user's actual topic (e.g. offer letter vs make in item)."""
    if _video_topic_conflicts_query(query, title):
        return False
    topics = _expand_video_match_tokens(_video_topic_tokens_from_query(query))
    if not topics:
        return True
    tt = _expand_video_match_tokens(_extract_match_tokens(title))
    if not (topics & tt):
        return False
    primary = _extract_match_tokens(query) - _VIDEO_GENERIC_TOKENS - _VIDEO_PROCEDURAL_TOKENS
    if len(primary) >= 2:
        matched_primary = _expand_video_match_tokens(primary) & tt
        if len(matched_primary) < min(2, len(primary)):
            return False
    elif primary and not (_expand_video_match_tokens(primary) & tt):
        return False
    return True


def _score_video_title_match(query: str, title: str) -> float:
    """0–1 relevance between user question and a catalog video title (topic tokens, not boilerplate)."""
    qn = _normalize_for_title_match(query)
    tn = _normalize_for_title_match(title)
    if not qn or not tn:
        return 0.0
    if qn == tn:
        return 1.0
    if _phrase_contained_in(qn, tn) or _phrase_contained_in(tn, qn):
        return 0.92
    if not _video_match_covers_distinctive_query_terms(query, title):
        return 0.0
    qt = _expand_video_match_tokens(_extract_match_tokens(query))
    tt = _expand_video_match_tokens(_extract_match_tokens(title))
    if not qt or not tt:
        return 0.0
    overlap = qt & tt
    if not overlap:
        return 0.0
    title_cov = len(overlap) / len(tt)
    query_cov = len(overlap) / len(qt)
    token_score = 0.65 * title_cov + 0.35 * query_cov
    distinctive = overlap - _VIDEO_GENERIC_TOKENS - _VIDEO_PROCEDURAL_TOKENS
    topic_overlap = _video_topic_tokens_from_query(query) & tt
    if topic_overlap:
        token_score = max(token_score, 0.55 + min(0.4, 0.15 * len(topic_overlap)))
    elif distinctive:
        token_score = max(token_score, 0.5 + min(0.35, 0.12 * len(distinctive)))
    elif len(overlap) < 2:
        token_score *= 0.45
    for query_anchors, title_anchors in _VIDEO_TOPIC_ANCHORS + _VIDEO_ACTION_ANCHORS:
        if qt & query_anchors and not (tt & title_anchors):
            token_score *= 0.25
    seq = difflib.SequenceMatcher(None, qn, tn).ratio()
    return min(max(token_score, seq * 0.25), 1.0)


_VIDEO_STRONG_MATCH_SCORE = 0.74
_VIDEO_MIN_MATCH_SCORE = 0.58
_VIDEO_MIN_ATTACH_SCORE = 0.65
_VIDEO_MIN_WIN_MARGIN = 0.10


def _find_video_by_exact_phrase(query: str, video_titles: list[dict]) -> dict | None:
    """Deterministic pass: return immediately on exact normalized phrase match."""
    qn = _normalize_for_title_match(query)
    if len(qn) < 3:
        return None
    for v in video_titles:
        if not isinstance(v, dict):
            continue
        entry = _video_entry_from_dict(v)
        if not entry:
            continue
        for phrase in _iter_video_phrases(v):
            if not _semantic_match_passes_topic_anchors(query, phrase):
                continue
            if qn == _normalize_for_title_match(phrase):
                return entry
    return None


def _best_fuzzy_video_match(query: str, video_titles: list[dict]) -> tuple[dict | None, float, float]:
    """Return (best video, best score, second-best score) for a query."""
    best_score = 0.0
    second_best = 0.0
    best_video: dict | None = None
    for v in video_titles:
        if not isinstance(v, dict):
            continue
        entry = _video_entry_from_dict(v)
        if not entry:
            continue
        video_score = 0.0
        winning_phrase = ""
        for phrase in _iter_video_phrases(v):
            if _video_has_unasked_method_specifier(query, phrase):
                continue
            if not _video_match_covers_distinctive_query_terms(query, phrase):
                continue
            if not _semantic_match_passes_topic_anchors(query, phrase):
                continue
            score = _score_video_title_match(query, phrase)
            if score > video_score:
                video_score = score
                winning_phrase = phrase
        if video_score > best_score:
            second_best = best_score
            best_score = video_score
            best_video = dict(entry)
            if winning_phrase:
                best_video["matched_phrase"] = winning_phrase
        elif video_score > second_best:
            second_best = video_score
    return best_video, best_score, second_best


def _get_videos_by_title_match(
    query: str,
    video_titles: list[dict],
    min_score: float = _VIDEO_MIN_MATCH_SCORE,
) -> list[dict]:
    """Best-matching video from catalog with confidence and winner-gap checks."""
    if not query or not video_titles:
        return []
    if len(_normalize_for_title_match(query)) < 3:
        return []
    exact = _find_video_by_exact_phrase(query, video_titles)
    if exact:
        return [exact]
    best, best_score, second_best = _best_fuzzy_video_match(query, video_titles)
    is_confident = best_score >= _VIDEO_STRONG_MATCH_SCORE or (
        best_score >= min_score and (best_score - second_best) >= _VIDEO_MIN_WIN_MARGIN
    )
    if best and is_confident:
        return [best]
    return []


def _get_cached_video_title_embeddings(video_titles: list[dict]) -> dict | None:
    """Embed video titles and aliases; cache invalidated when video_titles.json changes."""
    global _video_embedding_cache
    path = get_video_titles_path()
    if not isinstance(path, Path):
        path = Path(path)
    mtime = path.stat().st_mtime if path.is_file() else 0.0
    if _video_embedding_cache and _video_embedding_cache.get("mtime") == mtime:
        return _video_embedding_cache
    valid: list[dict] = []
    texts: list[str] = []
    seen_phrases: set[str] = set()
    for v in video_titles:
        if not isinstance(v, dict):
            continue
        entry = _video_entry_from_dict(v)
        if not entry:
            continue
        for phrase in _iter_video_phrases(v):
            np = _normalize_for_title_match(phrase)
            if len(np) < 3 or np in seen_phrases:
                continue
            seen_phrases.add(np)
            valid.append({"title": entry["title"], "url": entry["url"], "phrase": phrase})
            texts.append(phrase)
    if not texts:
        return None
    import numpy as np

    model = _get_embedding_model()
    vectors = model.encode(texts, convert_to_numpy=True)
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms = np.where(norms == 0, 1.0, norms)
    vectors = vectors / norms
    _video_embedding_cache = {"mtime": mtime, "videos": valid, "vectors": vectors}
    return _video_embedding_cache


def _semantic_match_passes_topic_anchors(query: str, title: str) -> bool:
    """Reject semantic hits that miss an explicit topic in the user question (e.g. BOM, lead)."""
    if not _video_match_covers_distinctive_query_terms(query, title):
        return False
    qt = _expand_video_match_tokens(_extract_match_tokens(query))
    tt = _expand_video_match_tokens(_extract_match_tokens(title))
    for query_anchors, title_anchors in _VIDEO_TOPIC_ANCHORS + _VIDEO_ACTION_ANCHORS:
        if qt & query_anchors and not (tt & title_anchors):
            return False
    return True


def _get_videos_by_semantic_match(
    query: str,
    video_titles: list[dict],
    min_sim: float = 0.48,
) -> list[dict]:
    """Pick best catalog video by embedding similarity when fuzzy title match is weak."""
    if not query or not video_titles:
        return []
    cache = _get_cached_video_title_embeddings(video_titles)
    if not cache:
        return []
    import numpy as np

    q_vec = np.array(get_embedding(query), dtype=np.float32)
    q_norm = np.linalg.norm(q_vec)
    if q_norm == 0:
        return []
    q_vec = q_vec / q_norm
    sims = cache["vectors"] @ q_vec
    order = np.argsort(-sims)
    for idx in order[:5]:
        if float(sims[idx]) < min_sim:
            break
        v = cache["videos"][int(idx)]
        phrase = (v.get("phrase") or v.get("title") or "").strip()
        if _video_has_unasked_method_specifier(query, phrase):
            continue
        if _semantic_match_passes_topic_anchors(query, phrase):
            # Keep phrase for UI labeling in _resolve_related_videos (not catalog title).
            return [{"title": phrase or v["title"], "url": v["url"], "phrase": phrase}]
    return []


_GENERIC_SECTION_LABELS = frozenset({
    "step", "steps", "mapping", "permission", "permissions", "result", "results",
    "notes", "note", "tips", "tip", "rules", "rule", "overview", "introduction",
    "summary", "fields", "field",
})

_SAGE_INTEGRATION_TOKENS = frozenset({"sage", "pastel"})


def _query_mentions_sage_integration(query: str) -> bool:
    """True when the user question is about Sage / Sage Pastel integration."""
    if not query:
        return False
    tokens = _expand_synonym_tokens(_extract_match_tokens(query))
    return bool(tokens & _SAGE_INTEGRATION_TOKENS)


def _is_usable_video_lookup_query(query: str) -> bool:
    """Skip generic RAG section tails ('Steps', 'Mapping') — they cause unrelated video matches."""
    if not query or len(_normalize_for_title_match(query)) < 8:
        return False
    tokens = _extract_match_tokens(query)
    if not tokens or tokens <= _GENERIC_SECTION_LABELS:
        return False
    if tokens.issubset(_GENERIC_SECTION_LABELS | _VIDEO_GENERIC_TOKENS):
        return False
    return True


def _section_label_from_hits(hits: list[dict]) -> str | None:
    """Last segment of the top RAG hit section heading (often matches a video topic)."""
    if not hits:
        return None
    best = max(hits, key=lambda x: float(x.get("score") or 0))
    section = ((best.get("payload") or {}).get("section_path") or "").strip()
    if not section:
        return None
    for sep in (" > ", " >", ">", " / ", "/", " – ", " - "):
        if sep in section:
            section = section.split(sep)[-1].strip()
    if not section or not _is_usable_video_lookup_query(section):
        return None
    return section


def _video_entry_from_dict(v: dict) -> dict | None:
    url = (v.get("url") or v.get("link") or "").strip()
    raw = (v.get("title") or "").strip() or ""
    if not url:
        return None
    if _is_valid_video_title(raw) or raw == "Related video":
        title = raw if _is_valid_video_title(raw) else "Related video"
        return {"title": title, "url": url}
    return None


def _find_catalog_entry_by_url(url: str, video_titles: list[dict]) -> dict | None:
    """Resolve a YouTube URL to the canonical catalog entry (accurate display title)."""
    if not url or not video_titles:
        return None
    target = _normalize_video_url_for_dedup(url)
    if not target:
        return None
    for v in video_titles:
        if not isinstance(v, dict):
            continue
        entry = _video_entry_from_dict(v)
        if not entry:
            continue
        if _normalize_video_url_for_dedup(entry["url"]) == target:
            return entry
    return None


def _canonical_video_entry(raw: dict, video_titles: list[dict]) -> dict | None:
    """Prefer catalog title for a URL; fall back to embedded chunk title.

    When video_titles catalog is empty/disabled, keep the docx-embedded title+url
    so ingested module videos can still be attached.
    """
    url = (raw.get("url") or raw.get("link") or "").strip()
    if not url:
        return None
    catalog = _find_catalog_entry_by_url(url, video_titles) if video_titles else None
    if catalog:
        return catalog
    title = (raw.get("title") or "").strip()
    if title and title != "Related video" and _is_valid_video_title(title):
        return {"title": title, "url": url}
    # Catalog disabled: still return URL with best available label from the chunk
    if not video_titles:
        label = title if title else "Related video"
        if label != "Related video" and not _is_valid_video_title(label):
            label = "Related video"
        return {"title": label, "url": url}
    if not title or title == "Related video":
        return None
    if not _is_valid_video_title(title):
        return None
    return {"title": title, "url": url}


def _evaluate_video_relevance(query: str, video_title: str) -> float:
    """0–1 relevance; 0 when the video should never be shown for this question."""
    if not (query or "").strip() or not (video_title or "").strip():
        return 0.0
    if _video_topic_conflicts_query(query, video_title):
        return 0.0
    if _video_has_unasked_method_specifier(query, video_title):
        return 0.0
    if not _video_match_covers_distinctive_query_terms(query, video_title):
        return 0.0
    if not _semantic_match_passes_topic_anchors(query, video_title):
        return 0.0
    return _score_video_title_match(query, video_title)


def _is_confident_video_attach(query: str, video_title: str, score: float) -> bool:
    """Only attach a video when match confidence is high enough (otherwise show none)."""
    if score < _VIDEO_MIN_ATTACH_SCORE:
        return False
    topics = _video_topic_tokens_from_query(query)
    if topics:
        tt = _expand_video_match_tokens(_extract_match_tokens(video_title))
        topic_hits = len(topics & tt)
        if topic_hits >= 2:
            return score >= _VIDEO_MIN_MATCH_SCORE
        if topic_hits == 1:
            return score >= _VIDEO_STRONG_MATCH_SCORE
        return False
    return score >= _VIDEO_STRONG_MATCH_SCORE


def _iter_video_phrases(video: dict) -> list[str]:
    """All phrases to match for a video entry (title + aliases)."""
    phrases: list[str] = []
    title = (video.get("title") or "").strip()
    if title:
        phrases.append(title)
    aliases = video.get("aliases")
    if isinstance(aliases, list):
        for alias in aliases:
            if isinstance(alias, str):
                a = alias.strip()
                if a:
                    phrases.append(a)
    return phrases


def _normalize_video_lookup_query(query: str) -> str:
    """Strip procedural prefixes so 'how to create PR' and 'create PR' share lookup forms."""
    variants = _video_lookup_query_variants(query)
    if not variants:
        return ""
    # Prefer the shortest stripped form (usually core action + topic).
    return min(variants, key=len)


def _po_synonym_lookup_forms(q: str) -> list[str]:
    """Generate PO ↔ purchase order surface forms for exact catalog lookup."""
    forms = [q]
    if _VIDEO_LOOKUP_PURCHASE_ORDER_RE.search(q):
        forms.append(_VIDEO_LOOKUP_PURCHASE_ORDER_RE.sub("po", q).strip())
        forms.append(_VIDEO_LOOKUP_PURCHASE_ORDER_RE.sub("purchase order", q).strip())
    elif re.search(r"\bpo\b", q):
        forms.append(re.sub(r"\bpo\b", "purchase order", q).strip())
    return forms


def _pr_synonym_lookup_forms(q: str) -> list[str]:
    """Generate PR ↔ purchase requisition surface forms for exact catalog lookup."""
    forms = [q]
    if re.search(r"\bpurchase\s+requisitions?\b", q):
        forms.append(re.sub(r"\bpurchase\s+requisitions?\b", "pr", q).strip())
        forms.append(re.sub(r"\bpurchase\s+requisitions?\b", "purchase requisition", q).strip())
    elif re.search(r"\bpr\b", q):
        forms.append(re.sub(r"\bpr\b", "purchase requisition", q).strip())
    return forms


def _payment_synonym_lookup_forms(q: str) -> list[str]:
    """Align pay / payment / partially / partial phrasings for expense reimbursement videos."""
    forms = [q]
    forms.append(re.sub(r"\bpartially\b", "partial", q))
    forms.append(re.sub(r"\bpartial\b", "partially", q))
    forms.append(re.sub(r"\bpartially\s+pay\b", "partial payment", q))
    forms.append(re.sub(r"\bpartial\s+pay\b", "partial payment", q))
    forms.append(re.sub(r"\bpay\s+expenses\b", "payment expense", q))
    forms.append(re.sub(r"\bpay\s+expense\b", "payment expense", q))
    forms.append(re.sub(r"\bpartially\s+pay\s+expenses\b", "partial payment expense", q))
    forms.append(re.sub(r"\bpartial\s+pay\s+expenses\b", "partial payment expense", q))
    forms.append(re.sub(r"\bpartially\s+pay\s+expenses\b", "how to do partial payment expense", q))
    return forms


def _resource_tracking_synonym_lookup_forms(q: str) -> list[str]:
    """Align Hours/Hrs and Resource Management/Tracking module phrasings for video aliases."""
    forms = [q]
    forms.append(re.sub(r"\bhours\b", "hrs", q))
    forms.append(re.sub(r"\bhrs\.?\b", "hours", q))
    forms.append(re.sub(r"\bresource\s+management\s+module\b", "resource tracking module", q))
    forms.append(re.sub(r"\bresource\s+tracking\s+module\b", "resource management module", q))
    forms.append(re.sub(r"\bresource\s+management\b", "resource tracking module", q))
    forms.append(re.sub(r"\bresource\s+tracking\b", "resource management module", q))
    forms.append(re.sub(r"\bin\s+resource\s+management\b", "in the resource management module", q))
    forms.append(re.sub(r"\bin\s+resource\s+tracking\b", "in the resource tracking module", q))
    return forms


def _video_lookup_query_variants(query: str) -> list[str]:
    """Natural-language variants for exact title/alias match (filler words, PO synonyms)."""
    seen: set[str] = set()
    out: list[str] = []

    def add(raw: str) -> None:
        s = _normalize_for_title_match(raw)
        if not s or len(s) < 3 or s in seen:
            return
        seen.add(s)
        out.append(s)

    add(query)
    # Repeatedly peel soft prefixes: "please how to create po" → "create po".
    pending = list(out)
    for base in pending:
        q = base
        for _ in range(6):
            stripped_any = False
            for prefix in _VIDEO_LOOKUP_STRIP_PREFIXES:
                if q.startswith(prefix):
                    nxt = q[len(prefix) :].strip()
                    if len(nxt) >= 3:
                        add(nxt)
                        q = nxt
                        stripped_any = True
                        break
            if not stripped_any:
                break

    for base in list(out):
        no_articles = _VIDEO_LOOKUP_ARTICLE_RE.sub(" ", base)
        no_articles = re.sub(r"\s+", " ", no_articles).strip()
        add(no_articles)

    for base in list(out):
        for form in _po_synonym_lookup_forms(base):
            add(form)
        for form in _pr_synonym_lookup_forms(base):
            add(form)
        for form in _payment_synonym_lookup_forms(base):
            add(form)
        for form in _resource_tracking_synonym_lookup_forms(base):
            add(form)

    return out


def _build_video_catalog_index(video_titles: list[dict]) -> dict:
    """Map normalized phrases (title + aliases) to catalog entries."""
    by_norm_phrase: dict[str, list[tuple[dict, str]]] = {}
    for v in video_titles:
        if not isinstance(v, dict):
            continue
        entry = _video_entry_from_dict(v)
        if not entry:
            continue
        for phrase in _iter_video_phrases(v):
            np = _normalize_for_title_match(phrase)
            if len(np) < 2:
                continue
            by_norm_phrase.setdefault(np, []).append((entry, phrase))
    return {"by_norm_phrase": by_norm_phrase}


def _get_video_catalog_index(video_titles: list[dict]) -> dict:
    """Phrase index for video_titles.json; invalidated when the file changes."""
    global _video_catalog_index_cache
    path = get_video_titles_path()
    if not isinstance(path, Path):
        path = Path(path)
    mtime = path.stat().st_mtime if path.is_file() else 0.0
    if _video_catalog_index_cache and _video_catalog_index_cache.get("mtime") == mtime:
        return _video_catalog_index_cache
    index = _build_video_catalog_index(video_titles)
    index["mtime"] = mtime
    _video_catalog_index_cache = index
    return index


def _video_ui_title(
    *,
    matched_phrase: str | None = None,
    video_title: str | None = None,
) -> str:
    """Label above the video link: matched catalog title/alias or docx title — never the user's question."""
    phrase = (matched_phrase or "").strip()
    if phrase:
        return phrase
    title = (video_title or "").strip()
    if title and title != "Related video":
        return title
    return "Watch related video"


def _lookup_approval_status_workflow_video(query: str, video_titles: list[dict]) -> dict | None:
    """Pick the approval/rejection catalog video for timesheet/expense status questions."""
    if not _query_is_approval_status_workflow_question(query):
        return None
    ql = (query or "").strip().lower()
    want_timesheet = bool(re.search(r"\b(?:timesheet|time\s+sheets?)\b", ql))
    want_expense = bool(re.search(r"\b(?:expensesheet|expense\s+sheets?)\b", ql))
    if not want_timesheet and not want_expense:
        return None

    best_entry: dict | None = None
    best_score = 0.0
    for v in video_titles:
        if not isinstance(v, dict):
            continue
        title = (v.get("title") or "").strip()
        if not title:
            continue
        tl = title.lower()
        if want_timesheet and "timesheet" not in tl:
            continue
        if want_expense and "expense" not in tl:
            continue
        if not (re.search(r"\bapprov", tl) and re.search(r"\breject", tl)):
            continue
        if _video_topic_conflicts_query(query, title):
            continue
        if not _semantic_match_passes_topic_anchors(query, title):
            continue
        score = _score_video_title_match(query, title)
        if score > best_score:
            best_score = score
            entry = _video_entry_from_dict(v)
            if entry:
                best_entry = dict(entry)
                best_entry["matched_phrase"] = title
    return best_entry if best_score >= 0.5 else None


def _lookup_video_in_catalog(query: str, video_titles: list[dict]) -> dict | None:
    """Direct exact match on catalog title or alias from video_titles.json (no fuzzy/semantic).

    On success, returns the catalog entry plus ``matched_phrase`` (the title/alias string
    that matched) for UI labeling.
    """
    if not query or not video_titles:
        return None
    index = _get_video_catalog_index(video_titles)
    by_phrase: dict[str, list[tuple[dict, str]]] = index.get("by_norm_phrase") or {}

    for candidate in _video_lookup_query_variants(query):
        hits = by_phrase.get(candidate)
        if not hits:
            continue
        by_url: dict[str, tuple[dict, str]] = {}
        for entry, phrase in hits:
            url = (entry.get("url") or "").strip()
            if not url or "your-video-link" in url.lower():
                continue
            # Skip method-specific aliases (e.g. "create PO from MM") when user did not name MM.
            if _video_has_unasked_method_specifier(query, phrase):
                continue
            url_key = _normalize_video_url_for_dedup(url) or url
            prev = by_url.get(url_key)
            # Prefer the phrase whose normalized form is exactly the candidate we matched.
            if prev is None or _normalize_for_title_match(phrase) == candidate:
                by_url[url_key] = (entry, phrase)
        if len(by_url) == 1:
            entry, phrase = next(iter(by_url.values()))
            out = dict(entry)
            out["matched_phrase"] = phrase
            return out
    return None


def _lookup_video_confident_fuzzy(query: str, video_titles: list[dict]) -> dict | None:
    """Confident fuzzy match when exact phrase lookup misses (near-identical wording only)."""
    if not query or not video_titles:
        return None
    if len(_normalize_for_title_match(query)) < 8:
        return None
    # Try normalized variants so "please create po" / "create a po" score against aliases.
    best_entry: dict | None = None
    best_score = 0.0
    second_best = 0.0
    for candidate in _video_lookup_query_variants(query):
        if len(candidate) < 8:
            continue
        entry, score, second = _best_fuzzy_video_match(candidate, video_titles)
        if not entry:
            continue
        if score > best_score:
            second_best = max(second_best, best_score, second)
            best_score = score
            best_entry = entry
        elif score > second_best:
            second_best = score
        second_best = max(second_best, second)
    if not best_entry or best_score < _VIDEO_STRONG_MATCH_SCORE:
        return None
    if (best_score - second_best) < _VIDEO_MIN_WIN_MARGIN:
        return None
    if not _is_confident_video_attach(query, best_entry["title"], best_score):
        return None
    return best_entry


def _skip_fuzzy_video_for_project_search_export(query: str) -> bool:
    """Project search/export docs have no dedicated video; avoid wrong fuzzy matches."""
    q = (query or "").strip().lower()
    if not q:
        return False
    try:
        from backend.project_list import _looks_like_project_module_documentation_question

        if not _looks_like_project_module_documentation_question(query):
            # Still suppress BOM export option questions — no dedicated export video.
            if re.search(r"\bbom\b", q) and re.search(r"\bexport", q):
                return True
            return False
    except Exception:
        if re.search(r"\bbom\b", q) and re.search(r"\bexport", q):
            return True
        return False
    return bool(
        re.search(
            r"\b("
            r"advanced\s+search|export\s+(?:the\s+)?project\s+list|"
            r"search\s+(?:for\s+)?(?:an?\s+)?existing\s+project|"
            r"search\s+(?:for\s+)?(?:a\s+)?project\s+by"
            r")\b",
            q,
        )
    )


def _resolve_related_videos(
    message: str,
    video_titles: list[dict],
    hits: list[dict] | None,
    intent_query: str | None,
    *,
    exact_only: bool = False,
) -> tuple[list[dict], bool, bool]:
    """Match a video from video_titles.json by title or aliases (exact, then confident fuzzy).

    exact_only=True skips fuzzy so an exact catalog hit can run before docx chunk videos.
    """
    user_q = (message or "").strip()
    if not user_q:
        return [], False, False

    catalog = video_titles if isinstance(video_titles, list) else []
    if not catalog:
        return [], False, False

    # Sage/Pastel: allow catalog title/alias match when a usable URL exists.
    # (Previously all Sage questions suppressed videos; now dedicated Sage video is supported.)
    seen_lookup: set[str] = set()
    for q in (user_q, (intent_query or "").strip()):
        if not q:
            continue
        qn = _normalize_for_title_match(q)
        if qn in seen_lookup:
            continue
        seen_lookup.add(qn)
        entry = _lookup_video_in_catalog(q, catalog)
        if entry and (entry.get("url") or "").strip():
            return [
                {
                    "title": _video_ui_title(
                        matched_phrase=entry.get("matched_phrase"),
                        video_title=entry.get("title"),
                    ),
                    "url": entry["url"],
                }
            ], True, True
        if exact_only:
            continue
        if _skip_fuzzy_video_for_project_search_export(q):
            continue
        fuzzy = _lookup_video_confident_fuzzy(q, catalog)
        if fuzzy and (fuzzy.get("url") or "").strip():
            return [
                {
                    "title": _video_ui_title(
                        matched_phrase=fuzzy.get("matched_phrase"),
                        video_title=fuzzy.get("title"),
                    ),
                    "url": fuzzy["url"],
                }
            ], True, True
        if (
            getattr(get_settings(), "rag_video_semantic_match", False)
            and _is_usable_video_lookup_query(q)
            and not _skip_fuzzy_video_for_project_search_export(q)
        ):
            semantic = _get_videos_by_semantic_match(q, catalog)
            if semantic and (semantic[0].get("url") or "").strip():
                return [
                    {
                        "title": _video_ui_title(
                            matched_phrase=semantic[0].get("phrase"),
                            video_title=semantic[0].get("title"),
                        ),
                        "url": semantic[0]["url"],
                    }
                ], True, True
    return [], False, False


def _pick_related_videos_for_query(
    query: str,
    hits: list[dict] | None,
    catalog: list[dict] | None,
    *,
    intent_query: str | None = None,
    min_score_for_video: float | None = None,
    use_catalog: bool = True,
) -> tuple[list[dict], bool, bool]:
    """Attach one related video: exact JSON title/alias, then docx chunks, then fuzzy JSON.

    Exact catalog matches always win — even if retrieved chunks embed a different video.
    Fuzzy/chunk matching is used only when the question is not an exact title or alias.
    """
    catalog = catalog if isinstance(catalog, list) else []
    hits = hits if isinstance(hits, list) else []

    if use_catalog and catalog:
        exact, matched, trusted = _resolve_related_videos(
            query, catalog, hits, intent_query, exact_only=True
        )
        if exact:
            return exact, matched, trusted

    if use_catalog and catalog and _query_is_approval_status_workflow_question(query):
        workflow = _lookup_approval_status_workflow_video(query, catalog)
        if workflow and (workflow.get("url") or "").strip():
            return [
                {
                    "title": _video_ui_title(
                        matched_phrase=workflow.get("matched_phrase"),
                        video_title=workflow.get("title"),
                    ),
                    "url": workflow["url"],
                }
            ], True, True

    related = get_related_videos_from_hits(
        hits,
        min_score_for_video=min_score_for_video,
        clear_winner_gap=None,
        user_query=query,
        video_titles=None,
    )
    if not related and intent_query and intent_query != query:
        related = get_related_videos_from_hits(
            hits,
            min_score_for_video=min_score_for_video,
            clear_winner_gap=None,
            user_query=intent_query,
            video_titles=None,
        )
    if related:
        return related, True, False

    if use_catalog and catalog:
        return _resolve_related_videos(query, catalog, hits, intent_query, exact_only=False)
    return [], False, False


def build_sources(hits: list[dict], max_snippet_len: int = 400) -> list[dict]:
    """Build list of source passages for the answer (section_path, text snippet, score)."""
    sources = []
    seen_texts: set[str] = set()
    for h in hits:
        payload = h.get("payload") or {}
        text = (payload.get("text") or "").strip()
        if not text:
            continue
        # Dedupe by normalized start of text (avoid same chunk twice)
        key = text[:80].strip()
        if key in seen_texts:
            continue
        seen_texts.add(key)
        section = (payload.get("section_path") or "Document").strip()
        score = h.get("score")
        snippet = text if len(text) <= max_snippet_len else text[: max_snippet_len - 3].rstrip() + "..."
        sources.append({
            "section_path": section,
            "text": snippet,
            "score": round(float(score), 4) if score is not None else None,
        })
    return sources


# Exact short replies that select a method from a previous bot menu.
# NEVER substring-match single letters like "a"/"c" inside longer text
# (that falsely treated "how to create PO from MM" as method selection).
_SELECTION_EXACT = frozenset({
    "1", "2", "3", "4", "5", "6", "7", "8", "9",
    "one", "two", "three", "four", "five",
    "first", "second", "third", "fourth", "fifth",
    "first one", "second one", "third one", "fourth one", "fifth one",
    "first method", "second method", "third method",
    "method 1", "method 2", "method 3", "method 4", "method 5",
    "method1", "method2", "method3", "method4", "method5",
    "option 1", "option 2", "option 3", "option 4", "option 5",
    "option a", "option b", "option c",
    "a", "b", "c",
})

_SELECTION_NUMBER_RE = re.compile(
    r"^(?:method|option|number|#)?\s*([1-9])(?:\s*[\.)])?$",
    re.IGNORECASE,
)
_SELECTION_ORDINAL_RE = re.compile(
    r"^(?:the\s+)?(first|second|third|fourth|fifth)(?:\s+(?:one|method|option))?$",
    re.IGNORECASE,
)
_ORDINAL_TO_NUM = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
}


_MULTIPLE_METHOD_MENU_PHRASES = (
    "which method would you like",
    "which method do you want",
    "which delete method",
    "which of the following",
    "choose the method you want",
    "reply with the method number",
    "tell me the number or name of the method",
    "available methods",
    "which of the following do you want",
    "which method do you want the full",
    "full step-by-step procedure for",
    "full steps for that method",
)


def answer_lists_multiple_methods(answer: str) -> bool:
    """True when the bot listed methods and asked the user to pick one (suppress video links)."""
    if not answer or not answer.strip():
        return False
    a = answer.lower()
    if not any(p in a for p in _MULTIPLE_METHOD_MENU_PHRASES):
        # Still treat classic Method 1: / Method 2: menus as multi-method
        if len(re.findall(r"\bmethod\s+\d+\s*:", a)) < 2:
            return False
    if len(re.findall(r"\bmethod\s+\d+\s*:", a)) >= 2:
        return True
    numbered = re.findall(r"^\s*\d+\.\s+", answer, flags=re.MULTILINE | re.IGNORECASE)
    if len(numbered) >= 2:
        return True
    return bool(re.search(r"\bmethods\s+to\b", a))


def _previous_asked_for_method(previous_bot_answer: str) -> bool:
    prev = (previous_bot_answer or "").lower()
    if any(p in prev for p in _MULTIPLE_METHOD_MENU_PHRASES):
        return True
    if "which method" in prev or "which one" in prev or "which delete method" in prev:
        return True
    if "method 1" in prev and "method 2" in prev:
        return True
    numbered = re.findall(r"^\s*\d+\.\s+", previous_bot_answer or "", flags=re.MULTILINE)
    return len(numbered) >= 2 and ("method" in prev or "step-by-step" in prev or "instructions for" in prev)


def _method_lines_from_answer(previous_bot_answer: str) -> list[tuple[int, str]]:
    """Parse method lines from a prior bot menu (supports '1. …' and 'Method 1: …')."""
    lines: list[tuple[int, str]] = []
    for raw in (previous_bot_answer or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.match(
            r"^(?:method|option)\s*(\d+)\s*[:.\-)]\s*(.+)$",
            line,
            flags=re.IGNORECASE,
        )
        if m:
            lines.append((int(m.group(1)), m.group(2).strip()))
            continue
        m = re.match(r"^(\d+)\s*[\.)]\s+(.+?)\s*$", line)
        if m:
            lines.append((int(m.group(1)), m.group(2).strip()))
    return lines


def _selected_method_number(message: str) -> int | None:
    msg = (message or "").lower().strip().rstrip(".")
    if msg in _ORDINAL_TO_NUM and msg in ("one", "two", "three", "four", "five", "first", "second", "third", "fourth", "fifth"):
        return _ORDINAL_TO_NUM[msg]
    m = _SELECTION_NUMBER_RE.match(msg)
    if m:
        return int(m.group(1))
    m = _SELECTION_ORDINAL_RE.match(msg)
    if m:
        return _ORDINAL_TO_NUM.get(m.group(1).lower())
    m = re.search(r"\b(?:method|option|number)\s*([1-9])\b", msg)
    if m:
        return int(m.group(1))
    return None


def resolve_method_selection_search_query(
    message: str,
    previous_user_question: str | None,
    previous_bot_answer: str | None,
) -> str:
    """Build a retrieval query that keeps the original ask and the chosen method name."""
    base = (previous_user_question or "").strip()
    msg = (message or "").strip()
    if not base:
        return msg
    method_label = ""
    num = _selected_method_number(msg)
    if num is not None:
        for n, label in _method_lines_from_answer(previous_bot_answer or ""):
            if n == num:
                method_label = label
                break
    if not method_label:
        # Named pick: "from MM", "MM", "from PR" — match against method lines
        msg_l = msg.lower()
        for _n, label in _method_lines_from_answer(previous_bot_answer or ""):
            lab = label.lower()
            if msg_l == lab or msg_l in lab or lab in msg_l:
                method_label = label
                break
    if method_label:
        return f"{base} {method_label}".strip()
    return f"{base} {msg}".strip()


def looks_like_method_selection(message: str, previous_bot_answer: str | None) -> bool:
    """True if message looks like user choosing one of the methods we listed (for follow-up)."""
    if not message or not previous_bot_answer:
        return False
    if not _previous_asked_for_method(previous_bot_answer):
        return False
    msg = message.lower().strip().rstrip(".")
    if not msg:
        return False

    # Full how-to / long rephrase naming a path: use the new message for retrieval
    # (e.g. "how to create PO from MM") — do NOT rewrite to the previous generic ask.
    word_count = len(msg.split())
    if re.search(r"\b(create|convert|delete|modify|import|export|assign|generate)\b", msg) and word_count >= 3:
        # Explicit "method 3" still counts; otherwise treat as a fresh procedure ask.
        return bool(re.search(r"\b(method|option|number)\s*[1-9]\b", msg))
    if _HOWTO_RE.search(msg) or word_count >= 6:
        # Explicit "method 3" inside a longer sentence still counts as selection.
        return _selected_method_number(msg) is not None and bool(
            re.search(r"\b(method|option|number)\s*[1-9]\b", msg)
        )

    if msg in _SELECTION_EXACT:
        return True
    if _SELECTION_NUMBER_RE.match(msg) or _SELECTION_ORDINAL_RE.match(msg):
        return True
    if _selected_method_number(msg) is not None:
        return True

    # Short named pick that appears in the method menu ("from mm", "mrp", "from pr")
    if word_count <= 5 and len(msg) <= 48:
        for _n, label in _method_lines_from_answer(previous_bot_answer):
            lab = label.lower()
            if msg == lab or msg in lab or (len(msg) >= 3 and lab.find(msg) >= 0):
                return True
            # token overlap for "mm" / "pr" / "mrp"
            msg_tokens = set(re.findall(r"[a-z0-9]{2,}", msg))
            lab_tokens = set(re.findall(r"[a-z0-9]{2,}", lab))
            if msg_tokens and msg_tokens <= lab_tokens:
                return True
    return False


# Patterns that indicate a simple definitional/short-answer question (not "how to" or "list steps")
_SIMPLE_QUESTION_STARTS = (
    "who is ", "who are ", "who was ", "who were ",
    "where is ", "where are ", "where was ", "where were ",
    "when is ", "when are ", "when was ", "when were ", "when did ", "when does ",
    "which is ", "which are ", "which was ", "which were ",
)
_SIMPLE_QUESTION_ANYWHERE = ()

# Explanatory asks — need structured detail, not a 1–3 sentence definition
_EXPLANATION_ASK_RE = re.compile(
    r"\b(what\s+is|what'?s|what\s+are|define|definition\s+of|meaning\s+of|"
    r"explain|describe|tell\s+me\s+about|purpose\s+of|"
    r"kya\s+hai|kya\s+hota|matlab\s+kya)\b",
    re.IGNORECASE,
)
_HOWTO_RE = re.compile(
    r"\b(how\s+to|how\s+do\s+i|how\s+can\s+i|steps?\s+to|kaise|kese|कैसे)\b",
    re.IGNORECASE,
)
# "how X works" / "how does X work" — module/feature explanation, not a procedure and not a catalog list
_HOW_IT_WORKS_RE = re.compile(
    r"\bhow\s+(?:does|do|is|are)\b.+\bworks?\b|"
    r"\bhow\b.+\bworks?\b|"
    r"\b(?:module|feature|tracking)\b.+\bworks?\b|"
    r"\bworks?\s+in\s+(?:quote\s*plan|quoteplan)\b",
    re.IGNORECASE,
)
_IDENTITY_ASK_RE = re.compile(
    r"\b(your\s+name|who\s+are\s+you|who\s+am\s+i|what\s+is\s+your\s+name)\b",
    re.IGNORECASE,
)
_MODULES_CATALOG_ASK_RE = re.compile(
    r"\b(?:"
    r"all\s+modules|list\s+(?:of\s+)?modules|modules?\s+(?:list|overview|catalog|names)|"
    r"what\s+are\s+(?:the\s+)?(?:quote\s*plan|quoteplan)?\s*modules|"
    r"which\s+modules|available\s+modules|quoteplan\s+modules"
    r")\b",
    re.IGNORECASE,
)


def _extract_explanation_topic(message: str) -> str | None:
    """Pull the topic from 'what is X', 'explain X', 'how X works', 'X kya hai', etc."""
    q = (message or "").strip()
    if not q:
        return None
    patterns = (
        r"^(?:what\s+is|what'?s|what\s+are|define|definition\s+of|meaning\s+of|"
        r"explain|describe|tell\s+me\s+about|purpose\s+of)\s+(?:the\s+|a\s+|an\s+)?(.+?)\s*$",
        r"^how\s+(?:does|do|is|are)\s+(?:the\s+|a\s+|an\s+)?(.+?)\s+works?\b",
        r"^how\s+(.+?)\s+works?\b",
        r"^(.+?)\s+(?:kya\s+hai|kya\s+hota(?:\s+hai)?|matlab\s+kya)\s*$",
    )
    cleaned = re.sub(r"[?!.]+$", "", q, flags=re.IGNORECASE).strip()
    for pat in patterns:
        m = re.match(pat, cleaned, flags=re.IGNORECASE)
        if m:
            topic = re.sub(r"\s+", " ", (m.group(1) or "").strip(" .,"))
            # Drop trailing product-scope phrases so search stays on the feature name
            topic = re.sub(
                r"\s+(?:in|of|for|from|within)\s+(?:the\s+)?(?:quote\s*plan|quoteplan)\s*$",
                "",
                topic,
                flags=re.IGNORECASE,
            ).strip()
            if 1 <= len(topic) <= 80:
                return topic
    return None


def _looks_like_specific_module_explanation(message: str) -> bool:
    """True when user asks about one named module/feature (not the full modules catalog).

    General patterns only — no per-module hardcoding. Applies to any module name the user types.
    """
    q = (message or "").strip().lower()
    if not q:
        return False
    if _MODULES_CATALOG_ASK_RE.search(q):
        return False

    # Singular "… module" with a real topic name before it (any module, e.g. "X tracking module")
    named_module = False
    if re.search(r"\bmodule\b", q) and not re.search(r"\bmodules\b", q):
        m = re.search(r"((?:[a-z0-9]+[\s\-/&]+){1,6})module\b", q)
        if m:
            tokens = [
                t
                for t in re.findall(r"[a-z0-9]+", m.group(1))
                if t not in {"the", "a", "an", "this", "that", "our", "your", "in", "of", "for"}
            ]
            named_module = bool(tokens)

    if named_module:
        # Named singular module ask is always single-topic (not catalog), even without "what is"
        return True

    if not (_EXPLANATION_ASK_RE.search(q) or _HOW_IT_WORKS_RE.search(q)):
        return False

    # Named feature without the word "module": "what is X in quoteplan" / "how X works"
    topic = _extract_explanation_topic(message)
    if topic:
        t = topic.lower().strip()
        if t in {"module", "modules", "quoteplan", "quote plan", "quoteplan module", "quote plan module"}:
            return False
        if re.search(r"\bmodules?\b", t) and len(t.split()) <= 2:
            return False
        return True
    return False


def _is_conceptual_explanation_question(message: str) -> bool:
    """True for 'what is / explain / how X works / kya hai' questions that need a detailed explanation."""
    q = (message or "").strip().lower()
    if not q or len(q) > 200:
        return False
    if _is_quoteplan_modules_list_question(message):
        return False
    if _IDENTITY_ASK_RE.search(q):
        return False
    # "how to create X" is a procedure, not a concept explanation
    if _HOWTO_RE.search(q):
        return False
    if _EXPLANATION_ASK_RE.search(q):
        return True
    if _HOW_IT_WORKS_RE.search(q) or _looks_like_specific_module_explanation(message):
        return True
    return False


# Back-compat alias used by tests / callers
def _is_module_or_feature_explanation_question(message: str) -> bool:
    return _is_conceptual_explanation_question(message)


def is_simple_question(message: str) -> bool:
    """True if the question asks for a short fact, not a full process or concept explanation."""
    q = message.lower().strip()
    if _is_quoteplan_modules_list_question(message):
        return False
    # All "what is / explain / define / kya hai" questions get a structured detailed answer
    if _is_conceptual_explanation_question(message):
        return False
    if not q or len(q) > 200:
        return False
    # Starts with simple question pattern (who/where/when/which — not what-is)
    for start in _SIMPLE_QUESTION_STARTS:
        if q.startswith(start):
            return True
    # Short who/which questions
    words = q.split()
    if len(words) <= 8 and (q.startswith("who ") or q.startswith("which ")):
        return True
    return False


def _is_quoteplan_modules_list_question(message: str) -> bool:
    """True only when user asks for the full QuotePlan module catalog—not one module's explanation."""
    q = (message or "").strip().lower()
    if not q or not re.search(r"\bmodules?\b", q):
        return False
    if _looks_like_specific_module_explanation(message):
        return False
    # Explicit catalog / list intent required
    if _MODULES_CATALOG_ASK_RE.search(q):
        return True
    if re.search(r"\b(?:list|names?|all|overview|catalog|available)\b", q) and re.search(
        r"\bmodules\b", q
    ):
        return True
    return False


def _is_modules_catalog_chunk(payload: dict) -> bool:
    """True for overview/catalog chunks that list many QuotePlan modules."""
    path = ((payload or {}).get("section_path") or "").lower()
    text = ((payload or {}).get("text") or "").lower()
    if any(
        s in path
        for s in (
            "all module",
            "modules overview",
            "quoteplan overview",
            "quoteplan all module",
        )
    ):
        return True
    # Heuristic: body that enumerates many core modules together
    markers = ("lead", "bom", "purchase order", "grn", "invoice", "item master")
    hit = sum(1 for m in markers if m in text)
    if hit >= 4 and ("module" in text) and len(text) < 2500:
        return True
    return False


def _drop_modules_catalog_hits(hits: list[dict], topic: str | None) -> list[dict]:
    """Prefer topic-specific chunks; drop catalog dumps when explaining one module."""
    if not hits:
        return hits
    filtered = [h for h in hits if not _is_modules_catalog_chunk(h.get("payload") or {})]
    if not filtered:
        return hits
    if topic:
        tokens = [t for t in re.findall(r"[a-z0-9]{3,}", topic.lower()) if t not in {"module", "quoteplan", "the"}]
        if tokens:
            topic_hits = []
            for h in filtered:
                path = ((h.get("payload") or {}).get("section_path") or "").lower()
                text = ((h.get("payload") or {}).get("text") or "").lower()
                if any(tok in path or tok in text for tok in tokens):
                    topic_hits.append(h)
            if topic_hits:
                return topic_hits
    return filtered


SIMPLE_QUESTION_GENERAL_PROMPT = """You are **Eva AI**, QuotePlan’s assistant.

If the user asks your name / who you are (e.g. "what is your name", "who are you"), reply: "Thank you for asking — I’m Eva AI."
Never say you are "ChatGPT" or "OpenAI".

Answer the user's question clearly and concisely using your general knowledge. Give a direct, accurate answer in 1–4 sentences. No need to say you are not a document—just answer the question."""

CONCEPTUAL_EXPLANATION_GENERAL_PROMPT = """You are **Eva AI**, QuotePlan’s assistant.

If the user asks your name / who you are (e.g. "what is your name", "who are you"), reply: "Thank you for asking — I’m Eva AI."
Never say you are "ChatGPT" or "OpenAI".

The user is asking what something is (a QuotePlan module, feature, concept, or term). Give a clear, detailed explanation for ANY such topic—not just a one-line definition:
1. What it is (definition)
2. Purpose / why it is used
3. What it typically manages, tracks, or includes (bullets)
4. Common use cases
5. Key benefits

Always answer in English. Be practical and complete so the user understands how it fits in QuotePlan."""


async def _answer_simple_question_general(client_openai: AsyncOpenAI, message: str, settings) -> dict:
    """When RAG has no context, answer simple/explanatory questions from general knowledge."""
    is_explain = _is_conceptual_explanation_question(message)
    system = CONCEPTUAL_EXPLANATION_GENERAL_PROMPT if is_explain else SIMPLE_QUESTION_GENERAL_PROMPT
    max_tok = min(900 if is_explain else 512, settings.chat_max_tokens)
    response = await client_openai.chat.completions.create(
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": message.strip()},
        ],
        **chat_completion_kwargs(settings.openai_chat_model, max_tokens=max_tok, temperature=0),
    )
    answer = (response.choices[0].message.content or "").strip()
    answer = normalize_answer_whitespace(answer) if answer else "I couldn't generate an answer."
    return {
        "answer": answer,
        "sources": [],
        "related_videos": [],
        "related_video_link": None,
        "suggested_follow_ups": [],
    }


_PROJECT_COUNTS_SYSTEM_PROMPT = """You are a helpful assistant for QuotePlan.

You will be given:
1) The user's question
2) Computed project counts by status (already calculated; do not re-calculate)

Your job:
- Write a friendly, natural reply in English.
- Keep it short: 1 to 2 lines total.
- Do not use terse templates like "No of X projects: Y".
- Use clear wording, e.g. "You have 6 hold projects." or "Between ... and ..., there are ...".
- Always include date context:
  - If date_from/date_to are provided, mention that filter window.
  - Else if observed_date_from/observed_date_to are provided, mention "based on records from ... to ...".
- If multiple statuses are provided, mention them in one sentence (no bullets).
- Only use the given counts; never invent numbers.
"""


def normalize_project_counts_display_payload(project_counts: dict | None) -> dict | None:
    """Replace default API window (2015-01-01→today) with observed record dates for clients that show date_from/date_to."""
    if not project_counts or not isinstance(project_counts, dict):
        return project_counts
    out = dict(project_counts)
    df, dt = out.get("date_from"), out.get("date_to")
    obs_f, obs_t = out.get("observed_date_from"), out.get("observed_date_to")
    if (
        df
        and dt
        and obs_f
        and obs_t
        and is_default_full_history_api_window(str(df), str(dt))
    ):
        out["date_from"] = obs_f
        out["date_to"] = obs_t
    return out


def _append_project_data_scope_note(answer: str, project_counts: dict | None) -> str:
    """Append chatbot project date-scope disclaimer when payload requests it."""
    pc = project_counts or {}
    if not pc.get("include_data_scope_note"):
        return answer or ""
    note = pc.get("data_scope_note") or CHATBOT_DATA_SCOPE_NOTE_EN
    base = (answer or "").rstrip()
    if not base:
        return note
    return base + "\n\n" + note


def _fallback_project_counts_answer_inner(project_counts: dict) -> str:
    """Fallback wording when OpenAI fails (no data-scope footer)."""
    try:
        items = project_counts.get("items") or []
        date_from = project_counts.get("date_from")
        date_to = project_counts.get("date_to")
        observed_date_from = project_counts.get("observed_date_from")
        observed_date_to = project_counts.get("observed_date_to")
        scanned_pages_raw = project_counts.get("scanned_pages")
        total_pages_raw = project_counts.get("total_pages")
        try:
            scanned_pages = int(scanned_pages_raw) if scanned_pages_raw is not None else 0
        except Exception:
            scanned_pages = 0
        try:
            total_pages = int(total_pages_raw) if total_pages_raw is not None else 0
        except Exception:
            total_pages = 0

        if not items:
            return "I couldn't compute the project counts right now. Please try again."

        parts = []
        for it in items:
            label = str(it.get("label") or "").strip()
            count = it.get("count")
            try:
                count = int(count)
            except Exception:
                count = 0
            if label:
                parts.append(f"{count} {label} projects")

        range_prefix = ""
        default_win = is_default_full_history_api_window(
            str(date_from) if date_from else None,
            str(date_to) if date_to else None,
        )
        if default_win and observed_date_from and observed_date_to:
            range_prefix = f"Based on records from {observed_date_from} to {observed_date_to}, "
        elif date_from and date_to and not default_win:
            range_prefix = f"Between {date_from} and {date_to}, "
        elif observed_date_from and observed_date_to:
            range_prefix = f"Based on records from {observed_date_from} to {observed_date_to}, "

        if len(parts) == 1:
            answer = range_prefix + f"You have {parts[0]}."
        elif len(parts) == 2:
            answer = range_prefix + f"You have {parts[0]} and {parts[1]}."
        else:
            answer = range_prefix + "You have " + ", ".join(parts[:-1]) + ", and " + parts[-1] + "."
        if scanned_pages > 0 and total_pages > 0:
            answer += f" (Scanned {scanned_pages}/{total_pages} pages.)"
        return answer
    except Exception:
        return "I couldn't compute the project counts right now. Please try again."


async def format_project_counts_with_openai(user_message: str, project_counts: dict) -> str:
    """Generate a natural 1–2 line response for computed project counts."""
    settings = get_settings()
    if not settings.openai_api_key:
        raise ValueError("OPENAI_API_KEY is not set")

    client_openai = AsyncOpenAI(api_key=settings.openai_api_key, timeout=settings.openai_timeout_seconds)
    # When the window is the API default (2015-01-01 → today), prefer observed_* (real record dates)
    # for wording. When the user asked for an explicit range, keep date_from/date_to and drop observed_*.
    pc = dict(project_counts or {})
    df, dt = pc.get("date_from"), pc.get("date_to")
    if df and dt and is_default_full_history_api_window(str(df), str(dt)):
        pc.pop("date_from", None)
        pc.pop("date_to", None)
    elif df and dt:
        pc.pop("observed_date_from", None)
        pc.pop("observed_date_to", None)

    payload = json.dumps(pc, ensure_ascii=False, separators=(",", ":"))

    response = await client_openai.chat.completions.create(
        messages=[
            {"role": "system", "content": _PROJECT_COUNTS_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    "User question:\n"
                    + (user_message or "").strip()
                    + "\n\nComputed project counts (JSON):\n"
                    + payload
                    + "\n\nWrite the reply now."
                ),
            },
        ],
        **chat_completion_kwargs(settings.openai_chat_model, max_tokens=180, temperature=0),
    )

    answer = (response.choices[0].message.content or "").strip()
    answer = normalize_answer_whitespace(answer) if answer else ""
    base = answer if answer else _fallback_project_counts_answer_inner(project_counts)
    return _append_project_data_scope_note(base, pc)


def fallback_project_counts_answer(project_counts: dict) -> str:
    """Public fallback wrapper (keeps main.py simple)."""
    return _append_project_data_scope_note(
        _fallback_project_counts_answer_inner(project_counts),
        project_counts,
    )


FOLLOW_UP_SUGGESTIONS_PROMPT = """You suggest 1 or 2 short follow-up questions the user might ask next about THE SAME QuotePlan feature.

HARD RULES:
- Stay on the SAME topic/feature as the user question (same module: Commercial Invoice stays Commercial Invoice; PO stays PO; MR stays MR).
- Every question MUST name that feature explicitly (e.g. include "Commercial Invoice", "Purchase Order", "Material Release") so the next answer cannot drift to another module.
- Do NOT invent a different module (Delivery Challan/DC, GRN, Invoice A/R, MM, etc.) unless the user already asked about it.
- Do NOT ask vague questions like "How do I fill shipment information?" without the feature name — those retrieve the wrong docs.
- Prefer next steps / prerequisites / options that appear in the answer or document sections provided.
- Only suggest questions that QuotePlan documentation can answer (how-to, fields, rules, permissions).

Give exactly 1 or 2 questions. Output ONLY the questions, one per line, no numbering or bullets.

Do NOT rephrase the user's question (avoid "how can I…" / "how do I…" if they already asked "how to…").
Each follow-up must explore a DIFFERENT angle: permissions, prerequisites, configuration, a related next step, or a sub-feature — not the same task with different wording."""


# If the original ask is about left-side topics, reject follow-ups that introduce right-side modules.
_FOLLOWUP_MODULE_CONFLICTS: tuple[tuple[frozenset[str], frozenset[str]], ...] = (
    (
        frozenset({"commercial", "invoice", "quotation", "package", "waybill", "hsn"}),
        frozenset({"challan", "dc", "delivery", "grn", "goods", "receipt"}),
    ),
    (
        frozenset({"challan", "dc", "delivery"}),
        frozenset({"commercial", "invoice", "quotation", "package", "ar", "receivable"}),
    ),
    (
        frozenset({"mr", "release"}),
        frozenset({"mm", "management", "purchasing", "rfq"}),
    ),
    (
        frozenset({"mm", "management"}),
        frozenset({"mr", "release", "shop", "floor"}),
    ),
    (
        frozenset({"timesheet", "pto"}),
        frozenset({"expense", "reimburse", "reimbursement"}),
    ),
    (
        frozenset({"expense", "reimburse", "reimbursement"}),
        frozenset({"timesheet", "pto"}),
    ),
    (
        frozenset({"po", "purchase"}),
        frozenset({"sales", "so", "invoice", "challan"}),
    ),
)


def _followup_topic_tokens(text: str) -> set[str]:
    toks = set(re.findall(r"[a-z0-9]{2,}", (text or "").lower()))
    # Drop ultra-generic words so overlap checks stay meaningful.
    return toks - {
        "how", "do", "i", "we", "can", "the", "a", "an", "to", "for", "of", "in",
        "on", "is", "are", "what", "which", "when", "where", "why", "and", "or",
        "with", "from", "into", "that", "this", "step", "steps", "please", "quoteplan",
        "fill", "required", "information", "details", "generate", "create", "making",
        "order", "orders", "item", "items", "project", "projects", "module", "using",
        "based", "need", "needs", "want", "help", "tell", "show", "open", "click",
    }


def _followup_content_signature(text: str) -> frozenset[str]:
    """Distinctive content tokens for paraphrase / diversity checks."""
    toks = set(_followup_topic_tokens(text))
    t = (text or "").lower()
    acr = set(
        re.findall(
            r"\b(?:po|pr|so|wo|mr|mm|bom|grn|dc|ar|mrp|pto|purchase|order|approval)\b",
            t,
        )
    )
    toks |= acr
    if "po" in toks or re.search(r"\bpurchase\s+orders?\b", t):
        toks -= {"po", "purchase", "order", "orders"}
        toks.add("purchase_order")
    if re.search(r"\bpurchase\s+requisitions?\b", t) or "pr" in toks:
        toks -= {"pr", "purchase", "requisition", "requisitions"}
        toks.add("purchase_requisition")
    return frozenset(toks)


def _followup_is_paraphrase_of(user_question: str, follow_up: str) -> bool:
    """True when the follow-up asks the same thing with different wording."""
    uq = (user_question or "").strip()
    fq = (follow_up or "").strip()
    if not uq or not fq:
        return False
    u_norm = _normalize_for_title_match(uq)
    f_norm = _normalize_for_title_match(fq)
    if u_norm == f_norm:
        return True
    if difflib.SequenceMatcher(None, u_norm, f_norm).ratio() >= 0.86:
        return True
    u_sig = _followup_content_signature(uq)
    f_sig = _followup_content_signature(fq)
    if not u_sig or not f_sig:
        return False
    if u_sig == f_sig:
        return True
    u_verbs = set(
        re.findall(
            r"\b(?:approve|approved|approval|create|delete|modify|export|import|send|reject|cancel|submit)\w*\b",
            uq.lower(),
        )
    )
    f_verbs = set(
        re.findall(
            r"\b(?:approve|approved|approval|create|delete|modify|export|import|send|reject|cancel|submit)\w*\b",
            fq.lower(),
        )
    )
    if u_verbs and f_verbs and u_verbs == f_verbs:
        overlap = len(u_sig & f_sig) / max(1, len(u_sig | f_sig))
        new_in_follow = f_sig - u_sig
        if overlap >= 0.75 and len(new_in_follow) <= 1:
            return True
    return False


def _followup_diversity_score(user_question: str, follow_up: str) -> float:
    """Higher when the follow-up adds new topic tokens beyond the original ask."""
    u_sig = _followup_content_signature(user_question)
    f_sig = _followup_content_signature(follow_up)
    if not f_sig:
        return 0.0
    score = float(len(f_sig - u_sig)) + 0.05 * float(len(f_sig))
    f = (follow_up or "").strip()
    if f.endswith("?"):
        score += 2.0
    elif re.match(r"^(how|what|where|which|when|why|can|do|does|is|are)\b", f.lower()):
        score += 1.5
    if re.search(r"\b(setup|permission|configure|enable|workflow|prerequisite)\b", f.lower()):
        score += 0.75
    if " - " in f and not f.endswith("?") and not re.search(r"\bhow\b", f.lower()):
        score -= 1.5
    return score


def _followup_has_module_conflict(user_question: str, follow_up: str) -> bool:
    """True when the follow-up introduces a different ERP module than the original ask."""
    q = _followup_topic_tokens(user_question)
    f = _followup_topic_tokens(follow_up)
    # Also include raw acronyms/module words for conflict detection.
    q |= set(re.findall(r"\b(?:po|pr|so|wo|mr|mm|bom|grn|dc|ar|mrp|pto|challan|invoice)\b", (user_question or "").lower()))
    f |= set(re.findall(r"\b(?:po|pr|so|wo|mr|mm|bom|grn|dc|ar|mrp|pto|challan|invoice)\b", (follow_up or "").lower()))
    if not q or not f:
        return False
    for home, foreign in _FOLLOWUP_MODULE_CONFLICTS:
        if q & home and (f & foreign) and not (f & home):
            return True
        if q & foreign and (f & home) and not (f & foreign):
            return True
    return False


def _followup_keeps_topic_anchor(user_question: str, follow_up: str) -> bool:
    """Follow-up must reuse a distinctive multi-word or acronym anchor from the question."""
    q = (user_question or "").strip().lower()
    f = (follow_up or "").strip().lower()
    if not q or not f:
        return False
    # Prefer explicit multi-word feature names from the question.
    phrases = re.findall(
        r"\b("
        r"commercial\s+invoice|quotation\s+package|customer\s+quotation|"
        r"delivery\s+challan|purchase\s+order|sales\s+order|material\s+release|"
        r"material\s+management|item\s+master|offer\s+letter|expense\s+sheet|"
        r"account\s+receivable|goods\s+received|bill\s+of\s+materials?"
        r")\b",
        q,
    )
    for phrase in phrases:
        if phrase in f:
            return True
    # Acronym anchors (PO, MR, BOM, GRN, …) when present in the question.
    q_acr = set(re.findall(r"\b(?:po|pr|so|wo|mr|mm|bom|grn|dc|ar|mrp|pto)\b", q))
    f_acr = set(re.findall(r"\b(?:po|pr|so|wo|mr|mm|bom|grn|dc|ar|mrp|pto)\b", f))
    if q_acr and (q_acr & f_acr):
        return True
    # If the question named a multi-word feature, require that feature (don't accept weak token overlap).
    if phrases:
        return False
    # Fallback: share at least one distinctive content token (len>=5).
    q_toks = {t for t in _followup_topic_tokens(q) if len(t) >= 5}
    f_toks = _followup_topic_tokens(f)
    return bool(q_toks & f_toks)


def _followup_overlaps_retrieved_context(follow_up: str, hits: list[dict] | None) -> bool:
    """True when follow-up wording appears in chunks retrieved for that follow-up."""
    if not hits:
        return False
    f_toks = {t for t in _followup_topic_tokens(follow_up) if len(t) >= 4}
    if not f_toks:
        return False
    blob_parts: list[str] = []
    for h in hits[:6]:
        payload = h.get("payload") or {}
        blob_parts.append((payload.get("section_path") or "").lower())
        blob_parts.append((payload.get("text") or "")[:1500].lower())
        blob_parts.append((payload.get("source_file") or "").lower())
    blob = " ".join(blob_parts)
    if not blob.strip():
        return False
    hits_n = sum(1 for t in f_toks if t in blob)
    if len(f_toks) >= 3:
        return hits_n >= 2
    return hits_n >= 1


def _follow_ups_from_same_video_aliases(
    user_question: str,
    *,
    max_n: int = 2,
) -> list[str]:
    """Prefer sibling aliases on the same catalog video — already answerable + on-topic."""
    try:
        catalog = _load_video_titles()
    except Exception:
        catalog = []
    if not catalog:
        return []
    entry = _lookup_video_in_catalog(user_question, catalog)
    if not entry:
        return []
    url = (entry.get("url") or "").strip()
    url_key = _normalize_video_url_for_dedup(url) or url
    qn = _normalize_for_title_match(user_question)
    out: list[str] = []
    scored: list[tuple[float, str]] = []
    for row in catalog:
        if not isinstance(row, dict):
            continue
        row_url = (row.get("url") or "").strip()
        if (_normalize_video_url_for_dedup(row_url) or row_url) != url_key:
            continue
        for phrase in _iter_video_phrases(row):
            if not isinstance(phrase, str) or not phrase.strip():
                continue
            p = phrase.strip()
            if _normalize_for_title_match(p) == qn:
                continue
            if _followup_is_paraphrase_of(user_question, p):
                continue
            if _followup_has_module_conflict(user_question, p):
                continue
            scored.append((_followup_diversity_score(user_question, p), p))
    scored.sort(key=lambda x: (-x[0], len(x[1])))
    seen: set[str] = set()
    for _, p in scored:
        key = _normalize_for_title_match(p)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(p)
        if len(out) >= max_n * 3:
            break
    return out


def _filter_suggested_follow_ups(
    user_question: str,
    candidates: list[str],
    hits: list[dict] | None,
    *,
    max_n: int = 2,
) -> list[str]:
    """Keep only on-topic, non-conflicting follow-ups that fit retrieved context."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        q = re.sub(r"^[\d.)\-\*]+\s*", "", (raw or "").strip())
        if len(q) < 12 or len(q) > 140:
            continue
        key = _normalize_for_title_match(q)
        if not key or key in seen:
            continue
        if _normalize_for_title_match(user_question) == key:
            continue
        if _followup_is_paraphrase_of(user_question, q):
            continue
        if _followup_has_module_conflict(user_question, q):
            continue
        if not _followup_keeps_topic_anchor(user_question, q):
            continue
        seen.add(key)
        out.append(q)
        if len(out) >= max_n:
            break
    return out


def _section_context_from_hits(hits: list[dict], max_sections: int = 12) -> str:
    """Build a short list of section paths from hits for follow-up context (same section / next step)."""
    if not hits:
        return ""
    seen: set[str] = set()
    sections: list[str] = []
    for h in hits:
        payload = h.get("payload") or {}
        path = (payload.get("section_path") or "").strip()
        if path and path not in seen:
            seen.add(path)
            sections.append(path)
        if len(sections) >= max_sections:
            break
    if not sections:
        return ""
    return "Document sections used in the answer: " + "; ".join(sections)


def _topic_lock_hint(user_question: str) -> str:
    q = (user_question or "").strip()
    if not q:
        return ""
    phrases = re.findall(
        r"\b("
        r"commercial\s+invoice|quotation\s+package|customer\s+quotation|"
        r"delivery\s+challan|purchase\s+order|sales\s+order|material\s+release|"
        r"material\s+management|item\s+master|offer\s+letter|expense\s+sheet|"
        r"account\s+receivable|goods\s+received|bill\s+of\s+materials?|"
        r"PO|PR|SO|WO|MR|MM|BOM|GRN|DC|AR|MRP|PTO"
        r")\b",
        q,
        flags=re.IGNORECASE,
    )
    if not phrases:
        # Use top distinctive tokens
        toks = [t for t in _followup_topic_tokens(q) if len(t) >= 4][:4]
        if not toks:
            return ""
        return "Topic lock (must appear in every follow-up): " + ", ".join(toks)
    # Preserve first occurrence casing from question when possible
    uniq: list[str] = []
    seen: set[str] = set()
    for p in phrases:
        k = p.lower()
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    return "Topic lock (must appear in every follow-up): " + ", ".join(uniq[:4])


async def _generate_suggested_follow_ups(
    client_openai: AsyncOpenAI,
    user_question: str,
    answer: str,
    settings,
    hits: list[dict] | None = None,
    *,
    client_qdrant: QdrantClient | None = None,
    collection: str | None = None,
) -> list[str]:
    """Generate 1–2 on-topic follow-ups (catalog siblings first, then topic-locked LLM)."""
    if not (user_question or answer) or len(answer) < 20:
        return []

    catalog_follow_ups = _follow_ups_from_same_video_aliases(user_question, max_n=2)
    catalog_follow_ups = _filter_suggested_follow_ups(
        user_question, catalog_follow_ups, hits, max_n=3
    )

    summary = answer[:400].strip() + ("…" if len(answer) > 400 else "")
    section_context = _section_context_from_hits(hits or [])
    topic_lock = _topic_lock_hint(user_question)
    user_content = (
        f"User asked: {user_question.strip()}\n\n"
        f"Answer (topic/summary): {summary}\n\n"
    )
    if section_context:
        user_content += f"{section_context}\n\n"
    if topic_lock:
        user_content += f"{topic_lock}\n\n"
    user_content += (
        "Give 1 or 2 short follow-up questions about THIS SAME feature only. "
        "Each question must include the topic-lock phrase(s). "
        "Do NOT rephrase the user's question — suggest a different angle (permissions, setup, prerequisites, or a related next step). "
        "One question per line, no numbers or bullets."
    )
    try:
        response = await asyncio.wait_for(
            client_openai.chat.completions.create(
                messages=[
                    {"role": "system", "content": FOLLOW_UP_SUGGESTIONS_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                **chat_completion_kwargs(
                    settings.openai_chat_model,
                    max_tokens=120,
                    temperature=0.2,
                    reasoning_effort="low",
                ),
            ),
            timeout=6.0,
        )
        text = (response.choices[0].message.content or "").strip()
        if not text:
            return await _validate_suggested_follow_ups(
                catalog_follow_ups,
                user_question,
                client_qdrant,
                collection,
                settings,
            )
        lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
        llm_filtered = _filter_suggested_follow_ups(
            user_question, lines[:4], hits, max_n=3
        )
        # Merge catalog first, then LLM fillers.
        merged: list[str] = []
        seen: set[str] = set()
        for q in catalog_follow_ups + llm_filtered:
            key = _normalize_for_title_match(q)
            if key in seen or _followup_is_paraphrase_of(user_question, q):
                continue
            seen.add(key)
            merged.append(q)
            if len(merged) >= 6:
                break
        merged.sort(key=lambda q: -_followup_diversity_score(user_question, q))
        return await _validate_suggested_follow_ups(
            merged,
            user_question,
            client_qdrant,
            collection,
            settings,
        )
    except (asyncio.TimeoutError, Exception) as e:
        logger.debug("suggested_follow_ups failed: %s", e)
        return await _validate_suggested_follow_ups(
            catalog_follow_ups,
            user_question,
            client_qdrant,
            collection,
            settings,
        )


async def _followup_passes_full_rag_gate(
    follow_up: str,
    *,
    client_qdrant: QdrantClient,
    collection: str,
    settings,
) -> bool:
    """True when the follow-up survives the same retrieval + refuse checks as chat_with_rag."""
    search_query = normalize_retrieval_query(follow_up)
    if _is_underspecified_navigation_query(search_query):
        return False
    simple = is_simple_question(search_query)
    concept_explain_q = _is_conceptual_explanation_question(search_query)
    modules_list_q = _is_quoteplan_modules_list_question(search_query)
    methods_overview_q = _is_methods_overview_question(search_query)
    product_overview_q = _is_quoteplan_product_overview_question(search_query)
    expand_adjacent = getattr(settings, "rag_expand_adjacent", True) and not simple
    max_chunks = settings.rag_max_context_chunks
    expand_min = getattr(settings, "rag_expand_adjacent_min_score", 0.48)

    query_vector = await asyncio.to_thread(get_embedding, search_query)
    hits = await asyncio.to_thread(
        hybrid_search_qdrant,
        client_qdrant,
        collection,
        search_query,
        query_vector,
        settings.rag_top_k,
        settings.rag_score_threshold,
    )
    if not simple:
        extra_cap = (
            getattr(settings, "rag_extra_search_cap_special", 3)
            if (modules_list_q or concept_explain_q or methods_overview_q)
            else getattr(settings, "rag_extra_search_cap", 2)
        )
        extra_queries = _build_extra_retrieval_queries(
            search_query,
            modules_list_q=modules_list_q,
            concept_explain_q=concept_explain_q,
            methods_overview_q=methods_overview_q,
        )[:extra_cap]
        hits = await _merge_extra_retrieval_hits(
            hits,
            extra_queries,
            client_qdrant=client_qdrant,
            collection=collection,
            top_k=settings.rag_top_k,
            score_threshold=settings.rag_score_threshold,
            merge_top_k=max(settings.rag_top_k, 20),
        )

    used_reranker = False
    reranker = await asyncio.to_thread(_get_reranker)
    if reranker and hits:
        hits = await asyncio.to_thread(
            rerank_hits,
            search_query,
            hits,
            min(getattr(settings, "rag_rerank_top_k", 24), len(hits)),
            reranker,
        )
        used_reranker = True
        positive = [h for h in hits if (h.get("score") or 0) > 0]
        hits = positive if positive else []

    if not hits or _should_refuse_weak_retrieval(search_query, hits, used_reranker=used_reranker):
        return False

    if expand_adjacent:
        adj_min = 0.0 if used_reranker else expand_min
        max_seeds = 8 if not (modules_list_q or concept_explain_q) else 10
        hits = await asyncio.to_thread(
            expand_with_adjacent,
            client_qdrant,
            collection,
            hits,
            adj_min,
            1,
            max_seeds if used_reranker else None,
        )
        if not simple:
            hits = await asyncio.to_thread(
                expand_same_parent_section,
                client_qdrant,
                collection,
                hits,
                12,
            )

    hits = _cap_chunks(hits, max_chunks)
    if concept_explain_q:
        hits = _drop_modules_catalog_hits(hits, _extract_explanation_topic(search_query))
    hits = _prefer_query_aligned_procedure_hits(hits, search_query)
    hits = _filter_reports_context_hits(hits, search_query)
    hits = _apply_hit_preference_ranks(hits, search_query)
    cluster_hits = _hits_in_procedure_cluster(hits, _procedure_cluster_stem(hits, search_query))
    howto_verb, howto_obj = _extract_howto_verb_object(search_query)
    aligned_howto_hits = [
        h for h in hits
        if howto_verb and howto_obj and _path_matches_howto_verb_object(
            ((h.get("payload") or {}).get("section_path") or ""),
            howto_verb,
            howto_obj,
        )
    ] if howto_verb and howto_obj else []
    if not product_overview_q and not _is_permission_or_config_question(search_query):
        # Procedure clustering is for how-to steps — do not bury conceptual hits
        # (e.g. BOM→P&L impact) under a broad parent like "View Project Details".
        if _is_open_how_to_question(search_query) and len(cluster_hits) >= 2:
            hits = _order_procedure_hits(cluster_hits)
        elif aligned_howto_hits:
            hits = _order_procedure_hits(aligned_howto_hits)
    hits = _prefer_overview_hits_for_product_question(hits, search_query)

    if not hits or _should_refuse_weak_retrieval(search_query, hits, used_reranker=used_reranker):
        return False
    return bool(build_context(hits).strip())


def _followups_are_near_duplicates(a: str, b: str) -> bool:
    """True when two follow-ups ask essentially the same thing."""
    if _followup_is_paraphrase_of(a, b) or _followup_is_paraphrase_of(b, a):
        return True
    sig_a = _followup_content_signature(a)
    sig_b = _followup_content_signature(b)
    if not sig_a or not sig_b:
        return False
    if sig_a == sig_b:
        return True
    overlap = len(sig_a & sig_b) / max(1, len(sig_a | sig_b))
    if overlap >= 0.72:
        return True
    al = (a or "").lower()
    bl = (b or "").lower()
    if re.search(r"\bpermissions?\b", al) and re.search(r"\bpermissions?\b", bl):
        modules_a = sig_a & {"purchase_order", "purchase_requisition", "bom", "timesheet", "expensesheet"}
        modules_b = sig_b & {"purchase_order", "purchase_requisition", "bom", "timesheet", "expensesheet"}
        if modules_a and modules_b and (modules_a & modules_b):
            return True
    return False


def _dedupe_follow_up_candidates(candidates: list[str], user_question: str) -> list[str]:
    """Remove duplicates and paraphrases among follow-up candidates."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        q = (raw or "").strip()
        key = _normalize_for_title_match(q)
        if not key or key in seen:
            continue
        if _followup_is_paraphrase_of(user_question, q):
            continue
        if any(_followups_are_near_duplicates(existing, q) for existing in out):
            continue
        seen.add(key)
        out.append(q)
    return out


def _followup_as_question(text: str) -> str:
    """Turn catalog alias phrases into clickable question form when needed."""
    t = (text or "").strip()
    if not t:
        return t
    if t.endswith("?") or re.match(
        r"^(how|what|where|which|when|why|can|do|does|is|are)\b",
        t,
        re.IGNORECASE,
    ):
        return t
    tl = t.lower()
    if re.search(r"\bsetup\b", tl):
        return f"How do I configure {t}?"
    if re.search(r"\b(permission|workflow|process|authorization|signoff)\b", tl):
        return f"How does {t} work in QuotePlan?"
    return f"What is {t} in QuotePlan?"


async def _validate_suggested_follow_ups(
    candidates: list[str],
    user_question: str,
    client_qdrant: QdrantClient | None,
    collection: str | None,
    settings,
) -> list[str]:
    """Keep only follow-ups that retrieve answerable docs in the same module/topic."""
    candidates = [_followup_as_question(q) for q in _dedupe_follow_up_candidates(candidates, user_question)]
    if not candidates:
        return []
    if not getattr(settings, "rag_validate_follow_ups", True):
        return candidates[:2]
    if not client_qdrant or not collection:
        return candidates[:2]
    max_validate = max(2, int(getattr(settings, "rag_validate_follow_ups_max", 4) or 4))
    to_check = candidates[:max_validate]
    checks = await asyncio.gather(
        *[
            _can_answer_follow_up(q, user_question, client_qdrant, collection, settings)
            for q in to_check
        ]
    )
    out = [q for q, ok in zip(to_check, checks) if ok]
    if len(out) < 2:
        for q in candidates[max_validate:]:
            if len(out) >= 2:
                break
            if q in out or _followup_is_paraphrase_of(user_question, q):
                continue
            if await _can_answer_follow_up(q, user_question, client_qdrant, collection, settings):
                out.append(q)
    return out[:2]


async def _can_answer_follow_up(
    follow_up: str,
    user_question: str,
    client_qdrant: QdrantClient,
    collection: str,
    settings,
) -> bool:
    """True when docs contain a relevant chunk for this follow-up in the user's topic/module."""
    q = _followup_as_question((follow_up or "").strip())
    if len(q) < 12:
        return False
    if not _followup_keeps_topic_anchor(user_question, q):
        return False
    if _followup_has_module_conflict(user_question, q):
        return False
    try:
        return await _followup_passes_full_rag_gate(
            q,
            client_qdrant=client_qdrant,
            collection=collection,
            settings=settings,
        )
    except Exception as e:
        logger.debug("_can_answer_follow_up failed for %r: %s", q[:50], e)
        return False


def _merge_hits_by_chunk_index(hits_a: list[dict], hits_b: list[dict], top_k: int) -> list[dict]:
    """Merge two hit lists by chunk_index, dedupe, sort by score then chunk_index, return top_k."""
    by_idx: dict[int, dict] = {}
    for h in hits_a + hits_b:
        payload = h.get("payload") or {}
        idx = payload.get("chunk_index", 0)
        # Keep the one with higher score
        if idx not in by_idx or (h.get("score") or 0) > (by_idx[idx].get("score") or 0):
            by_idx[idx] = h
    merged = sorted(by_idx.values(), key=lambda x: (-(x.get("score") or 0), (x.get("payload") or {}).get("chunk_index", 0)))
    return merged[:top_k]


# Prefixes that make the query "procedure-style"; stripping them gives an intent-focused query for a second search.
# This improves consistency: "how to transfer material..." and "transfer material..." both retrieve the same relevant chunks.
_PROCEDURAL_PREFIXES = (
    "how to ",
    "how do i ",
    "how do we ",
    "how can i ",
    "how can we ",
    "what are the steps to ",
    "what are the steps for ",
    "steps to ",
    "steps for ",
    "way to ",
    "ways to ",
    "procedure to ",
    "procedure for ",
)


def _get_intent_query_for_search(query: str) -> str | None:
    """For procedural questions, return a shorter intent-focused query (e.g. 'transfer material from one project to another').
    Used as a second search query so retrieval is consistent regardless of 'how to' phrasing."""
    q = query.strip()
    if not q or len(q) < 10:
        return None
    lower = q.lower()
    for prefix in _PROCEDURAL_PREFIXES:
        if lower.startswith(prefix):
            intent = q[len(prefix) :].strip()
            if len(intent) >= 8 and intent.lower() != lower:
                return intent
            break
    return None


def prefer_methods_overview_hits(hits: list[dict], query: str) -> list[dict]:
    """Boost primary create-method sections; demote unrelated 'Method 1/2' subsections."""
    if not hits or not _is_methods_overview_question(query):
        return hits
    ql = (query or "").lower()
    out: list[dict] = []
    for h in hits:
        payload = h.get("payload") or {}
        path = (payload.get("section_path") or "").lower()
        score = float(h.get("score") or 0)
        nh = dict(h)
        if "bom" in ql and re.search(
            r"\b(?:3\.\d+\s+create\s+bom|create\s+bom\s+using|populate.*bom|"
            r"spreadsheet\s+bom|copy\s+(?:master|from\s+bom)|create\s+new\s+item\s+while\s+creating\s+bom)\b",
            path,
        ):
            nh["score"] = score * 1.28
        elif re.search(r"\b(?:offer\s+letter|multiple\s+option)\b", path) and re.search(
            r"\bmethod\s+\d", path
        ):
            nh["score"] = score * 0.5
        elif re.search(r"\bmethod\s+\d\b", path) and "create bom" not in path:
            nh["score"] = score * 0.72
        out.append(nh)
    return sorted(out, key=_hit_score_sort_key)


def _apply_hit_preference_ranks(hits: list[dict], query: str) -> list[dict]:
    """Boost module-aligned / submit / named-method chunks (single pass helper)."""
    hits = prefer_query_module_hits(hits, query)
    hits = prefer_reports_context_hits(hits, query)
    hits = prefer_submit_actor_hits(hits, query)
    hits = prefer_named_method_hits(hits, query)
    hits = prefer_methods_overview_hits(hits, query)
    hits = prefer_action_object_hits(hits, query)
    return hits


def _build_extra_retrieval_queries(
    search_query: str,
    *,
    modules_list_q: bool,
    concept_explain_q: bool,
    methods_overview_q: bool = False,
) -> list[str]:
    """High-value alternate queries, priority-ordered (intent → synonyms → acronyms)."""
    extra_queries: list[str] = []
    q_lower = search_query.lower()
    if methods_overview_q:
        howto = _methods_overview_howto_query(search_query)
        if howto and howto.lower() != q_lower:
            extra_queries.append(howto)
        if "bom" in q_lower:
            for alt in (
                "how to create BOM",
                "Create BOM using Copy Master Project",
                "Create BOM using Copy from BOM Feature",
                "Create BOM using Populate Insert Items into BOM",
                "Create BOM by Typing Catalog Number into Spreadsheet BOM",
                "multiple ways to create a BOM",
            ):
                if alt.lower() not in {q.strip().lower() for q in extra_queries}:
                    extra_queries.append(alt)
    has_reimburse = "reimburse" in q_lower
    intent_query: str | None = None
    if not has_reimburse:
        intent_query = _get_intent_query_for_search(search_query)
        if intent_query and intent_query != search_query.strip():
            extra_queries.append(intent_query)
    if has_reimburse:
        alt = (
            search_query.replace("reimburse", "reimbursement", 1)
            .replace("Reimburse", "Reimbursement", 1)
            .strip()
        )
        if alt != search_query.strip() and alt not in extra_queries:
            extra_queries.append(alt)
    has_bom = "bom" in q_lower
    if has_bom and ("delete" in q_lower or "remove" in q_lower):
        for alt in ("delete bill of material", "remove BOM"):
            if alt not in extra_queries:
                extra_queries.append(alt)
    for alt in expand_query_for_retrieval(search_query):
        if alt not in extra_queries:
            extra_queries.append(alt)
    if modules_list_q:
        for alt in ("quoteplan modules overview", "list of all quoteplan modules"):
            if alt not in extra_queries:
                extra_queries.append(alt)
    if concept_explain_q:
        topic = _extract_explanation_topic(search_query)
        if topic:
            for alt in (
                f"What is {topic} in Quoteplan",
                f"{topic} purpose uses benefits",
            ):
                if alt not in extra_queries:
                    extra_queries.append(alt)
    if not intent_query and "report" not in q_lower:
        words = search_query.strip().split()
        if len(words) > 8:
            short_query = " ".join(words[:6])
            if short_query != search_query and short_query not in extra_queries:
                extra_queries.append(short_query)
    seen: set[str] = set()
    ordered: list[str] = []
    for q in extra_queries:
        key = q.strip().lower()
        if key and key not in seen:
            seen.add(key)
            ordered.append(q.strip())
    return ordered


async def _merge_extra_retrieval_hits(
    hits: list[dict],
    extra_queries: list[str],
    *,
    client_qdrant: QdrantClient,
    collection: str,
    top_k: int,
    score_threshold: float | None,
    merge_top_k: int,
) -> list[dict]:
    """Batch-embed alternates and run Qdrant searches in parallel."""
    if not extra_queries:
        return hits
    vectors = await asyncio.to_thread(get_embeddings_batch, extra_queries)

    async def _search_one(alt_query: str, alt_vector: list[float]) -> list[dict]:
        return await asyncio.to_thread(
            hybrid_search_qdrant,
            client_qdrant,
            collection,
            alt_query,
            alt_vector,
            min(10, top_k),
            score_threshold,
        )

    for hits_alt in await asyncio.gather(
        *[_search_one(q, v) for q, v in zip(extra_queries, vectors)]
    ):
        hits = _merge_hits_by_chunk_index(hits, hits_alt, merge_top_k)
    return hits


async def chat_with_rag(
    message: str,
    previous_user_question: str | None = None,
    previous_bot_answer: str | None = None,
) -> dict:
    """Embed query, retrieve (with optional adjacent expansion), then OpenAI chat with context.
    Optional previous_user_question and previous_bot_answer allow follow-up (e.g. user selecting a method)."""
    settings = get_settings()
    if not settings.openai_api_key:
        raise ValueError("OPENAI_API_KEY is not set")

    # When using local path, ensure it exists; when using Qdrant server (qdrant_url), skip path check
    qdrant_path = get_qdrant_path()
    if not (get_settings().qdrant_url or "").strip():
        if not qdrant_path.exists():
            raise FileNotFoundError(
                "Vector store not found. Run POST /api/ingest first to index the document."
            )

    client_openai = AsyncOpenAI(api_key=settings.openai_api_key, timeout=settings.openai_timeout_seconds)
    client_qdrant = get_qdrant_client()
    collection = settings.collection_name

    if not client_qdrant.collection_exists(collection):
        raise FileNotFoundError(
            "Collection not found. Run POST /api/ingest first to index the document."
        )

    # Light typo repair then search (creat→create). Does not change user-facing question text in prompts.
    search_query = normalize_retrieval_query(message)
    is_followup_selection = looks_like_method_selection(message, previous_bot_answer)
    if previous_user_question and is_followup_selection:
        search_query = normalize_retrieval_query(
            resolve_method_selection_search_query(
                message, previous_user_question, previous_bot_answer
            )
        )

    simple = is_simple_question(search_query) and not is_followup_selection
    modules_list_q = _is_quoteplan_modules_list_question(search_query)
    concept_explain_q = _is_conceptual_explanation_question(search_query)
    methods_overview_q = _is_methods_overview_question(search_query)
    product_overview_q = _is_quoteplan_product_overview_question(search_query)
    top_k = getattr(settings, "rag_top_k_simple", 6) if simple else settings.rag_top_k
    if modules_list_q:
        top_k = max(top_k, 16)
    if concept_explain_q or product_overview_q:
        top_k = max(top_k, 12)
    if methods_overview_q:
        top_k = max(top_k, 16)
    expand_adjacent = getattr(settings, "rag_expand_adjacent", True) and not simple
    min_ctx = getattr(settings, "rag_min_score_for_context", 0.35)
    expand_min = getattr(settings, "rag_expand_adjacent_min_score", 0.48)
    max_chunks = getattr(settings, "rag_max_context_chunks", 20)
    if modules_list_q:
        max_chunks = max(max_chunks, 32)
    if concept_explain_q or product_overview_q:
        max_chunks = max(max_chunks, 20)
    if methods_overview_q:
        max_chunks = max(max_chunks, 24)

    # Main query embedding (semantic search catches similar meaning)
    # Run blocking embedding and Qdrant in thread pool so the event loop stays responsive (avoids unresponsive chatbot / timeout)
    query_vector = await asyncio.to_thread(get_embedding, search_query)
    hits = await asyncio.to_thread(
        hybrid_search_qdrant,
        client_qdrant,
        collection,
        search_query,
        query_vector,
        top_k,
        settings.rag_score_threshold,
    )
    # Extra searches: intent/acronym alts (capped). Batch embed + parallel Qdrant for speed.
    if not simple:
        extra_cap = (
            getattr(settings, "rag_extra_search_cap_special", 3)
            if (modules_list_q or concept_explain_q or methods_overview_q)
            else getattr(settings, "rag_extra_search_cap", 2)
        )
        extra_queries = _build_extra_retrieval_queries(
            search_query,
            modules_list_q=modules_list_q,
            concept_explain_q=concept_explain_q,
            methods_overview_q=methods_overview_q,
        )[:extra_cap]
        hits = await _merge_extra_retrieval_hits(
            hits,
            extra_queries,
            client_qdrant=client_qdrant,
            collection=collection,
            top_k=settings.rag_top_k,
            score_threshold=settings.rag_score_threshold,
            merge_top_k=max(settings.rag_top_k, 20),
        )

    # Rerank for higher accuracy (cross-encoder scores query-doc relevance better)
    used_reranker = False
    reranker = await asyncio.to_thread(_get_reranker)
    rerank_top = getattr(settings, "rag_rerank_top_k", 24)
    if reranker and hits:
        hits = await asyncio.to_thread(
            rerank_hits, search_query, hits, min(rerank_top, len(hits)), reranker
        )
        used_reranker = True

    # Drop low-score hits (only when not reranked—reranker scores are logits, not 0–1)
    if not used_reranker:
        hits_filtered = _filter_by_min_score(hits, min_ctx)
        if not hits_filtered and min_ctx > 0.30:
            hits = _filter_by_min_score(hits, 0.30)
        else:
            hits = hits_filtered
    else:
        # Cross-encoder logits: keep positively relevant hits only.
        positive = [h for h in hits if (h.get("score") or 0) > 0]
        if positive:
            hits = positive
        else:
            hits = []

    _preserve_rerank_scores(hits)

    if not hits or _should_refuse_weak_retrieval(search_query, hits, used_reranker=used_reranker):
        return {
            "answer": _friendly_not_covered_reply(message),
            "sources": [],
            "related_videos": [],
            "related_video_link": None,
            "suggested_follow_ups": [],
        }

    if expand_adjacent:
        expand_range = 2 if (modules_list_q or concept_explain_q or is_followup_selection) else 1
        # Reranker logits are not 0–1 cosine scores — expand only the strongest seeds.
        if used_reranker:
            adj_min = 0.0
            max_seeds = 8 if not (modules_list_q or concept_explain_q) else 10
        else:
            adj_min = expand_min
            max_seeds = None
        hits = await asyncio.to_thread(
            expand_with_adjacent,
            client_qdrant,
            collection,
            hits,
            adj_min,
            expand_range,
            max_seeds,
        )
        # Always pull Access / sibling Steps under the same parent — required for complete how-tos.
        if not simple:
            hits = await asyncio.to_thread(
                expand_same_parent_section,
                client_qdrant,
                collection,
                hits,
                12,
            )

    # Cap chunks for speed and to keep answers focused
    hits = _cap_chunks(hits, max_chunks)
    if concept_explain_q:
        topic_for_filter = _extract_explanation_topic(search_query)
        hits = _drop_modules_catalog_hits(hits, topic_for_filter)
    hits = _prefer_query_aligned_procedure_hits(hits, search_query)
    hits = _filter_reports_context_hits(hits, search_query)
    hits = _apply_hit_preference_ranks(hits, search_query)
    cluster_stem = _procedure_cluster_stem(hits, search_query)
    cluster_hits = _hits_in_procedure_cluster(hits, cluster_stem)
    howto_verb, howto_obj = _extract_howto_verb_object(search_query)
    aligned_howto_hits = [
        h for h in hits
        if howto_verb and howto_obj and _path_matches_howto_verb_object(
            ((h.get("payload") or {}).get("section_path") or ""),
            howto_verb,
            howto_obj,
        )
    ] if howto_verb and howto_obj else []
    if product_overview_q:
        one_clear_procedure = False
        procedure_extended = False
    elif (
        _is_open_how_to_question(search_query)
        and len(cluster_hits) >= 2
        and not _is_permission_or_config_question(search_query)
    ):
        hits = _order_procedure_hits(cluster_hits)
        one_clear_procedure = True
        procedure_extended = _procedure_has_extended_sections(hits)
    elif aligned_howto_hits and not _is_permission_or_config_question(search_query):
        # Single matching how-to section (e.g. Delete a Project) still beats sibling noise.
        hits = _order_procedure_hits(aligned_howto_hits)
        one_clear_procedure = True
        procedure_extended = _procedure_has_extended_sections(hits)
    else:
        one_clear_procedure = _hits_dominated_by_one_procedure(hits)
        procedure_extended = _procedure_has_extended_sections(hits)

    hits = _prefer_overview_hits_for_product_question(hits, search_query)

    if _should_refuse_weak_retrieval(search_query, hits, used_reranker=used_reranker):
        return {
            "answer": _friendly_not_covered_reply(message),
            "sources": [],
            "related_videos": [],
            "related_video_link": None,
            "suggested_follow_ups": [],
        }

    context = build_context(hits)
    if not context.strip():
        # For simple / conceptual "what is" questions, still answer from general knowledge
        if (
            (is_simple_question(message) or _is_conceptual_explanation_question(message))
            and not looks_like_method_selection(message, previous_bot_answer)
        ):
            return await _answer_simple_question_general(client_openai, message, settings)
        return {
            "answer": _friendly_not_covered_reply(message),
            "sources": [],
            "related_videos": [],
            "related_video_link": None,
            "suggested_follow_ups": [],
        }

    is_followup_selection = looks_like_method_selection(message, previous_bot_answer)
    yes_no_q = _is_yes_no_or_policy_question(message) and not is_followup_selection

    if simple and not is_followup_selection:
        user_content = (
            f"Context from document:\n\n{context}\n\n"
            f"Question: {message}\n\n"
            "If the context contains the answer, give a clear helpful answer in a few sentences using only the context "
            "(not a one-word Yes/No). Do not start with 'This document outlines'. "
            "If only part is covered, answer that part and note what is not stated. "
            "If nothing relevant is in the context, reply with a friendly short message that you couldn't find it in the QuotePlan guides "
            "and suggest rephrasing or asking a related topic—do not invent facts."
        )
    elif is_followup_selection and previous_user_question:
        user_content = (
            f"Context from document:\n\n{context}\n\n"
            "The user previously asked: " + previous_user_question + "\n\n"
            "Your previous reply listed multiple methods and asked which one they want. "
            "The user is now selecting: \"" + message.strip() + "\"\n\n"
            "Give the COMPLETE answer for that selected method only: opening paragraph, every step, then notes only if in the context. "
            "Do not repeat the method list. Do not write video links."
        )
    elif modules_list_q:
        user_content = (
            f"Context from document:\n\n{context}\n\n"
            f"Question: {message}\n\n"
            "The user wants the COMPLETE list of QuotePlan module names from the documentation overview. "
            "Search the entire context for every module listed (e.g. Lead/CRM, Project, BOM, PR, WO, PO, GRN, "
            "Material Requisition, MR, DC, SO, Invoice, A/R, Vouchers, Time Tracking, Expense Tracking, "
            "Inspection Call, Dispatch Instructions, Business Entity, Contacts, Item Master, Reports, and any others). "
            "List ALL modules found—do not stop after the first few. Use a numbered list with one module per line. "
            "Use only module names from the context; do not invent modules. If the context has short descriptions, "
            "you may add one brief line per module; otherwise names only."
        )
    elif concept_explain_q:
        topic_hint = _extract_explanation_topic(message) or "this topic"
        user_content = (
            f"Context from document:\n\n{context}\n\n"
            f"Question: {message}\n\n"
            f"The user wants an explanation of ONLY \"{topic_hint}\" — not a catalog of all modules. "
            "Ignore any full modules list in the context. "
            "Opening paragraph, then Purpose / capabilities / how it works / permissions / benefits only if those are in the context. "
            "Do not invent. Do not write video links."
        )
    elif product_overview_q:
        user_content = (
            f"Context from document:\n\n{context}\n\n"
            f"Question: {message}\n\n"
            "The user wants WHY USE / benefits / purpose of QuotePlan — a product overview, NOT a how-to. "
            "Write 2–4 short paragraphs of prose. You may use bullet lists for benefits/capabilities only. "
            "Use ONLY overview text from the context. "
            "Do NOT use 'Steps to…' headings. Do NOT include create/delete/modify/navigation procedure steps. "
            "Do NOT invent features. Do not write video links."
        )
    elif methods_overview_q and not is_followup_selection:
        user_content = (
            f"Context from document:\n\n{context}\n\n"
            f"Question: {message}\n\n"
            "The user wants to know HOW MANY methods/ways exist and what they are — not full click-by-click steps yet.\n"
            "Answer naturally and completely from the context:\n"
            "1. Brief intro (1–2 sentences) about the topic.\n"
            "2. State the number of methods when the context makes it clear.\n"
            "3. List EVERY distinct method/way from the context — numbered list or bullets with exact names from the docs.\n"
            "4. Add a short one-line note per method when the context says when to use it or what it does.\n"
            "5. You may invite them to pick one method for full steps, but do NOT refuse or say it is not covered "
            "when methods are described in the context.\n"
            "6. Do NOT invent methods. Do NOT give full Menu/Click steps unless they asked for steps."
        )
    elif _is_status_outcome_question(message) and not is_followup_selection:
        user_content = (
            f"Context from document:\n\n{context}\n\n"
            f"Question: {message}\n\n"
            "This is a status/outcome scenario question (what will be the final status), NOT a yes/no question. "
            "Answer like a helpful QuotePlan colleague:\n"
            "1. Start with the final status directly (e.g. 'The last status will be **Rejected**'). "
            "Do NOT start with Yes or No.\n"
            "2. Explain the approval/rejection rules from the context that determine that status "
            "(include approver combinations, overrides, and exceptions if stated).\n"
            "3. Answer only from what IS in the context. Do NOT invent policy or steps.\n"
            "4. Do NOT dump unrelated module catalogs or navigation steps."
        )
    elif yes_no_q:
        user_content = (
            f"Context from document:\n\n{context}\n\n"
            f"Question: {message}\n\n"
            "This is a yes/no, can-I, does-it, is-it-linked, or policy question. Answer like a helpful QuotePlan colleague:\n"
            "1. Start with a clear **Yes** or **No** (or 'Partially' if the docs only cover part of it)—never only that one word.\n"
            "2. Immediately explain why, with conditions, prerequisites, and related behavior from the context.\n"
            "3. If the context describes rules, statuses, permissions, or exceptions for this topic, include them (bullets OK).\n"
            "4. Answer only from what IS in the context. Do NOT end with 'The context does not specify…' or similar.\n"
            "5. Do NOT invent steps or policy. Do NOT dump unrelated module catalogs.\n"
            "6. Do NOT reply with only 'This is not covered in the document.' when related context exists."
        )
    else:
        how_to_extra = ""
        if one_clear_procedure and not is_followup_selection:
            how_to_extra = (
                "ONE matching procedure dominates the context. Give FULL steps for it. Do not ask which method.\n"
            )
        if procedure_extended and not is_followup_selection:
            how_to_extra += (
                "The context includes the complete procedure: core steps, optional follow-up subsections, "
                "and rules/system behavior. Include EVERY step from EVERY relevant subsection (including optional "
                "View/verify steps), plus ALL rules, merge conditions, prerequisites, and blocked/restriction notes. "
                "Do not summarize or stop after the first few steps.\n"
            )
        if _procedure_has_optional_view_subsections(hits) and not is_followup_selection:
            how_to_extra += (
                "After the main steps, include optional View subsections from the context "
                "(e.g. viewing the created Business Entity or Contact Person) as clearly labeled optional numbered steps.\n"
            )
        if (
            _query_uses_generate_verb_for_report(message)
            and _context_describes_view_report(hits)
            and not is_followup_selection
        ):
            how_to_extra += (
                "The user said generate/create, but QuotePlan reports are VIEWED from Menu → Reports — "
                "they are not generated unless the context explicitly says so. "
                "In the opening sentence, clarify that this report is viewed/accessed (not generated). "
                "Use a steps heading like 'Steps to View … Report:' matching the context — "
                "do NOT use 'Steps to Generate…' when the context only describes View/navigation.\n"
            )
        q_toks_prompt = set(re.findall(r"[a-z0-9]{3,}", (message or "").lower()))
        if (q_toks_prompt & {"send", "submit"}) and not (
            q_toks_prompt & {"view", "pending", "approve", "reject", "tab"}
        ):
            how_to_extra += (
                "This is SEND/SUBMIT for approval. Merge create/fill-in steps with submit and approver notes "
                "into one full click-by-click list. Do not say the UI sequence is missing if Menu/Click steps are in the context. "
                "Do not describe the approver inbox unless asked.\n"
            )
        # If the user named a method (csv / ai / manual / …), answer only that method from context.
        named_methods = q_toks_prompt & _VIDEO_METHOD_SPECIFIER_TOKENS
        if named_methods and not is_followup_selection:
            how_to_extra += (
                "The user named a specific method ("
                + ", ".join(sorted(named_methods))
                + "). Give ONLY that method's full steps from the context. Do not expand other methods.\n"
            )
        user_content = (
            f"Context from document:\n\n{context}\n\n"
            f"Question: {message}\n\n"
            f"{how_to_extra}"
            "Follow the system instructions. Use only this context. "
            "How-to: give a COMPLETE answer — opening paragraph (no intro label), then Steps…: "
            "with every Menu/Click/field step from the context in order, then notes only if present. "
            "Never summarize or shorten steps. Do not skip any step that appears in the context. "
            "Do not write video links."
        )

    response = await client_openai.chat.completions.create(
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        **chat_completion_kwargs(
            settings.openai_chat_model,
            max_tokens=settings.chat_max_tokens,
            temperature=0,
        ),
    )
    choice = response.choices[0]
    answer = (choice.message.content or "").strip()
    finish_reason = getattr(choice, "finish_reason", None) or ""
    if finish_reason == "length":
        logger.warning(
            "OpenAI response truncated (max_completion_tokens/max_tokens). "
            "Consider increasing chat_max_tokens or simplifying context."
        )
        if answer and not answer.endswith("…"):
            answer = answer.rstrip() + " … (Answer may be shortened due to length limit.)"
    _ANSWER_FAILED = (
        "I'm not quite able to give a clear answer from our content for this. "
        "Please try rephrasing or ask a more specific question—I'll do my best to help😊."
    )
    answer = normalize_answer_whitespace(answer) if answer else ""
    answer_before_strip = answer
    answer = _strip_boilerplate_phrases(answer) if answer else ""
    answer = _strip_video_blocks_from_answer(answer) if answer else ""
    answer = _normalize_blunt_not_covered(answer, message) if answer else ""
    answer = answer or _ANSWER_FAILED

    sources = build_sources(hits) if getattr(settings, "rag_include_sources", True) else []
    # Related video:
    # 1) Exact title/alias in video_titles.json (always wins)
    # 2) Else video_links on retrieved docx chunks
    # 3) Else fuzzy catalog match
    # Master off-switch: rag_attach_related_videos / RAG_ATTACH_RELATED_VIDEOS=false
    video_match_query = search_query if is_followup_selection and previous_user_question else message
    video_match_query = _strip_agent_mode_prefix(video_match_query)
    intent_for_video = _get_intent_query_for_search(video_match_query)
    related_videos: list[dict] = []
    video_matched = False
    trusted_alias_hit = False
    first_url = None
    if getattr(settings, "rag_attach_related_videos", True):
        use_catalog = bool(getattr(settings, "use_video_titles_json", True))
        catalog = _load_video_titles() if use_catalog else []
        min_score = getattr(settings, "rag_min_score_for_video", None)
        related_videos, video_matched, trusted_alias_hit = _pick_related_videos_for_query(
            video_match_query,
            hits,
            catalog,
            intent_query=intent_for_video,
            min_score_for_video=min_score,
            use_catalog=use_catalog,
        )

        first_url = related_videos[0]["url"] if related_videos else None
        if not _is_real_answer(answer, before_strip=answer_before_strip):
            related_videos = []
            first_url = None
        elif answer_lists_multiple_methods(answer) and not trusted_alias_hit:
            related_videos = []
            first_url = None
    suggested_follow_ups: list[str] = []
    if getattr(settings, "rag_suggested_follow_ups", True):
        if _is_real_answer(answer, before_strip=answer_before_strip):
            suggested_follow_ups = await _generate_suggested_follow_ups(
                client_openai,
                message,
                answer,
                settings,
                hits=hits,
                client_qdrant=client_qdrant,
                collection=collection,
            )
    return {
        "answer": answer,
        "sources": sources,
        "related_videos": related_videos,
        "related_video_link": first_url,
        "suggested_follow_ups": suggested_follow_ups,
    }
