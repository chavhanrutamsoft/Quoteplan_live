"""Document ingestion: extract from docx with section hierarchy, chunk with overlap, store in Qdrant.
Video links are taken from (1) hyperlinks inside the document, (2) plain-text lines in format
'Title - https://...' (e.g. 'Video Link to Track Lead Activity- https://youtu.be/...'). Each link
is stored with the current section (heading); when the user asks about that topic, the video appears below the answer.
No external section_videos.json. Paragraphs and tables in document order (iter_inner_content)."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from qdrant_client.models import Distance, PointStruct, VectorParams, PayloadSchemaType
from sentence_transformers import SentenceTransformer

from backend.config import get_settings, get_doc_paths, get_qdrant_path, get_qdrant_client


# Larger chunks = fewer splits = less step loss. ~1000 tokens, overlap 100.
CHARS_PER_TOKEN = 4
MAX_CHUNK_TOKENS = 1000
OVERLAP_TOKENS = 100
OVERLAP_CHARS = OVERLAP_TOKENS * CHARS_PER_TOKEN
MAX_CHUNK_CHARS = MAX_CHUNK_TOKENS * CHARS_PER_TOKEN


def _get_heading_level(paragraph: Paragraph) -> int:
    """Return 1-9 for Heading 1-9, 0 for non-heading."""
    style = (paragraph.style and paragraph.style.name or "").strip()
    if not style:
        return 0
    match = re.match(r"heading\s*(\d+)", style, re.I)
    if match:
        return int(match.group(1))
    if "heading" in style.lower():
        return 1
    return 0


def _link_display_name(raw_title: str, url: str, section_name: str = "") -> str:
    """Return a display name for a link: use raw_title only if it's a real name, not a raw URL.
    If no name is set in the document, use section name (e.g. 'How to create BOM') or 'Related video'."""
    title = (raw_title or "").strip()
    if title and title != url and not (title.startswith("http://") or title.startswith("https://")):
        return title
    # Use section name when available (e.g. "BOM > How to create BOM" -> "How to create BOM"); no "Video:" prefix so UI shows clean title only
    if section_name:
        part = section_name.split(" > ")[-1].strip() if " > " in section_name else section_name.strip()
        if part:
            return part
    return "Related video"


def _table_to_text(table: Table) -> str:
    """Extract plain text from a table: each row on a line, cells separated by tab."""
    rows_text: list[str] = []
    for row in table.rows:
        cells = [ (cell.text or "").strip().replace("\n", " ") for cell in row.cells ]
        line = "\t".join(cells).strip()
        if line:
            rows_text.append(line)
    return "\n".join(rows_text) if rows_text else ""


def _is_generic_link_text(text: str, url: str) -> bool:
    """True if link display text is generic and we should prefer preceding run text as title."""
    t = (text or "").strip()
    if not t or t == url:
        return True
    if t.startswith("http://") or t.startswith("https://"):
        return True
    lower = t.lower()
    if lower in ("reference video", "related video", "watch video", "video", "link", "click here"):
        return True
    return False


def _looks_like_title(text: str) -> bool:
    """True if text could be a video/section title (use as link label when link text is generic)."""
    t = (text or "").strip()
    if not t or len(t) > 120:
        return False
    if t.startswith("http://") or t.startswith("https://"):
        return False
    if re.match(r"^\d+[.)]\s*$", t):
        return False
    return True


# Plain-text video line patterns (title + separator + URL)
_PLAIN_VIDEO_DASH = re.compile(
    r"^\s*(.+?)\s*[-–—]\s*(https?://[^\s]+)\s*$",
    re.IGNORECASE,
)
_PLAIN_VIDEO_COLON = re.compile(
    r"^\s*(.+?)\s*:\s*(https?://[^\s]+)\s*$",
    re.IGNORECASE,
)
# Tab-separated (e.g. from tables): "Title\thttps://..." or "Title\t\tURL"
_PLAIN_VIDEO_TAB = re.compile(
    r"^\s*(.+?)\t+(https?://[^\s]+)\s*$",
    re.IGNORECASE,
)
# Line that is only a URL
_PLAIN_VIDEO_URL_ONLY = re.compile(
    r"^\s*(https?://[^\s]+)\s*$",
    re.IGNORECASE,
)
# Any line containing a URL: capture text before first URL (fallback)
_PLAIN_VIDEO_ANY_URL = re.compile(
    r"^\s*(.*?)\s*(https?://[^\s]+)\s*$",
    re.IGNORECASE,
)


def _parse_one_video_line(line: str, section_name: str = "") -> dict[str, str] | None:
    """Parse one line into {title, url} if it looks like 'Title - URL' / 'Title: URL' / 'Title\tURL' / 'URL'."""
    line = line.strip()
    if not line:
        return None
    url: str = ""
    title: str = ""
    for pat in (_PLAIN_VIDEO_DASH, _PLAIN_VIDEO_COLON, _PLAIN_VIDEO_TAB):
        m = pat.match(line)
        if m:
            title = (m.group(1) or "").strip()
            url = (m.group(2) or "").strip()
            break
    if not url:
        m = _PLAIN_VIDEO_URL_ONLY.match(line)
        if m:
            url = (m.group(1) or "").strip()
            title = _link_display_name("", url, section_name)
    if not url or not (url.startswith("http://") or url.startswith("https://")):
        # Fallback: find first URL anywhere in line
        m = _PLAIN_VIDEO_ANY_URL.match(line)
        if m:
            title = (m.group(1) or "").strip()
            url = (m.group(2) or "").strip()
    if not url:
        return None
    if not title or title == url:
        title = _link_display_name("", url, section_name)
    else:
        # Strip leading "1." or "1\t" from table rows
        title = re.sub(r"^\d+[.)]?\s*\t?", "", title).strip() or title
    if len(title) > 80:
        title = title[:77].rstrip() + "..."
    return {"title": title, "url": url}


def _extract_plain_text_video_links(text: str, section_name: str = "") -> list[dict[str, str]]:
    """Extract video links from plain text: 'Title - URL', 'Title: URL', 'Title\\tURL', or 'URL' per line.
    Used for paragraphs and table rows when doc has title+link on same line (not as Word hyperlink)."""
    links: list[dict[str, str]] = []
    for line in (text or "").split("\n"):
        parsed = _parse_one_video_line(line, section_name)
        if parsed:
            links.append(parsed)
    return links


def _extract_links_from_paragraph(para: Paragraph, section_name: str = "") -> list[dict[str, str]]:
    """Extract external (http/https) hyperlinks from a paragraph as {title, url}. From document only.
    Uses link display text when set in Word; when generic (e.g. 'Reference Video'), uses preceding run text as title so each video shows a distinct clickable name."""
    links: list[dict[str, str]] = []
    try:
        prev_run_text = ""
        for item in (para.iter_inner_content() if hasattr(para, "iter_inner_content") else []):
            run_text = getattr(item, "text", None) or ""
            if type(item).__name__ == "Run":
                prev_run_text = run_text
                continue
            if type(item).__name__ != "Hyperlink":
                continue
            url = getattr(item, "url", None) or getattr(item, "address", None) or ""
            if isinstance(url, str):
                url = url.strip()
            if not url or not (url.startswith("http://") or url.startswith("https://")):
                continue
            raw_title = getattr(item, "text", None) or ""
            if _is_generic_link_text(raw_title, url) and _looks_like_title(prev_run_text):
                title = prev_run_text.strip()
                if len(title) > 80:
                    title = title[:77].rstrip() + "..."
            else:
                title = _link_display_name(raw_title, url, section_name)
            links.append({"title": title, "url": url})
            prev_run_text = ""
    except Exception:
        pass
    if links:
        return links
    try:
        for h in getattr(para, "hyperlinks", []):
            url = getattr(h, "url", None) or getattr(h, "address", None) or ""
            if isinstance(url, str):
                url = url.strip()
            if not url or not (url.startswith("http://") or url.startswith("https://")):
                continue
            raw_title = getattr(h, "text", None) or ""
            title = _link_display_name(raw_title, url, section_name)
            links.append({"title": title, "url": url})
    except Exception:
        pass
    return links


def extract_hierarchical_blocks(path: Path) -> list[dict[str, Any]]:
    """
    Extract document as blocks with full section path (Section > Subsection > Subsubsection).
    Each block has: path, content, and video_links (links extracted from that section in the docx).
    Uses document order (paragraphs and tables) so table content is assigned to the correct section.
    """
    doc = Document(path)
    blocks: list[dict[str, Any]] = []
    path_stack: list[tuple[int, str]] = []  # (level, title)
    current_content: list[str] = []
    current_links: list[dict[str, str]] = []  # {title, url} from hyperlinks in this section

    def path_titles_list() -> list[str]:
        return [t for _, t in path_stack]

    def path_str_now() -> str:
        titles = path_titles_list()
        return " > ".join(titles) if titles else "Document"

    def flush_content() -> None:
        content = "\n\n".join(current_content).strip() if current_content else ""
        if content or current_links:
            # Store block even when only video_links (e.g. section is just a heading with "Title - URL")
            if not content and current_links:
                content = "[Section: {}]".format(path_str_now())
            blocks.append({
                "path": path_titles_list().copy(),
                "path_str": path_str_now(),
                "content": content,
                "video_links": list(current_links),
            })
        current_content.clear()
        current_links.clear()

    for block in doc.iter_inner_content():
        if isinstance(block, Paragraph):
            para = block
            text = (para.text or "").strip()
            level = _get_heading_level(para)
            if level > 0:
                flush_content()
                while path_stack and path_stack[-1][0] >= level:
                    path_stack.pop()
                # Avoid empty heading titles (e.g. styled Heading with no text)
                title = text if text else "Untitled"
                path_stack.append((level, title))
                # Many docs put video links in heading lines (e.g. "Video Link to X- https://..."). Extract for this section.
                seen_urls = {ln["url"] for ln in current_links}
                for link in _extract_links_from_paragraph(para, section_name=path_str_now()):
                    url = link.get("url", "").strip()
                    if url and url not in seen_urls:
                        seen_urls.add(url)
                        current_links.append(link)
                if text:
                    for link in _extract_plain_text_video_links(text, section_name=path_str_now()):
                        url = link.get("url", "").strip()
                        if url and url not in seen_urls:
                            seen_urls.add(url)
                            current_links.append(link)
            else:
                if text:
                    current_content.append(text)
                seen_urls = {ln["url"] for ln in current_links}
                # 1) Hyperlinks from Word
                for link in _extract_links_from_paragraph(para, section_name=path_str_now()):
                    url = link.get("url", "").strip()
                    if url and url not in seen_urls:
                        seen_urls.add(url)
                        current_links.append(link)
                # 2) Plain-text lines "Title - https://..." (e.g. "Video Link to Track Lead Activity- https://youtu.be/...")
                for link in _extract_plain_text_video_links(text, section_name=path_str_now()):
                    url = link.get("url", "").strip()
                    if url and url not in seen_urls:
                        seen_urls.add(url)
                        current_links.append(link)
        elif isinstance(block, Table):
            table_text = _table_to_text(block).strip()
            if table_text:
                current_content.append(table_text)
                # Extract video links from table rows (e.g. "Title - URL" or "Title\tURL" per row)
                seen_urls = {ln["url"] for ln in current_links}
                for link in _extract_plain_text_video_links(table_text, section_name=path_str_now()):
                    url = link.get("url", "").strip()
                    if url and url not in seen_urls:
                        seen_urls.add(url)
                        current_links.append(link)

    flush_content()
    return merge_video_blocks_with_steps(blocks)


_YOUTUBE_RE = re.compile(r"(?:youtu\.be|youtube\.com)", re.IGNORECASE)


def _strip_section_prefix(content: str) -> str:
    return re.sub(r"^\[Section:[^\]]*\]\s*", "", content or "", flags=re.IGNORECASE).strip()


def _is_thin_video_block(content: str, video_links: list | None) -> bool:
    """True when block is mostly a video title/URL with little procedure text."""
    body = _strip_section_prefix(content)
    without_urls = re.sub(r"https?://\S+", "", body).strip()
    without_urls = re.sub(r"\s+", " ", without_urls).strip(" -–—|:")
    if (video_links or []) and len(without_urls) < 80:
        return True
    if _YOUTUBE_RE.search(body) and len(without_urls) < 80:
        return True
    return False


def _is_steps_path(path_str: str) -> bool:
    last = (path_str or "").split(" > ")[-1].strip().lower().rstrip(":")
    return bool(re.match(r"^steps?\b", last))


def _dedupe_video_links(links: list[dict[str, str]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for link in links or []:
        if not isinstance(link, dict):
            continue
        url = (link.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        out.append(link)
    return out


def merge_video_blocks_with_steps(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge thin video-only sections into the following Steps child.

    RAG docs often place the YouTube line under an H2 and the procedure under a
    following H3 'Steps:'. Keeping them separate made embeddings retrieve the
    video stub without steps (LLM answered 'not covered') and left video_links
    only on the stub chunk.
    """
    if not blocks:
        return blocks
    merged: list[dict[str, Any]] = []
    i = 0
    while i < len(blocks):
        cur = blocks[i]
        if i + 1 < len(blocks):
            nxt = blocks[i + 1]
            cur_path = cur.get("path") or []
            nxt_path = nxt.get("path") or []
            cur_links = cur.get("video_links") or []
            thin = _is_thin_video_block(cur.get("content") or "", cur_links)
            steps_child = (
                thin
                and _is_steps_path(nxt.get("path_str") or "")
                and bool(cur_path)
                and len(nxt_path) == len(cur_path) + 1
                and nxt_path[:-1] == cur_path
            )
            if steps_child:
                body_cur = _strip_section_prefix(cur.get("content") or "")
                body_nxt = _strip_section_prefix(nxt.get("content") or "")
                combined = "\n\n".join(p for p in (body_cur, body_nxt) if p).strip()
                merged.append({
                    "path": list(cur_path),
                    "path_str": cur.get("path_str") or " > ".join(cur_path),
                    "content": combined,
                    "video_links": _dedupe_video_links(
                        list(cur_links) + list(nxt.get("video_links") or [])
                    ),
                })
                i += 2
                continue
            # Thin video followed by any Steps descendant: copy videos onto steps block
            if (
                thin
                and _is_steps_path(nxt.get("path_str") or "")
                and cur_path
                and len(nxt_path) > len(cur_path)
                and nxt_path[: len(cur_path)] == cur_path
            ):
                nxt = dict(nxt)
                nxt["video_links"] = _dedupe_video_links(
                    list(cur_links) + list(nxt.get("video_links") or [])
                )
                # Keep thin parent (for title match) AND enriched steps
                merged.append(cur)
                merged.append(nxt)
                i += 2
                continue
        merged.append(cur)
        i += 1
    return merged


