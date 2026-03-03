"""RAG: embed query (free model), search Qdrant, optionally rerank, expand adjacent chunks, build prompt, OpenAI chat."""
from __future__ import annotations

import asyncio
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

logger = logging.getLogger(__name__)

def normalize_answer_whitespace(text: str) -> str:
    """Collapse extra spaces and newlines so the answer displays cleanly."""
    if not text or not text.strip():
        return text.strip() if text else ""
    # Collapse multiple newlines to at most 2 (one blank line between paragraphs)
    normalized = re.sub(r"\n{3,}", "\n\n", text)
    # Collapse multiple spaces/tabs to a single space
    normalized = re.sub(r"[ \t]+", " ", normalized)
    # Strip each line's trailing space and strip overall
    normalized = "\n".join(line.rstrip() for line in normalized.split("\n"))
    normalized = normalized.strip()
    # Remove extra blank lines after section headings (heading line ending with : then \n\n+ → \n)
    normalized = _collapse_newlines_after_headings(normalized)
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
        # Is this line a section heading? (ends with :, and either ##/### or short and not a numbered step)
        stripped = line.strip()
        is_heading = (
            stripped.endswith(":")
            and len(stripped) <= 120
            and (stripped.startswith("##") or stripped.startswith("###") or not re.match(r"^\d+[.)]\s", stripped))
        )
        i += 1
        if is_heading:
            # Skip any following blank lines so we don't add extra space after heading
            while i < len(lines) and not lines[i].strip():
                i += 1
            if i < len(lines) and out:
                # Ensure single newline before next content (already have one from the line we added)
                pass
    return "\n".join(out)


# Patterns to remove from answer: model sometimes adds "Reference Video" or video URLs despite instructions
_REFERENCE_VIDEO_HEADING = re.compile(
    r"\n*(?:▶\s*)?(?:Reference\s+Video[^:\n]*|Video\s+for\s+[^:\n]+):\s*\n*",
    re.IGNORECASE,
)
_VIDEO_URL_LINE = re.compile(
    r"\n*(?:The\s+video\s+link\s+is:\s*)?(?:https?://(?:www\.)?(?:youtu\.be/|youtube\.com/)[^\s\n]+)\s*\n*",
    re.IGNORECASE,
)
# Single line that is only a video URL (possibly with "1. " prefix)
_VIDEO_ONLY_LINE = re.compile(
    r"\n*(?:\d+\.\s*)?(?:https?://(?:www\.)?(?:youtu\.be/|youtube\.com/)[^\s\n]+)\s*\n*",
    re.IGNORECASE,
)
# Line like "Create Delivery Challan: https://youtu.be/..." (title then URL; line ends with URL so we don't strip procedural steps)
_VIDEO_TITLE_URL_LINE = re.compile(
    r"\n^[^\n]{1,120}:\s*https?://(?:www\.)?(?:youtu\.be/|youtube\.com/)[^\s\n]+\s*$",
    re.IGNORECASE | re.MULTILINE,
)
# "Related Video :" or "Related Video ::" with optional trailing text—remove so we never show empty video label when no answer
# Match ASCII colon (:) or fullwidth colon (：) so we strip even when model uses different characters
_RELATED_VIDEO_LINE = re.compile(
    r"\n*\s*Related\s+Video\s*[:\uFF1A]+\s*[^\n]*",
    re.IGNORECASE,
)
# Fallback: line that is only "Related Video" + optional colons/spaces (no URL)—strip so we never show empty label
_RELATED_VIDEO_LINE_ONLY = re.compile(
    r"\n\s*Related\s+Video\s*[:\uFF1A\s]*\s*$",
    re.IGNORECASE | re.MULTILINE,
)


def _strip_video_blocks_from_answer(text: str) -> str:
    """Remove 'Reference Video...', 'Video for X:', 'Related Video :', and raw video URL lines from model answer so only our structured video links show."""
    if not text or not text.strip():
        return text
    out = text.strip()
    # Remove "Reference Video ...:" or "Video for X:" headings (including ▶ prefix)
    out = _REFERENCE_VIDEO_HEADING.sub("\n", out)
    # Remove "Related Video :" / "Related Video ::" lines (answer nahi hai to ye line bhi na dikhe)
    out = _RELATED_VIDEO_LINE.sub("\n", out)
    out = _RELATED_VIDEO_LINE_ONLY.sub("\n", out)
    # Remove lines like "Create Delivery Challan: https://youtu.be/..."
    out = _VIDEO_TITLE_URL_LINE.sub("\n", out)
    # Remove lines that are only video URLs (with optional "1. " etc.)
    out = _VIDEO_ONLY_LINE.sub("\n", out)
    out = _VIDEO_URL_LINE.sub("\n", out)
    # Collapse multiple newlines and trim
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out


# Phrases to remove when they appear at start/end of answer (model sometimes adds them despite instructions)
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


def _is_real_answer(answer: str) -> bool:
    """True only when the chatbot actually answered from the document (no follow-ups for fallbacks)."""
    if not answer or len(answer.strip()) < 20:
        return False
    a = answer.strip()
    for start in _NO_ANSWER_STARTS:
        if a.startswith(start):
            return False
    for phrase in _NO_ANSWER_CONTAINS:
        if phrase in a and (a == phrase or a.rstrip().endswith(phrase)):
            return False
    return True


def _strip_boilerplate_phrases(text: str) -> str:
    """Remove common meta-phrases from start/end of answer when the model added them by mistake."""
    if not text or not text.strip():
        return text
    out = text.strip()
    # Strip leading meta-phrases only when other content remains (don't strip the whole answer)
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


