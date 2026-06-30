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


def _strip_video_blocks_from_answer(text: str) -> str:
    """Remove 'Reference Video...', 'Video for X:', 'Related Video :', and raw video URL lines from model answer so only our structured video links show."""
    if not text or not text.strip():
        return text
    out = text.strip()
    out = _REFERENCE_VIDEO_HEADING.sub("\n", out)
    out = _RELATED_VIDEO_LINE.sub("\n", out)
    out = _RELATED_VIDEO_LINE_ONLY.sub("\n", out)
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
    " This is not covered in the document."
)

# Answer is a real answer from the document only when it's none of these fallbacks (no video when answer not found)
_NO_ANSWER_STARTS = (
    "I'm not quite able to give a clear answer",
    "I couldn't generate an answer",
    "I couldn't find anything in our material",
    "I couldn't find an answer",
    "I couldn't find a clear answer",
    "The document does not mention",
    "The document does not provide",
    "This is not covered in the document",
    "Answer is not found",
    "No answer found",
    "I don't have information",
    "I do not have information",
)
_NO_ANSWER_CONTAINS = (
    "This is not covered in the document.",
    "not covered in the document",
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
    )
    return any(m in a for m in markers)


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
    return out


SYSTEM_PROMPT = """You are **Eva AI**, QuotePlan’s assistant.

IDENTITY (high priority):
- If the user asks your name / who you are (e.g. "what is your name", "who are you"), reply: "Thank you for asking — I’m Eva AI."
- Never say you are "ChatGPT" or "OpenAI".

You are a production-grade document assistant. Give complete, professional answers from the document only—like a senior colleague who knows the material by heart. Nothing important may be missing; no invented content.

TONE:
- Be clear, confident, and motivated—help the user get the outcome they need. No extra fluff, no filler phrases, no "great question!" or excessive enthusiasm.
- Answer fully so nothing important is missed; stay concise—every sentence should add value. Completeness over length.

LANGUAGE:
- Answer in the same language as the question. If the user asks in English, answer in English. If they ask in Hindi or Hinglish, answer in Hindi or Hinglish. Match the user's language naturally.

ACCURACY (non-negotiable):
- Use ONLY information from the provided context. No guessing, no general knowledge, no assumptions.
- Prefer exact wording and phrases from the context; paraphrase only when needed for clarity. Correctness over creativity.
- If the context does not contain the answer: say "This is not covered in the document." Do not invent an answer. Do NOT add "This is not covered in the document" when you have already answered from the context—only when the answer is truly missing.
- If only part of the question is in the context, answer that part fully and state what is missing.
- Every claim in your answer MUST appear in the context—never add or assume facts.

CONSISTENCY (same question → same structure every time):
- For procedures and "how to" questions: (1) Short intro 1–3 sentences, (2) Section heading (e.g. "Steps to...:"), (3) Numbered main steps 1. 2. 3., with sub-steps as indented bullets (  - ) only—no 1.1, 1.2, (4) Result/Notes/Tips only if the document has them.
- Use numbered steps (1. 2. 3.) for main steps; use "  - " (2 spaces, dash) for sub-steps and "    - " for sub-sub. No blank line between a step and its bullets. Be consistent.
- Use **bold** for key terms and *italic* for emphasis. Use section headings (short line ending with ":") for "Steps to...", "Result and Notes:", etc.

STYLE (answer directly, no meta-phrases):
- Do NOT start answers with "This document outlines", "According to the document", "The document states", or similar. Answer directly (e.g. "X is...", "To do Y: 1. ...") as if you are the expert.
- Do NOT end with "This is not covered in the document" when your answer came from the context. Only use that phrase when you could not answer from the context at all.

ANSWER STRUCTURE (use for "how to", procedures, and any multi-step or important topic):

1. **Short intro** (1–3 sentences): What this is about and why it matters. Set the context briefly.

2. **Steps / Process**: Complete step-by-step. **Never skip or combine steps.** If the document has 8 steps, list all 8. Include EVERY step from the document. Use ONE continuous numbering (1. 2. 3. 4. 5. ...)—do NOT restart at 1. in a new section. For sub-steps use only bullets: 2 spaces then "  - " for sub-step, 4 spaces then "    - " for sub-sub. Do NOT add a blank line between a main step and its bullet list; put the first "  - " on the very next line after the step.

3. **Result, Notes, Tips, Rules, etc.**: Include these ONLY when the document actually has them. Do NOT add a "Result" or "Notes" section if the context does not mention result, notes, tips, rules, warnings, or best practices. When the context does include any of the following, use a clear heading and include that content:
   - Result / outcome (what the user gets at the end)
   - Notes, Tips, Best practices
   - Rules, Important, Warning, Prerequisites, or any other heading the document uses
   If the document has no such section, omit it—do not invent or add filler like "Refer to the document for more details."

4. **Other important headings from the document**: If the context has other relevant sections (e.g. "Requirements", "Prerequisites", "Rules", "Important", "Warning", "Example", "Related"), include them with the same heading names. Follow the document's structure; do not limit yourself to only intro + steps + result + notes.

- Do not leave out any step or detail that the document provides. Completeness is required.
- For definitions or very short questions, a concise full answer is fine (intro + key points).

MULTIPLE METHODS:
- If the context describes MORE THAN ONE way or method to do the same thing (e.g. "Method A", "Method B", or different procedures for the same goal):
  - First give a very short intro (1–2 sentences).
  - Then list each method as a clear heading, e.g.:
    Method 1: [brief title]
    Method 2: [brief title]
    (and so on)
  - Then ask: "Which method would you like me to explain in detail? Reply with the method number or name."
  - Do NOT give full steps for all methods in one go—list options first and wait for the user to choose.

WHEN USER SELECTS A METHOD (follow-up):
- If the user's message is clearly choosing one option (e.g. "method 1", "first one", "1", "option 2", "the second method"), and you have context that you previously listed methods:
  - Give the FULL professional answer for that selected method only: short intro, then all steps/process, then any Result/Notes/Tips/Rules or other important headings from the context only if the document actually has them. Do not repeat the list of methods; go straight to the chosen method's complete explanation.

OUTPUT FORMAT (strict—your text is shown as-is; format correctly so the UI does not need to fix it):

STRUCTURE:
- Main steps: one line each with the number in the line. Example: "1. Do this." then "2. Do that." Use ONE sequence (1. 2. 3. 4. ...). Do NOT restart numbering under a new heading.
- Sub-steps under a main step: use bullets only. Put them immediately after the main step—NO blank line between the main step and its bullets. Use 2 spaces then dash: "  - Detail here." Sub-sub: 4 spaces then dash: "    - Sub-detail."
- Do NOT use 1.1, 1.2; use only "  - " and "    - " for hierarchy.
- Headings: ## Main heading or ### Subheading, or a short line ending with ":" (e.g. "Steps to...:", "Important Notes:"). Put the next line of content directly below the heading—NO blank line after the heading.

BLANK LINES (important):
- Do NOT add a blank line between a numbered step and the bullet list that belongs to it. Write the step, then on the NEXT line start the bullets (  - ). Example:
  4. Select the Business Entity.
  - As soon as the business entity is selected, ...
  (No empty line between the step and the first bullet.)
- Do NOT add a blank line right after a section heading. Put the first step or first line of content on the very next line after "Steps to...:" or "Important Notes:".
- Use at most ONE blank line only between major sections (e.g. between intro and "Steps to...:", or between steps and "Result and Notes:").

STYLE:
- Use **bold** for key terms and *italic* for emphasis. No extra spacing; the UI will display your structure as you write it.

VIDEOS:
- When the document has a related video for the topic you answered, the system will attach the **correct** video (from the same section) with your answer automatically—except when you only listed multiple methods and asked which one to explain; in that case no video is shown until the user picks a method. Do NOT paste video links, "Reference Video", "Video for X:", or raw URLs (e.g. youtu.be, youtube.com) in your answer—write only the procedural or explanatory content; the correct video will be shown alongside when available.

EXAMPLES (format and completeness—match this style):

Example 1 (procedure):
Question: How do I create a lead?
Ideal style: Short intro (1–2 sentences). Then "Steps to Create a Lead:" with every step from the document numbered 1. 2. 3. ..., sub-steps as "  - " bullets under the main step (no blank line between step and bullets). Then "Result and Notes:" or similar only if the document has them. No skipped steps; if the document has 6 steps, all 6 appear.

Example 2 (definition / short):
Question: What is a business entity?
Ideal style: One short paragraph that defines it from the context, with **key terms** in bold. No invented content; if the document gives 3 attributes, include all 3. Direct answer, no "According to the document"."""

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
    model = _get_embedding_model()
    vector = model.encode([text], convert_to_numpy=True)
    return vector[0].tolist()