def _split_long_content(
    content: str,
    path_str: str,
    overlap_chars: int = OVERLAP_CHARS,
) -> list[str]:
    """Split long content by paragraphs with overlap. Prefer not splitting numbered steps (1. 2. 3.).
    Each part is prefixed with section path for RAG context."""
    prefix = f"[Section: {path_str}]\n\n" if path_str else ""
    if len(content) <= MAX_CHUNK_CHARS:
        return [prefix + content] if content.strip() else []
    parts: list[str] = []
    paragraphs = [p.strip() for p in content.split("\n\n") if p.strip()]
    current: list[str] = []
    current_len = 0

    for p in paragraphs:
        p_len = len(p) + 2
        over_limit = current_len + p_len > MAX_CHUNK_CHARS and current
        if over_limit:
            chunk_text = "\n\n".join(current)
            parts.append(prefix + chunk_text)
            overlap_buf: list[str] = []
            overlap_len = 0
            for j in range(len(current) - 1, -1, -1):
                if overlap_len + len(current[j]) + 2 <= overlap_chars:
                    overlap_buf.append(current[j])
                    overlap_len += len(current[j]) + 2
                else:
                    break
            overlap_buf.reverse()
            current = overlap_buf
            current_len = sum(len(x) + 2 for x in current)
        current.append(p)
        current_len += p_len

    if current:
        parts.append(prefix + "\n\n".join(current))
    return parts