SYSTEM_PROMPT = """You are a production-grade document assistant. Give complete, professional answers from the document only—like a senior colleague who knows the material by heart. Nothing important may be missing; no invented content.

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
- When the document has a related video for the topic you answered, the system will attach the **correct** video (from the same section) with your answer automatically. Do NOT paste video links, "Reference Video", "Video for X:", or raw URLs (e.g. youtu.be, youtube.com) in your answer—write only the procedural or explanatory content; the correct video will be shown alongside when available.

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


def get_related_videos_from_hits(
    hits: list[dict],
    min_score_for_video: float | None = None,
    clear_winner_gap: float | None = None,
) -> list[dict]:
    """Return at most one related video only from the single best-matching hit (exact match).
    Only includes a video if it has both valid URL and valid title (no empty or punctuation-only titles).
    If the best hit has no valid video, return nothing — do not use a video from another chunk.
    - min_score_for_video: only return a video if the top hit's score >= this (avoids weak matches).
    - clear_winner_gap: when set and there are 2+ hits, only return a video if (best score - second score) >= this (avoids wrong video when top hit is borderline)."""
    if not hits:
        return []
    by_score = sorted(hits, key=lambda x: -(x.get("score") or 0))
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
    payload = best.get("payload") or {}
    result: list[dict] = []
    # New: video_links from document (extracted in ingest from docx hyperlinks per section)
    video_links = payload.get("video_links") or []
    if isinstance(video_links, list):
        for v in video_links:
            if isinstance(v, dict):
                url = (v.get("url") or v.get("link") or "").strip()
            else:
                continue
            if not url:
                continue
            raw_title = (v.get("title") or "").strip() or "Related video"
            title = raw_title if _is_valid_video_title(raw_title) else "Related video"
            # Only return one video; only include if title is valid (not punctuation-only)
            if _is_valid_video_title(raw_title) or title == "Related video":
                return [{"title": title, "url": url}]
    # Legacy: single video_url / video_title
    url = (payload.get("video_url") or "").strip()
    if url:
        raw_title = (payload.get("video_title") or "").strip() or "Related video"
        title = raw_title if _is_valid_video_title(raw_title) else "Related video"
        return [{"title": title, "url": url}]
    return []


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
    """Normalize string for title matching: strip, lower, collapse spaces."""
    if not s or not isinstance(s, str):
        return ""
    return re.sub(r"\s+", " ", s.strip().lower())


def _get_videos_by_title_match(query: str, video_titles: list[dict]) -> list[dict]:
    """If user query exactly or closely matches a video title, return that video so we can show it.
    Matches: exact (normalized), or query contained in title, or title contained in query."""
    if not query or not video_titles:
        return []
    qn = _normalize_for_title_match(query)
    if len(qn) < 3:
        return []
    result: list[dict] = []
    for v in video_titles:
        if not isinstance(v, dict):
            continue
        title = (v.get("title") or "").strip() or ""
        url = (v.get("url") or v.get("link") or "").strip()
        if not url:
            continue
        tn = _normalize_for_title_match(title)
        if not tn:
            continue
        if qn == tn or qn in tn or tn in qn:
            result.append({"title": title or "Related video", "url": url})
    return result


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


SIMPLE_QUESTION_GENERAL_PROMPT = """You are a helpful assistant. Answer the user's question clearly and concisely using your general knowledge. Give a direct, accurate answer in 1–4 sentences. No need to say you are not a document—just answer the question."""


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
    top_k = getattr(settings, "rag_top_k_simple", 6) if simple else settings.rag_top_k
    expand_adjacent = getattr(settings, "rag_expand_adjacent", True) and not simple
    min_ctx = getattr(settings, "rag_min_score_for_context", 0.35)
    expand_min = getattr(settings, "rag_expand_adjacent_min_score", 0.48)
    max_chunks = getattr(settings, "rag_max_context_chunks", 24)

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
        # For long questions, use a shortened query (one extra only to avoid timeout on complex queries)
        words = search_query.strip().split()
        if len(words) > 8:
            short_query = " ".join(words[:6])
            if short_query != search_query and short_query not in extra_queries:
                extra_queries.append(short_query)
        # Cap at 2 extra queries to prevent timeout on heavy questions (tracking PO, reimburse, Method 2, etc.)
        for alt_query in extra_queries[:2]:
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
        expand_range = 1  # ±1 for speed (was ±2)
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
    answer = _strip_boilerplate_phrases(answer) if answer else ""
    answer = _strip_video_blocks_from_answer(answer) if answer else ""
    answer = answer or _ANSWER_FAILED

    sources = build_sources(hits) if getattr(settings, "rag_include_sources", True) else []
    # Related video: ONLY from manual video_titles.json, based on the user's question text.
    # We do NOT use document-ingested video links anymore.
    video_titles_list = _load_video_titles()
    title_matched = _get_videos_by_title_match(message, video_titles_list)
    related_videos: list[dict] = []
    first_url = None
    if title_matched:
        for v in title_matched:
            url = (v.get("url") or "").strip()
            raw = (v.get("title") or "").strip() or ""
            if url and (_is_valid_video_title(raw) or raw == "Related video"):
                related_videos = [{"title": raw if _is_valid_video_title(raw) else "Related video", "url": url}]
                first_url = url
                break
    # When the model failed to generate a real answer, we still keep the manual video only if the question matched a title.
    if not _is_real_answer(answer) and not title_matched:
        related_videos = []
        first_url = None
    suggested_follow_ups: list[str] = []
    if _is_real_answer(answer):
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