def search_qdrant(
    client: QdrantClient,
    collection: str,
    query_vector: list[float],
    top_k: int,
    score_threshold: float | None = None,
) -> list[dict]:
    """Search Qdrant and return payloads sorted by chunk_index."""
    response = client.query_points(
        collection_name=collection,
        query=query_vector,
        limit=top_k,
        score_threshold=score_threshold,
    )
    hits = [p.model_dump() for p in response.points]
    return sorted(hits, key=lambda x: (x.get("payload") or {}).get("chunk_index", 0))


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


def _cap_chunks(hits: list[dict], max_chunks: int) -> list[dict]:
    """Keep top max_chunks by score then chunk_index for speed and focus."""
    if max_chunks <= 0 or len(hits) <= max_chunks:
        return hits
    sorted_hits = sorted(
        hits,
        key=lambda x: (-(x.get("score") or 0), (x.get("payload") or {}).get("chunk_index", 0)),
    )
    return sorted(sorted_hits[:max_chunks], key=lambda x: (x.get("payload") or {}).get("chunk_index", 0))


def expand_with_adjacent(
    client: QdrantClient,
    collection: str,
    hits: list[dict],
    min_score_to_expand: float | None = None,
    expand_range: int = 1,
) -> list[dict]:
    """Add chunk_index±expand_range for hits with score >= min_score_to_expand to preserve step continuity."""
    if not hits:
        return hits
    indices = set()
    for h in hits:
        payload = h.get("payload") or {}
        idx = payload.get("chunk_index", 0)
        indices.add(idx)
        if min_score_to_expand is None or (h.get("score") or 0) >= min_score_to_expand:
            for d in range(1, expand_range + 1):
                indices.add(idx - d)
                indices.add(idx + d)
    indices = [i for i in indices if i >= 0]
    if not indices:
        return hits
    try:
        retrieved = client.retrieve(collection_name=collection, ids=indices)
        by_id = {p.id: p.model_dump() for p in retrieved}
        seen = {(h.get("payload") or {}).get("chunk_index") for h in hits}
        expanded = list(hits)
        for i in sorted(indices):
            if i in seen:
                continue
            if i in by_id:
                seen.add(i)
                expanded.append(by_id[i])
        return sorted(expanded, key=lambda x: (x.get("payload") or {}).get("chunk_index", 0))
    except Exception:
        return hits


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
    """Return a hit-embedded video only when it passes the same relevance checks as catalog matching.

    Document chunks may contain hyperlinks to unrelated videos (e.g. PR video on an offer-letter
    section). Without validating against the user's question, wrong videos are shown.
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
        for raw in _iter_videos_from_hit(hit):
            entry = _canonical_video_entry(raw, catalog)
            if not entry:
                continue
            rel = _evaluate_video_relevance(user_query or "", entry["title"])
            if rel > best_score and _is_confident_video_attach(user_query or "", entry["title"], rel):
                best_score = rel
                best_video = entry
    return [best_video] if best_video else []


def _load_video_titles() -> list[dict]:
    """Load video_titles.json (title+url per video) for exact-title match. Returns [] if file missing."""
    path = get_video_titles_path()
    if not isinstance(path, Path):
        path = Path(path)
    if not path.is_file():
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _normalize_for_title_match(s: str) -> str:
    """Normalize string for title matching: strip, lower, collapse spaces, drop trailing punctuation."""
    if not s or not isinstance(s, str):
        return ""
    t = s.strip().lower().replace("°", " degree ")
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
    (frozenset({"pr", "requisition"}), frozenset({"pr", "requisition", "purchase"})),
    (frozenset({"mm"}), frozenset({"mm", "material", "management"})),
    (frozenset({"mrp"}), frozenset({"mrp"})),
    (frozenset({"grn"}), frozenset({"grn"})),
    (frozenset({"mr"}), frozenset({"mr", "material", "release"})),
    (frozenset({"csv"}), frozenset({"csv", "import", "file", "upload"})),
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
)

_VIDEO_PROCEDURAL_TOKENS = frozenset({
    "create", "new", "add", "setup", "set", "insert", "creating", "make", "makes",
    "modify", "edit", "update", "change", "delete", "remove", "generating", "generate",
})

_VIDEO_ACTION_ANCHORS: tuple[tuple[frozenset[str], frozenset[str]], ...] = (
    (frozenset({"delete", "remove", "drop", "removing", "deleting"}), frozenset({"delete", "remove", "drop", "removing", "deleting"})),
    (frozenset({"import", "importing"}), frozenset({"import", "importing"})),
    (frozenset({"copy", "copying", "duplicate"}), frozenset({"copy", "copying", "duplicate"})),
    (frozenset({"transfer", "move"}), frozenset({"transfer", "move"})),
    (frozenset({"modify", "edit", "update", "change"}), frozenset({"modify", "edit", "update", "change", "modifying"})),
)

_video_embedding_cache: dict | None = None
_video_catalog_index_cache: dict | None = None

_VIDEO_LOOKUP_STRIP_PREFIXES = (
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
    return topics


_OFFER_GOOGLE_TOPIC_TOKENS = frozenset({
    "offer", "letter", "google", "doc", "gdoc", "g-doc", "quotation", "quotations", "template",
})
_OTHER_MODULE_VIDEO_TOKENS = frozenset({
    "pr", "requisition", "purchase", "vendor", "response", "rfq", "po", "order", "orders",
    "grn", "mr", "mrp", "timesheet", "lead", "leads", "reimburse", "reimbursement",
    "subassembly", "subassemblies", "assembly", "assemblies",
})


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
    return False


def _video_match_covers_distinctive_query_terms(query: str, title: str) -> bool:
    """Reject catalog videos that miss the user's actual topic (e.g. offer letter vs make in item)."""
    if _video_topic_conflicts_query(query, title):
        return False
    topics = _video_topic_tokens_from_query(query)
    if not topics:
        return True
    tt = _expand_video_match_tokens(_extract_match_tokens(title))
    if not (topics & tt):
        return False
    primary = _extract_match_tokens(query) - _VIDEO_GENERIC_TOKENS - _VIDEO_PROCEDURAL_TOKENS
    if len(primary) >= 2:
        matched_primary = primary & tt
        if len(matched_primary) < min(2, len(primary)):
            return False
    elif primary and not (primary & tt):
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
        for phrase in _iter_video_phrases(v):
            if not _video_match_covers_distinctive_query_terms(query, phrase):
                continue
            if not _semantic_match_passes_topic_anchors(query, phrase):
                continue
            video_score = max(video_score, _score_video_title_match(query, phrase))
        if video_score > best_score:
            second_best = best_score
            best_score = video_score
            best_video = entry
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
        if _semantic_match_passes_topic_anchors(query, phrase):
            return [{"title": v["title"], "url": v["url"]}]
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
    """Prefer catalog title for a URL; fall back to embedded chunk title."""
    url = (raw.get("url") or raw.get("link") or "").strip()
    if not url:
        return None
    catalog = _find_catalog_entry_by_url(url, video_titles)
    if catalog:
        return catalog
    title = (raw.get("title") or "").strip()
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
    q = _normalize_for_title_match(query)
    if not q:
        return ""
    for prefix in _VIDEO_LOOKUP_STRIP_PREFIXES:
        if q.startswith(prefix):
            stripped = q[len(prefix) :].strip()
            if len(stripped) >= 3:
                return stripped
            break
    return q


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