def build_chunks(
    blocks: list[dict[str, Any]],
    source_file: str,
    *,
    module_prefix: str | None = None,
    start_index: int = 0,
) -> list[dict[str, Any]]:
    """Build chunks with section path and video_links from the document (no external JSON).

    If module_prefix is set, section_path and [Section: ...] become
    \"{module_prefix} > {path}\" for module-aware retrieval.
    """
    chunks: list[dict[str, Any]] = []
    chunk_index = start_index
    for block in blocks:
        path_str = block.get("path_str") or "Document"
        if module_prefix:
            path_str = f"{module_prefix} > {path_str}"
        content = (block.get("content") or "").strip()
        if not content:
            continue
        video_links = block.get("video_links") or []  # from docx hyperlinks in this section
        sub_chunks = _split_long_content(content, path_str)
        for sub in sub_chunks:
            if not sub.strip():
                continue
            chunks.append({
                "text": sub,
                "source_file": source_file,
                "section_path": path_str,
                "path_list": block.get("path") or [],
                "chunk_index": chunk_index,
                "video_links": video_links,
            })
            chunk_index += 1
    return chunks


# Batch size for encoding to avoid OOM on very large documents
EMBEDDING_BATCH_SIZE = 64

# Qdrant rejects a single upsert body >32MB by default; batch so large doc ingests succeed.
# Chat/query performance is unchanged (same indexed data); only ingest sends multiple requests.
QDRANT_UPSERT_BATCH_POINTS = 100


