"""Structure-aware parent-child chunker preserving exact character offsets and PDF bounding boxes."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.inference.ollama_gateway import count_tokens


@dataclass(slots=True)
class ParsedSection:
    heading: str
    heading_path: str
    section_order: int
    content: str
    page_start: int | None
    page_end: int | None
    char_start: int
    char_end: int


@dataclass(slots=True)
class ParsedChunk:
    section_order: int
    chunk_index: int
    content: str  # Exact original text (never modified, matches char_start:char_end!)
    embedded_text: str  # Document title + heading path prepended for BM25 & embeddings
    heading_path: str
    page_number: int | None
    char_start: int
    char_end: int
    bbox: dict[str, Any] | None
    token_count: int
    is_ocr: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


def build_sections_and_chunks(
    *,
    document_title: str,
    full_text: str,
    blocks: list[dict[str, Any]],
    chunk_target_tokens: int = 320,
    chunk_overlap_tokens: int = 50,
) -> tuple[list[ParsedSection], list[ParsedChunk]]:
    """Group parsed blocks into parent Sections and split into child Chunks with exact offsets."""
    if not blocks:
        return [], []

    # 1. Group contiguous blocks with the same heading_path into parent Sections
    raw_sections: list[list[dict[str, Any]]] = []
    for blk in blocks:
        if not raw_sections:
            raw_sections.append([blk])
            continue
        prev = raw_sections[-1][-1]
        if blk.get("heading_path") == prev.get("heading_path") and not blk.get("heading"):
            raw_sections[-1].append(blk)
        else:
            raw_sections.append([blk])

    sections: list[ParsedSection] = []
    chunks: list[ParsedChunk] = []
    global_chunk_idx = 0

    for sec_order, sec_blocks in enumerate(raw_sections):
        heading_path = str(sec_blocks[0].get("heading_path") or "Document")
        heading = str(sec_blocks[0].get("heading") or heading_path.split(" > ")[-1])
        sec_char_start = int(sec_blocks[0]["char_start"])
        sec_char_end = int(sec_blocks[-1]["char_end"])
        pages = [int(b["page_number"]) for b in sec_blocks if b.get("page_number") is not None]
        sec_content = full_text[sec_char_start:sec_char_end] if full_text else "\n\n".join(b["text"] for b in sec_blocks)

        sections.append(
            ParsedSection(
                heading=heading[:500],
                heading_path=heading_path,
                section_order=sec_order,
                content=sec_content,
                page_start=min(pages) if pages else None,
                page_end=max(pages) if pages else None,
                char_start=sec_char_start,
                char_end=sec_char_end,
            )
        )

        # 2. Pack blocks inside this section into child chunks up to chunk_target_tokens
        buf_blocks: list[dict[str, Any]] = []
        buf_tokens = 0

        def flush_buffer(
            cur_blocks: list[dict[str, Any]], cur_sec_order: int, cur_heading_path: str
        ) -> None:
            nonlocal global_chunk_idx
            if not cur_blocks:
                return
            c_start = int(cur_blocks[0]["char_start"])
            c_end = int(cur_blocks[-1]["char_end"])
            exact_text = full_text[c_start:c_end] if full_text else "\n\n".join(b["text"] for b in cur_blocks)
            if not exact_text.strip():
                return
            first_page = next((b.get("page_number") for b in cur_blocks if b.get("page_number") is not None), None)
            first_bbox = next((b.get("bbox") for b in cur_blocks if b.get("bbox")), None)
            is_ocr = any(bool(b.get("is_ocr")) for b in cur_blocks)
            is_table = any(bool(b.get("is_table")) for b in cur_blocks)
            toks = count_tokens(exact_text)
            embedded_text = f"Document: {document_title}\nSection: {cur_heading_path}\n\n{exact_text}"
            chunks.append(
                ParsedChunk(
                    section_order=cur_sec_order,
                    chunk_index=global_chunk_idx,
                    content=exact_text,
                    embedded_text=embedded_text,
                    heading_path=cur_heading_path,
                    page_number=int(first_page) if first_page is not None else None,
                    char_start=c_start,
                    char_end=c_end,
                    bbox=first_bbox,
                    token_count=toks,
                    is_ocr=is_ocr,
                    metadata={"is_table": is_table},
                )
            )
            global_chunk_idx += 1

        for blk in sec_blocks:
            blk_text = str(blk["text"])
            blk_toks = count_tokens(blk_text)

            # Handle oversized single block (split on sentence/char boundaries preserving exact offsets)
            if blk_toks > chunk_target_tokens * 1.35:
                flush_buffer(buf_blocks, sec_order, heading_path)
                buf_blocks = []
                buf_tokens = 0
                base_start = int(blk["char_start"])
                step_chars = max(400, int(chunk_target_tokens * 3.5))
                overlap_chars = max(80, int(chunk_overlap_tokens * 3.5))
                pos = 0
                n = len(blk_text)
                while pos < n:
                    end = min(n, pos + step_chars)
                    if end < n:
                        # Prefer breaking on a period or newline
                        ws_break = max(blk_text.rfind(". ", pos + step_chars // 2, end), blk_text.rfind("\n", pos + step_chars // 2, end))
                        if ws_break > pos:
                            end = ws_break + 1
                    sub = blk_text[pos:end]
                    if sub.strip():
                        c_start = base_start + pos
                        c_end = base_start + end
                        exact_text = full_text[c_start:c_end] if full_text else sub
                        embedded_text = f"Document: {document_title}\nSection: {heading_path}\n\n{exact_text}"
                        chunks.append(
                            ParsedChunk(
                                section_order=sec_order,
                                chunk_index=global_chunk_idx,
                                content=exact_text,
                                embedded_text=embedded_text,
                                heading_path=heading_path,
                                page_number=blk.get("page_number"),
                                char_start=c_start,
                                char_end=c_end,
                                bbox=blk.get("bbox"),
                                token_count=count_tokens(exact_text),
                                is_ocr=bool(blk.get("is_ocr")),
                                metadata={"is_table": bool(blk.get("is_table"))},
                            )
                        )
                        global_chunk_idx += 1
                    if end >= n:
                        break
                    next_pos = max(pos + 1, end - overlap_chars)
                    # Snap overlap start forward to a clean word/line boundary so chunks never slice words in half
                    while next_pos < end and next_pos > 0 and not blk_text[next_pos - 1].isspace():
                        next_pos += 1
                    while next_pos < end and blk_text[next_pos].isspace():
                        next_pos += 1
                    pos = next_pos if next_pos < end else max(pos + 1, end - overlap_chars)
                continue

            if buf_blocks and (buf_tokens + blk_toks > chunk_target_tokens):
                flush_buffer(buf_blocks, sec_order, heading_path)
                # Carry last block as overlap if it fits within overlap budget
                if count_tokens(str(buf_blocks[-1]["text"])) <= chunk_overlap_tokens * 2:
                    buf_blocks = [buf_blocks[-1]]
                    buf_tokens = count_tokens(str(buf_blocks[0]["text"]))
                else:
                    buf_blocks = []
                    buf_tokens = 0

            buf_blocks.append(blk)
            buf_tokens += blk_toks

        flush_buffer(buf_blocks, sec_order, heading_path)

    return sections, chunks