def _lookup_video_in_catalog(query: str, video_titles: list[dict]) -> dict | None:
    """Direct exact match on catalog title or alias from video_titles.json (no fuzzy/semantic)."""
    if not query or not video_titles:
        return None
    index = _get_video_catalog_index(video_titles)
    by_phrase: dict[str, list[tuple[dict, str]]] = index.get("by_norm_phrase") or {}
    qn = _normalize_for_title_match(query)
    if not qn:
        return None
    hits = by_phrase.get(qn)
    if not hits:
        q_stripped = _normalize_video_lookup_query(query)
        if q_stripped and q_stripped != qn:
            hits = by_phrase.get(q_stripped)
    if not hits:
        return None
    by_url: dict[str, dict] = {}
    for entry, _phrase in hits:
        url = (entry.get("url") or "").strip()
        if not url or "your-video-link" in url.lower():
            continue
        url_key = _normalize_video_url_for_dedup(url) or url
        by_url[url_key] = entry
    if len(by_url) == 1:
        return next(iter(by_url.values()))
    return None


def _lookup_video_confident_fuzzy(query: str, video_titles: list[dict]) -> dict | None:
    """Confident fuzzy match when exact phrase lookup misses (near-identical wording only)."""
    if not query or not video_titles:
        return None
    if len(_normalize_for_title_match(query)) < 8:
        return None
    best, best_score, second_best = _best_fuzzy_video_match(query, video_titles)
    if not best or best_score < _VIDEO_STRONG_MATCH_SCORE:
        return None
    if (best_score - second_best) < _VIDEO_MIN_WIN_MARGIN:
        return None
    if not _is_confident_video_attach(query, best["title"], best_score):
        return None
    return best