def get_embeddings(model: SentenceTransformer, texts: list[str]) -> list[list[float]]:
    """Get embeddings for a list of texts using sentence-transformers (batched encode)."""
    all_vectors: list[list[float]] = []
    for i in range(0, len(texts), EMBEDDING_BATCH_SIZE):
        batch = texts[i : i + EMBEDDING_BATCH_SIZE]
        vectors = model.encode(batch, convert_to_numpy=True)
        all_vectors.extend([v.tolist() for v in vectors])
    return all_vectors


def run_ingest() -> dict[str, Any]:
    """Run full ingest pipeline: read module docx folder -> hierarchical blocks -> chunk -> embed -> Qdrant."""
    settings = get_settings()

    doc_paths = get_doc_paths()
    if not doc_paths:
        raise FileNotFoundError(
            "No .docx files found. Set DOCS_DIR (default docs/RAG_Based_Doc) or DOC_PATH."
        )

    qdrant_path = get_qdrant_path()
    if not (settings.qdrant_url or "").strip():
        qdrant_path.mkdir(parents=True, exist_ok=True)

    all_chunks: list[dict[str, Any]] = []
    files_processed: list[str] = []
    next_index = 0
    for doc_path in doc_paths:
        source_name = doc_path.name
        module_prefix = doc_path.stem  # e.g. "Lead Module"
        blocks = extract_hierarchical_blocks(doc_path)
        file_chunks = build_chunks(
            blocks,
            source_name,
            module_prefix=module_prefix,
            start_index=next_index,
        )
        all_chunks.extend(file_chunks)
        next_index = (file_chunks[-1]["chunk_index"] + 1) if file_chunks else next_index
        files_processed.append(source_name)

    chunks = all_chunks
    if not chunks:
        return {
            "status": "ok",
            "chunks_indexed": 0,
            "files_processed": files_processed,
            "message": "No content extracted",
        }

    model = SentenceTransformer(settings.embedding_model)
    model_dim = getattr(model, "get_sentence_embedding_dimension", lambda: None)()
    expected_dim = settings.embedding_dimension
    if model_dim is not None and model_dim != expected_dim:
        raise ValueError(
            f"Embedding model dimension ({model_dim}) does not match settings.embedding_dimension ({expected_dim}). "
            "Update .env embedding_dimension to match your model."
        )
    texts = [c["text"] for c in chunks]
    embeddings = get_embeddings(model, texts)

    client_qdrant = get_qdrant_client()
    collection = settings.collection_name
    dim = settings.embedding_dimension

    if client_qdrant.collection_exists(collection):
        client_qdrant.delete_collection(collection)
    client_qdrant.create_collection(
        collection_name=collection,
        vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
    )
    # Text indexes enable hybrid (vector + keyword) retrieval on section titles and body.
    try:
        from qdrant_client.models import PayloadSchemaType, TextIndexParams, TokenizerType

        text_schema = TextIndexParams(
            type="text",
            tokenizer=TokenizerType.WORD,
            min_token_len=2,
            max_token_len=40,
            lowercase=True,
        )
        for field in ("text", "section_path", "source_file"):
            client_qdrant.create_payload_index(
                collection_name=collection,
                field_name=field,
                field_schema=text_schema,
            )
    except Exception:
        # Older servers: fall back to generic text schema if params unsupported
        try:
            from qdrant_client.models import PayloadSchemaType

            for field in ("text", "section_path", "source_file"):
                client_qdrant.create_payload_index(
                    collection_name=collection,
                    field_name=field,
                    field_schema=PayloadSchemaType.TEXT,
                )
        except Exception:
            pass

    points = [
        PointStruct(
            id=c["chunk_index"],
            vector=embeddings[i],
            payload={
                "text": c["text"],
                "source_file": c["source_file"],
                "section_path": c["section_path"],
                "chunk_index": c["chunk_index"],
                "video_links": c.get("video_links") or [],
            },
        )
        for i, c in enumerate(chunks)
    ]
    for start in range(0, len(points), QDRANT_UPSERT_BATCH_POINTS):
        batch = points[start : start + QDRANT_UPSERT_BATCH_POINTS]
        client_qdrant.upsert(collection_name=collection, points=batch)

    chunks_with_links = sum(1 for c in chunks if (c.get("video_links") or []))
    return {
        "status": "ok",
        "chunks_indexed": len(chunks),
        "chunks_with_video_links": chunks_with_links,
        "files_processed": len(files_processed),
        "files": files_processed,
        "collection": collection,
    }
