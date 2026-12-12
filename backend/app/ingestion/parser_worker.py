"""Subprocess-isolated deterministic document parser for Evidence OS.

Invoked via `python -m app.ingestion.parser_worker <file_path> <ext> <max_pages>`
so untrusted files are parsed under strict OS CPU, memory, and wall-clock limits.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import resource
import sys
from pathlib import Path
from typing import Any


def _apply_resource_limits(max_cpu_seconds: int = 55, max_mem_mb: int = 1024) -> None:
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (max_cpu_seconds, max_cpu_seconds))
    except Exception:
        pass
    try:
        # On macOS RLIMIT_AS can be ignored or strict; set soft/hard gracefully
        if sys.platform.startswith("linux"):
            mem_bytes = max_mem_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
    except Exception:
        pass


def _parse_pdf(path: Path, max_pages: int) -> dict[str, Any]:
    import pdfplumber

    blocks: list[dict[str, Any]] = []
    ocr_pages: list[int] = []
    full_parts: list[str] = []
    cursor = 0

    with pdfplumber.open(str(path)) as pdf:
        page_count = len(pdf.pages)
        if page_count > max_pages:
            raise ValueError(f"PDF has {page_count} pages, exceeding limit of {max_pages}")

        for idx, page in enumerate(pdf.pages, start=1):
            w = float(page.width or 612.0)
            h = float(page.height or 792.0)
            raw_text = (page.extract_text(x_tolerance=2, y_tolerance=3) or "").strip()

            # Also extract structured tables if present
            tables = page.extract_tables() or []
            table_md_parts: list[str] = []
            for tbl in tables:
                clean_rows = [[(cell or "").replace("\n", " ").strip() for cell in row] for row in tbl if any(row)]
                if len(clean_rows) >= 2:
                    header = " | ".join(clean_rows[0])
                    sep = " | ".join(["---"] * len(clean_rows[0]))
                    "\n".join(" | ".join(r) for r in clean_rows[1:])
                    table_md_parts.append(f"| {header} |\n| {sep} |\n" + "\n".join(f"| {' | '.join(r)} |" for r in clean_rows[1:]))

            if len(raw_text) < 35 and not table_md_parts:
                # Scanned page candidate -> flag for Ollama Vision OCR in parent process
                ocr_pages.append(idx)
                continue

            # Extract word bounding boxes to compute paragraph-level bboxes
            words = page.extract_words() or []
            paragraphs = [p.strip() for p in re.split(r"\n{2,}", raw_text) if p.strip()]
            if not paragraphs:
                paragraphs = [raw_text]

            heading_path = f"Page {idx}"
            for p_idx, para in enumerate(paragraphs):
                # Approximate bbox for this paragraph by matching its first/last tokens on the page
                bbox = None
                if words:
                    para_tokens = set(re.findall(r"[A-Za-z0-9]+", para.lower())[:12])
                    matched = [wd for wd in words if re.sub(r"[^a-z0-9]", "", wd["text"].lower()) in para_tokens]
                    if matched:
                        bbox = {
                            "x0": round(min(float(m["x0"]) for m in matched) / w, 4),
                            "y0": round(min(float(m["top"]) for m in matched) / h, 4),
                            "x1": round(max(float(m["x1"]) for m in matched) / w, 4),
                            "y1": round(max(float(m["bottom"]) for m in matched) / h, 4),
                            "page_width": round(w, 1),
                            "page_height": round(h, 1),
                        }
                if cursor > 0:
                    full_parts.append("\n\n")
                    cursor += 2
                char_start = cursor
                full_parts.append(para)
                cursor += len(para)
                blocks.append(
                    {
                        "heading": heading_path if p_idx == 0 else "",
                        "heading_path": heading_path,
                        "text": para,
                        "page_number": idx,
                        "char_start": char_start,
                        "char_end": cursor,
                        "bbox": bbox,
                        "is_table": False,
                    }
                )

            for t_md in table_md_parts:
                if cursor > 0:
                    full_parts.append("\n\n")
                    cursor += 2
                char_start = cursor
                full_parts.append(t_md)
                cursor += len(t_md)
                blocks.append(
                    {
                        "heading": f"Page {idx} Table",
                        "heading_path": f"Page {idx} > Table",
                        "text": t_md,
                        "page_number": idx,
                        "char_start": char_start,
                        "char_end": cursor,
                        "bbox": None,
                        "is_table": True,
                    }
                )

    return {
        "page_count": page_count,
        "full_text": "".join(full_parts),
        "blocks": blocks,
        "ocr_pages": ocr_pages,
    }


def _parse_docx(path: Path) -> dict[str, Any]:
    from docx import Document as DocxDocument

    doc = DocxDocument(str(path))
    blocks: list[dict[str, Any]] = []
    full_parts: list[str] = []
    cursor = 0
    heading_stack: list[tuple[int, str]] = []

    def current_heading_path() -> str:
        return " > ".join(h for _, h in heading_stack) or "Document"

    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style_name = (para.style.name if para.style else "") or ""
        m = re.match(r"Heading\s+(\d+)", style_name, re.IGNORECASE)
        if m:
            level = int(m.group(1))
            heading_stack = [(lvl, h) for lvl, h in heading_stack if lvl < level]
            heading_stack.append((level, text))
            heading = text
        else:
            heading = ""

        if cursor > 0:
            full_parts.append("\n\n")
            cursor += 2
        char_start = cursor
        full_parts.append(text)
        cursor += len(text)
        blocks.append(
            {
                "heading": heading,
                "heading_path": current_heading_path(),
                "text": text,
                "page_number": None,
                "char_start": char_start,
                "char_end": cursor,
                "bbox": None,
                "is_table": False,
            }
        )

    for tbl_idx, table in enumerate(doc.tables, start=1):
        rows = [[cell.text.replace("\n", " ").strip() for cell in row.cells] for row in table.rows]
        rows = [r for r in rows if any(r)]
        if not rows:
            continue
        md_lines = [f"| {' | '.join(rows[0])} |", f"| {' | '.join(['---'] * len(rows[0]))} |"]
        for r in rows[1:]:
            md_lines.append(f"| {' | '.join(r)} |")
        t_text = "\n".join(md_lines)
        if cursor > 0:
            full_parts.append("\n\n")
            cursor += 2
        char_start = cursor
        full_parts.append(t_text)
        cursor += len(t_text)
        blocks.append(
            {
                "heading": f"Table {tbl_idx}",
                "heading_path": f"{current_heading_path()} > Table {tbl_idx}",
                "text": t_text,
                "page_number": None,
                "char_start": char_start,
                "char_end": cursor,
                "bbox": None,
                "is_table": True,
            }
        )

    return {"page_count": None, "full_text": "".join(full_parts), "blocks": blocks, "ocr_pages": []}


def _parse_markdown_or_text(path: Path, is_markdown: bool) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    blocks: list[dict[str, Any]] = []
    heading_stack: list[tuple[int, str]] = []

    def current_path() -> str:
        return " > ".join(h for _, h in heading_stack) or "Document"

    # Preserve exact character offsets into `raw`
    for match in re.finditer(r"[^\n]+(?:\n(?!\n)[^\n]+)*", raw):
        seg = match.group(0)
        stripped = seg.strip()
        if not stripped:
            continue
        char_start = match.start()
        char_end = match.end()
        heading = ""
        if is_markdown:
            hm = re.match(r"^(#{1,6})\s+(.+)$", stripped.splitlines()[0])
            if hm:
                level = len(hm.group(1))
                title = hm.group(2).strip()
                heading_stack = [(lvl, h) for lvl, h in heading_stack if lvl < level]
                heading_stack.append((level, title))
                heading = title
        blocks.append(
            {
                "heading": heading,
                "heading_path": current_path(),
                "text": seg,
                "page_number": None,
                "char_start": char_start,
                "char_end": char_end,
                "bbox": None,
                "is_table": "|" in stripped and "---" in stripped,
            }
        )

    return {"page_count": None, "full_text": raw, "blocks": blocks, "ocr_pages": []}


def _parse_html(path: Path) -> dict[str, Any]:
    from bs4 import BeautifulSoup

    raw_html = path.read_text(encoding="utf-8", errors="replace")
    soup = BeautifulSoup(raw_html, "lxml")
    for tag in soup(["script", "style", "noscript", "iframe", "object", "embed"]):
        tag.decompose()

    blocks: list[dict[str, Any]] = []
    full_parts: list[str] = []
    cursor = 0
    heading_stack: list[tuple[int, str]] = []

    def current_path() -> str:
        return " > ".join(h for _, h in heading_stack) or "Document"

    for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "pre", "table"]):
        if el.name == "table":
            rows = []
            for tr in el.find_all("tr"):
                cells = [td.get_text(" ", strip=True) for td in tr.find_all(["th", "td"])]
                if any(cells):
                    rows.append(cells)
            if not rows:
                continue
            text = "\n".join(f"| {' | '.join(r)} |" for r in rows)
            is_table = True
            heading = ""
        else:
            if el.find_parent("table") is not None:
                continue
            text = el.get_text(" ", strip=True)
            is_table = False
            heading = ""
            if el.name.startswith("h") and len(el.name) == 2 and el.name[1].isdigit():
                level = int(el.name[1])
                heading_stack = [(lvl, h) for lvl, h in heading_stack if lvl < level]
                heading_stack.append((level, text))
                heading = text
        if not text:
            continue
        if cursor > 0:
            full_parts.append("\n\n")
            cursor += 2
        char_start = cursor
        full_parts.append(text)
        cursor += len(text)
        blocks.append(
            {
                "heading": heading,
                "heading_path": current_path(),
                "text": text,
                "page_number": None,
                "char_start": char_start,
                "char_end": cursor,
                "bbox": None,
                "is_table": is_table,
            }
        )

    return {"page_count": None, "full_text": "".join(full_parts), "blocks": blocks, "ocr_pages": []}


def _parse_csv(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    reader = list(csv.reader(io.StringIO(raw)))
    if not reader:
        return {"page_count": None, "full_text": "", "blocks": [], "ocr_pages": []}
    headers = reader[0]
    blocks: list[dict[str, Any]] = []
    full_parts: list[str] = []
    cursor = 0
    # Group rows into readable chunks of 25 rows for document retrieval alongside SQL analytics
    batch_size = 25
    for start in range(1, max(2, len(reader)), batch_size):
        batch = reader[start : start + batch_size]
        lines = [f"| {' | '.join(headers)} |", f"| {' | '.join(['---'] * len(headers))} |"]
        for r in batch:
            lines.append(f"| {' | '.join(r)} |")
        text = "\n".join(lines)
        if cursor > 0:
            full_parts.append("\n\n")
            cursor += 2
        char_start = cursor
        full_parts.append(text)
        cursor += len(text)
        blocks.append(
            {
                "heading": f"Rows {start}-{start + len(batch) - 1}",
                "heading_path": f"CSV > Rows {start}-{start + len(batch) - 1}",
                "text": text,
                "page_number": None,
                "char_start": char_start,
                "char_end": cursor,
                "bbox": None,
                "is_table": True,
            }
        )
    return {"page_count": None, "full_text": "".join(full_parts), "blocks": blocks, "ocr_pages": []}


def _parse_xlsx(path: Path) -> dict[str, Any]:
    import openpyxl

    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    blocks: list[dict[str, Any]] = []
    full_parts: list[str] = []
    cursor = 0
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows = []
            for r in ws.iter_rows(values_only=True):
                vals = ["" if v is None else str(v).replace("\n", " ").strip() for v in r]
                if any(vals):
                    rows.append(vals)
            if not rows:
                continue
            headers = rows[0]
            for start in range(1, max(2, len(rows)), 25):
                batch = rows[start : start + 25]
                lines = [f"| {' | '.join(headers)} |", f"| {' | '.join(['---'] * len(headers))} |"]
                for r in batch:
                    lines.append(f"| {' | '.join(r)} |")
                text = "\n".join(lines)
                if cursor > 0:
                    full_parts.append("\n\n")
                    cursor += 2
                char_start = cursor
                full_parts.append(text)
                cursor += len(text)
                blocks.append(
                    {
                        "heading": f"{sheet_name} Rows {start}-{start + len(batch) - 1}",
                        "heading_path": f"{sheet_name} > Rows {start}-{start + len(batch) - 1}",
                        "text": text,
                        "page_number": None,
                        "char_start": char_start,
                        "char_end": cursor,
                        "bbox": None,
                        "is_table": True,
                    }
                )
    finally:
        wb.close()
    return {"page_count": None, "full_text": "".join(full_parts), "blocks": blocks, "ocr_pages": []}


def parse_file_sync(file_path: str, ext: str, max_pages: int = 500) -> dict[str, Any]:
    p = Path(file_path)
    ext = ext.lower()
    if ext == ".pdf":
        return _parse_pdf(p, max_pages=max_pages)
    if ext == ".docx":
        return _parse_docx(p)
    if ext in {".md", ".markdown"}:
        return _parse_markdown_or_text(p, is_markdown=True)
    if ext == ".txt":
        return _parse_markdown_or_text(p, is_markdown=False)
    if ext in {".html", ".htm"}:
        return _parse_html(p)
    if ext == ".csv":
        return _parse_csv(p)
    if ext == ".xlsx":
        return _parse_xlsx(p)
    raise ValueError(f"Unsupported extension: {ext}")


def main() -> None:
    if len(sys.argv) < 4:
        sys.exit(2)
    file_path, ext, max_pages = sys.argv[1], sys.argv[2], int(sys.argv[3])
    max_mem = int(os.environ.get("PARSER_MEMORY_LIMIT_MB", "1024"))
    max_cpu = int(os.environ.get("PARSER_TIMEOUT_SECONDS", "60"))
    _apply_resource_limits(max_cpu_seconds=max_cpu, max_mem_mb=max_mem)
    result = parse_file_sync(file_path, ext, max_pages=max_pages)
    sys.stdout.write(json.dumps(result))


if __name__ == "__main__":
    main()