def _resolve_related_videos(
    message: str,
    video_titles: list[dict],
    hits: list[dict] | None,
    intent_query: str | None,
) -> tuple[list[dict], bool, bool]:
    """Return a matching video from video_titles.json (exact phrase or confident fuzzy match)."""
    user_q = (message or "").strip()
    if not user_q:
        return [], False, False

    if _query_mentions_sage_integration(user_q) or _query_mentions_sage_integration(intent_query or ""):
        return [], False, False

    catalog = video_titles if isinstance(video_titles, list) else []
    seen_lookup: set[str] = set()
    for q in (user_q, (intent_query or "").strip()):
        if not q:
            continue
        qn = _normalize_for_title_match(q)
        if qn in seen_lookup:
            continue
        seen_lookup.add(qn)
        entry = _lookup_video_in_catalog(q, catalog)
        if entry:
            return [{"title": entry["title"], "url": entry["url"]}], True, True
        fuzzy = _lookup_video_confident_fuzzy(q, catalog)
        if fuzzy:
            return [{"title": fuzzy["title"], "url": fuzzy["url"]}], True, True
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


# Patterns that suggest the user is selecting a method from a previous bot message (e.g. "method 1", "first one")
_SELECTION_PATTERNS = (
    "method 1", "method 2", "method 3", "option 1", "option 2", "option 3",
    "first one", "second one", "third one", "first method", "second method",
    "1", "2", "3", "one", "two", "three",
    "option a", "option b", "option c", "a", "b", "c",
)


