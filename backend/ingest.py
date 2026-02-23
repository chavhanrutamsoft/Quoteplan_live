"""Document ingestion: extract from docx with section hierarchy, chunk with overlap, store in Qdrant.
Video links are taken from hyperlinks inside the document only (no external section_videos.json).
Paragraphs and tables are processed in document order (iter_inner_content) for correct section assignment."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from qdrant_client.models import Distance, PointStruct, VectorParams
from sentence_transformers import SentenceTransformer

from backend.config import get_settings, get_doc_path, get_qdrant_path, get_qdrant_client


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


def _extract_links_from_paragraph(para: Paragraph, section_name: str = "") -> list[dict[str, str]]:
    """Extract external (http/https) hyperlinks from a paragraph as {title, url}. From document only.
    Title is always a readable name (never the raw URL); set display text in Word or we use section name / 'Related video'."""
    links: list[dict[str, str]] = []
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
        if current_content:
            content = "\n\n".join(current_content).strip()
            if content:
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
            else:
                if text:
                    current_content.append(text)
                seen_urls = {ln["url"] for ln in current_links}
                for link in _extract_links_from_paragraph(para, section_name=path_str_now()):
                    url = link.get("url", "").strip()
                    if url and url not in seen_urls:
                        seen_urls.add(url)
                        current_links.append(link)
        elif isinstance(block, Table):
            table_text = _table_to_text(block).strip()
            if table_text:
                current_content.append(table_text)

    flush_content()
    return blocks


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
) -> list[dict[str, Any]]:
    """Build chunks with section path and video_links from the document (no external JSON)."""
    chunks: list[dict[str, Any]] = []
    chunk_index = 0
    for block in blocks:
        path_str = block.get("path_str") or "Document"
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


def get_embeddings(model: SentenceTransformer, texts: list[str]) -> list[list[float]]:
    """Get embeddings for a list of texts using sentence-transformers (batched encode)."""
    all_vectors: list[list[float]] = []
    for i in range(0, len(texts), EMBEDDING_BATCH_SIZE):
        batch = texts[i : i + EMBEDDING_BATCH_SIZE]
        vectors = model.encode(batch, convert_to_numpy=True)
        all_vectors.extend([v.tolist() for v in vectors])
    return all_vectors


def run_ingest() -> dict[str, Any]:
    """Run full ingest pipeline: read docx -> hierarchical blocks -> chunk -> embed -> Qdrant upsert."""
    settings = get_settings()

    doc_path = get_doc_path()
    if not doc_path.exists():
        raise FileNotFoundError(f"Document not found: {doc_path}")

    qdrant_path = get_qdrant_path()
    if not (settings.qdrant_url or "").strip():
        qdrant_path.mkdir(parents=True, exist_ok=True)

    source_name = doc_path.name
    blocks = extract_hierarchical_blocks(doc_path)
    chunks = build_chunks(blocks, source_name)
    if not chunks:
        return {"status": "ok", "chunks_indexed": 0, "message": "No content extracted"}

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
    client_qdrant.upsert(collection_name=collection, points=points)

    chunks_with_links = sum(1 for c in chunks if (c.get("video_links") or []))
    return {
        "status": "ok",
        "chunks_indexed": len(chunks),
        "chunks_with_video_links": chunks_with_links,
        "collection": collection,
    }