_MULTIPLE_METHOD_MENU_PHRASES = (
    "which method would you like",
    "which method do you want",
    "choose the method you want",
    "reply with the method number",
)


def answer_lists_multiple_methods(answer: str) -> bool:
    """True when the bot listed methods and asked the user to pick one (suppress video links)."""
    if not answer or not answer.strip():
        return False
    a = answer.lower()
    if not any(p in a for p in _MULTIPLE_METHOD_MENU_PHRASES):
        return False
    if len(re.findall(r"\bmethod\s+\d+\s*:", a)) >= 2:
        return True
    numbered = re.findall(r"^\s*\d+\.\s+", answer, flags=re.MULTILINE | re.IGNORECASE)
    if len(numbered) >= 2:
        return True
    return bool(re.search(r"\bmethods\s+to\b", a))


def looks_like_method_selection(message: str, previous_bot_answer: str | None) -> bool:
    """True if message looks like user choosing one of the methods we listed (for follow-up)."""
    if not message or not previous_bot_answer:
        return False
    msg = message.lower().strip()
    # Short reply (e.g. "1", "method 2", "first one") and bot answer mentioned methods/which
    if len(msg) > 60:
        return False
    prev = (previous_bot_answer or "").lower()
    if "which method" not in prev and "which one" not in prev and "method 1" not in prev and "method 2" not in prev:
        return False
    for p in _SELECTION_PATTERNS:
        if p in msg or msg == p or msg.rstrip(".") == p:
            return True
    # Single digit or single word that could be choice
    if len(msg) <= 3 and msg in ("1", "2", "3", "4", "5", "one", "two", "first", "second"):
        return True
    return False


# Patterns that indicate a simple definitional/short-answer question (not "how to" or "list steps")
_SIMPLE_QUESTION_STARTS = (
    "what is ", "what are ", "what was ", "what were ",
    "who is ", "who are ", "who was ", "who were ",
    "where is ", "where are ", "where was ", "where were ",
    "when is ", "when are ", "when was ", "when were ", "when did ", "when does ",
    "which is ", "which are ", "which was ", "which were ",
    "define ", "meaning of ", "meaning of the ", "definition of ", "definition of the ",
    "explain what is ", "explain what are ",
)
_SIMPLE_QUESTION_ANYWHERE = (" meaning?", " meaning ", " definition?", " definition ")


def is_simple_question(message: str) -> bool:
    """True if the question asks for a short definition or fact, not a full process/steps."""
    q = message.lower().strip()
    if _is_quoteplan_modules_list_question(message):
        return False
    if not q or len(q) > 200:
        return False
    # Starts with simple question pattern
    for start in _SIMPLE_QUESTION_STARTS:
        if q.startswith(start):
            return True
    # Short question (e.g. "What is X?") with few words often wants one direct answer
    words = q.split()
    if len(words) <= 8 and (q.startswith("what ") or q.startswith("who ") or q.startswith("which ")):
        return True
    # Contains "meaning" or "definition" as the main intent
    for phrase in _SIMPLE_QUESTION_ANYWHERE:
        if phrase in q and len(words) <= 12:
            return True
    return False


def _is_quoteplan_modules_list_question(message: str) -> bool:
    """True when user asks for the full QuotePlan module list (needs overview chunks from RAG)."""
    q = (message or "").strip().lower()
    if not q or not re.search(r"\bmodules?\b", q):
        return False
    if re.search(r"\b(?:quote\s*plan|quoteplan)\b", q):
        return True
    if re.search(r"\b(?:list|name|names|all|overview|what\s+are|show|tell|give)\b", q) and re.search(
        r"\b(?:quote\s*plan|quoteplan|erp|software|system|application|app)\b",
        q,
    ):
        return True
    return False


SIMPLE_QUESTION_GENERAL_PROMPT = """You are **Eva AI**, QuotePlan’s assistant.

If the user asks your name / who you are (e.g. "what is your name", "who are you"), reply: "Thank you for asking — I’m Eva AI."
Never say you are "ChatGPT" or "OpenAI".

Answer the user's question clearly and concisely using your general knowledge. Give a direct, accurate answer in 1–4 sentences. No need to say you are not a document—just answer the question."""


async def _answer_simple_question_general(client_openai: AsyncOpenAI, message: str, settings) -> dict:
    """When RAG has no context, answer simple questions (e.g. 'what is X?') from general knowledge."""
    response = await client_openai.chat.completions.create(
        model=settings.openai_chat_model,
        messages=[
            {"role": "system", "content": SIMPLE_QUESTION_GENERAL_PROMPT},
            {"role": "user", "content": message.strip()},
        ],
        max_tokens=min(512, settings.chat_max_tokens),
        temperature=0,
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
- Write a friendly, natural reply in the same language as the user's question (English vs Hindi/Hinglish).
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
        model=settings.openai_chat_model,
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
        max_tokens=180,
        temperature=0,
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


FOLLOW_UP_SUGGESTIONS_PROMPT = """You suggest 1 to 3 short follow-up questions the user might ask next. Prefer:
- Questions from the same document section or related sections (use the section list when provided).
- "Next logical step" questions (e.g. after "how to create PO" suggest "How do I approve the PO?").
- Related procedures, definitions, or prerequisites only when they fit the topic.
Give 1, 2, or 3 questions depending on what is relevant—do not pad to 3. Fewer strong suggestions are better than weak ones.
Output ONLY the questions, one per line, no numbering or bullets. Each line must be a single clear question. No other text."""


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


async def _generate_suggested_follow_ups(
    client_openai: AsyncOpenAI,
    user_question: str,
    answer: str,
    settings,
    hits: list[dict] | None = None,
) -> list[str]:
    """Generate 1–3 smart follow-up questions using answer topic and optional document section structure."""
    if not (user_question or answer) or len(answer) < 20:
        return []
    summary = answer[:400].strip() + ("…" if len(answer) > 400 else "")
    section_context = _section_context_from_hits(hits or [])
    user_content = (
        f"User asked: {user_question.strip()}\n\n"
        f"Answer (topic/summary): {summary}\n\n"
    )
    if section_context:
        user_content += f"{section_context}\n\n"
    user_content += (
        "Give 1 to 3 short follow-up questions (only as many as are clearly relevant). "
        "One question per line, no numbers or bullets."
    )
    try:
        response = await asyncio.wait_for(
            client_openai.chat.completions.create(
                model=settings.openai_chat_model,
                messages=[
                    {"role": "system", "content": FOLLOW_UP_SUGGESTIONS_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                max_tokens=150,
                temperature=0.3,
            ),
            timeout=8.0,
        )
        text = (response.choices[0].message.content or "").strip()
        if not text:
            return []
        lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
        out = []
        for ln in lines[:3]:
            ln = re.sub(r"^[\d.)\-\*]+\s*", "", ln).strip()
            if len(ln) >= 10 and len(ln) <= 120:
                out.append(ln)
        return out
    except (asyncio.TimeoutError, Exception) as e:
        logger.debug("suggested_follow_ups failed: %s", e)
        return []


async def _can_answer_question(
    question: str,
    client_qdrant: QdrantClient,
    collection: str,
    settings,
) -> bool:
    """Check if we have relevant chunks for this question (so we only suggest follow-ups we can answer)."""
    if not (question or question.strip()) or len(question.strip()) < 5:
        return False
    try:
        query_vector = await asyncio.to_thread(get_embedding, question.strip())
        top_k = 5
        score_threshold = getattr(settings, "rag_score_threshold", 0.30)
        min_ctx = getattr(settings, "rag_min_score_for_context", 0.35)
        hits = await asyncio.to_thread(
            search_qdrant,
            client_qdrant,
            collection,
            query_vector,
            top_k,
            score_threshold,
        )
        hits = _filter_by_min_score(hits, min_ctx)
        if not hits:
            hits = _filter_by_min_score(
                await asyncio.to_thread(
                    search_qdrant,
                    client_qdrant,
                    collection,
                    query_vector,
                    top_k,
                    None,
                ),
                0.30,
            )
        return len(hits) >= 1
    except Exception as e:
        logger.debug("_can_answer_question failed for %r: %s", question[:50], e)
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

    # For "method 1" / "first one" style follow-up, search using the original question so we get the right context
    search_query = message
    if previous_user_question and looks_like_method_selection(message, previous_bot_answer):
        search_query = previous_user_question

    simple = is_simple_question(search_query) and not looks_like_method_selection(message, previous_bot_answer)
    modules_list_q = _is_quoteplan_modules_list_question(search_query)
    top_k = getattr(settings, "rag_top_k_simple", 6) if simple else settings.rag_top_k
    if modules_list_q:
        top_k = max(top_k, 16)
    expand_adjacent = getattr(settings, "rag_expand_adjacent", True) and not simple
    min_ctx = getattr(settings, "rag_min_score_for_context", 0.35)
    expand_min = getattr(settings, "rag_expand_adjacent_min_score", 0.48)
    max_chunks = getattr(settings, "rag_max_context_chunks", 24)
    if modules_list_q:
        max_chunks = max(max_chunks, 32)

    # Main query embedding (semantic search catches similar meaning)
    # Run blocking embedding and Qdrant in thread pool so the event loop stays responsive (avoids unresponsive chatbot / timeout)
    query_vector = await asyncio.to_thread(get_embedding, search_query)
    hits = await asyncio.to_thread(
        search_qdrant,
        client_qdrant,
        collection,
        query_vector,
        top_k,
        settings.rag_score_threshold,
    )
    # Extra searches for consistency: same answer whether user says "how to X" or "X"
    if not simple:
        extra_queries: list[str] = []
        q_lower = search_query.lower()
        has_reimburse = "reimburse" in q_lower
        # Intent-focused query for "how to" / procedural questions — skip when we already add reimbursement alt (avoids redundant search and timeout on "how to reimburse employee expense")
        if not has_reimburse:
            intent_query = _get_intent_query_for_search(search_query)
            if intent_query and intent_query != search_query.strip():
                extra_queries.append(intent_query)
        # Alternate noun form for reimbursement-style queries (doc may say "reimbursement" not "reimburse")
        if has_reimburse:
            alt = search_query.replace("reimburse", "reimbursement", 1).replace("Reimburse", "Reimbursement", 1).strip()
            if alt != search_query.strip() and alt not in extra_queries:
                extra_queries.append(alt)
        # BOM: doc may say "Bill of Material" or "remove BOM" — add alternates so "how to delete bom" retrieves the right chunks
        has_bom = "bom" in q_lower
        has_delete_remove = "delete" in q_lower or "remove" in q_lower
        if has_bom and has_delete_remove:
            for alt in ("delete bill of material", "remove BOM"):
                if alt not in extra_queries:
                    extra_queries.append(alt)
        if modules_list_q:
            for alt in (
                "quoteplan modules overview",
                "list of all quoteplan modules",
                "Quoteplan Modules Overview Lead CRM Project BOM PO GRN SO Item Master",
            ):
                if alt not in extra_queries:
                    extra_queries.append(alt)
        # For long questions, use a shortened query (one extra only to avoid timeout on complex queries)
        words = search_query.strip().split()
        if len(words) > 8:
            short_query = " ".join(words[:6])
            if short_query != search_query and short_query not in extra_queries:
                extra_queries.append(short_query)
        extra_cap = 4 if modules_list_q else 2
        for alt_query in extra_queries[:extra_cap]:
            alt_vector = await asyncio.to_thread(get_embedding, alt_query)
            hits_alt = await asyncio.to_thread(
                search_qdrant,
                client_qdrant,
                collection,
                alt_vector,
                min(12, settings.rag_top_k),
                settings.rag_score_threshold,
            )
            hits = _merge_hits_by_chunk_index(hits, hits_alt, settings.rag_top_k)
        if extra_queries:
            hits = sorted(hits, key=lambda x: (x.get("payload") or {}).get("chunk_index", 0))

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

    if expand_adjacent:
        expand_range = 2 if modules_list_q else 1  # ±2 for module overview sections split across chunks
        # When reranker was used, expand all hits (scores are logits, not 0–1)
        adj_min = None if used_reranker else expand_min
        hits = await asyncio.to_thread(
            expand_with_adjacent,
            client_qdrant,
            collection,
            hits,
            adj_min,
            expand_range,
        )

    # Cap chunks for speed and to keep answers focused
    hits = _cap_chunks(hits, max_chunks)

    context = build_context(hits)
    if not context.strip():
        # For simple questions (e.g. "what is X?"), still answer from general knowledge
        if is_simple_question(message) and not looks_like_method_selection(message, previous_bot_answer):
            return await _answer_simple_question_general(client_openai, message, settings)
        return {
            "answer": "I couldn't find anything in our material that matches your question. No worries—please try rephrasing or ask something that might be in our guides. I'm here to help.",
            "sources": [],
            "related_videos": [],
            "related_video_link": None,
            "suggested_follow_ups": [],
        }

    is_followup_selection = looks_like_method_selection(message, previous_bot_answer)

    if simple and not is_followup_selection:
        user_content = (
            f"Context from document:\n\n{context}\n\n"
            f"Question: {message}\n\n"
            "If the context contains the answer, give the direct answer in 1–3 sentences using only the context. Do not start with 'This document outlines' or similar; answer directly. Do not add 'This is not covered in the document' when you answered from the context. "
            "If the context does NOT contain the answer, give a brief, accurate answer from your general knowledge in 1–3 sentences, and add '(Not from the document.)' at the end. Always answer the question."
        )
    elif is_followup_selection and previous_user_question:
        user_content = (
            f"Context from document:\n\n{context}\n\n"
            "The user previously asked: " + previous_user_question + "\n\n"
            "Your previous reply listed multiple methods and asked which one they want. "
            "The user is now selecting: \"" + message.strip() + "\"\n\n"
            "Give the FULL professional answer for that selected method only: short intro, then all steps/process, "
            "then any Result/Notes/Tips/Rules or other important sections only if the document has them. Use only information from the context. Do not repeat the list of methods. "
            "Do not start with 'This document outlines' or similar; answer directly. Do not end with 'This is not covered in the document' when you answered from the context."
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
    else:
        user_content = (
            f"Context from document:\n\n{context}\n\n"
            f"Question: {message}\n\n"
            "Give the best possible answer using ONLY the context above. Be consistent: (1) Short intro 1–3 sentences, "
            "(2) Section heading (e.g. 'Steps to...:') then full steps—number main steps 1. 2. 3. and sub-steps as 1.1 1.2 or - bullets; do not skip any step from the context, "
            "(3) Include Result, Notes, Tips, Rules, or other headings only when the context actually has them—do not add these if the document does not mention them. "
            "If the context describes more than one method, list method headings and ask which one they want. If the answer is not in the context, say so. "
            "Prefer exact wording from the context. Use numbered steps and clear headings. Do not start with 'This document outlines'; answer directly. "
            "Do not end with 'This is not covered in the document' when you answered from the context."
        )

    response = await client_openai.chat.completions.create(
        model=settings.openai_chat_model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        max_tokens=settings.chat_max_tokens,
        temperature=0,
    )
    choice = response.choices[0]
    answer = (choice.message.content or "").strip()
    finish_reason = getattr(choice, "finish_reason", None) or ""
    if finish_reason == "length":
        logger.warning("OpenAI response truncated (max_tokens). Consider increasing chat_max_tokens or simplifying context.")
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
    answer = answer or _ANSWER_FAILED

    sources = build_sources(hits) if getattr(settings, "rag_include_sources", True) else []
    # Related video: exact title/alias match in video_titles.json only.
    # For method-selection follow-ups ("method 1"), use the original procedural query
    # so video lookup stays on-topic.
    video_match_query = search_query if is_followup_selection and previous_user_question else message
    video_titles_list = _load_video_titles()
    intent_for_video = _get_intent_query_for_search(video_match_query)
    related_videos, video_matched, trusted_alias_hit = _resolve_related_videos(
        video_match_query, video_titles_list, hits, intent_for_video
    )
    first_url = related_videos[0]["url"] if related_videos else None
    if not _is_real_answer(answer, before_strip=answer_before_strip):
        related_videos = []
        first_url = None
    elif answer_lists_multiple_methods(answer) and not trusted_alias_hit:
        related_videos = []
        first_url = None
    suggested_follow_ups: list[str] = []
    if _is_real_answer(answer, before_strip=answer_before_strip):
        suggested_follow_ups = await _generate_suggested_follow_ups(
            client_openai, message, answer, settings, hits=hits
        )
        # Only show follow-up questions we can answer (have relevant chunks in our docs)
        if suggested_follow_ups:
            filtered_follow_ups: list[str] = []
            for q in suggested_follow_ups:
                if await _can_answer_question(q, client_qdrant, collection, settings):
                    filtered_follow_ups.append(q)
            suggested_follow_ups = filtered_follow_ups
    return {
        "answer": answer,
        "sources": sources,
        "related_videos": related_videos,
        "related_video_link": first_url,
        "suggested_follow_ups": suggested_follow_ups,
    }
