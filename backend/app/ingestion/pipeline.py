"""End-to-end document ingestion pipeline and atomic versioned workspace re-indexing."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import sys
import uuid
from pathlib import Path

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import record_audit_event
from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.models import (
    Chunk,
    ChunkEmbedding,
    Document,
    DocumentVersion,
    Section,
    Workspace,
)
from app.inference.ollama_gateway import get_ollama_gateway
from app.ingestion.chunker import build_sections_and_chunks
from app.jobs.queue import enqueue_job

logger = get_logger(__name__)


async def _run_parser_subprocess(file_path: Path, ext: str) -> dict:
    settings = get_settings()
    env = os.environ.copy()
    env["PARSER_TIMEOUT_SECONDS"] = str(settings.parser_timeout_seconds)
    env["PARSER_MEMORY_LIMIT_MB"] = str(settings.parser_memory_limit_mb)

    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.ingestion.parser_worker",
        str(file_path),
        ext,
        str(settings.max_pdf_pages),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=settings.parser_timeout_seconds)
    except TimeoutError as exc:
        proc.kill()
        await proc.communicate()
        raise RuntimeError(f"Document parser timed out after {settings.parser_timeout_seconds}s") from exc

    if proc.returncode != 0:
        err_text = stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Document parser failed (exit {proc.returncode}): {err_text[:500]}")
    return json.loads(stdout.decode("utf-8"))


async def _ocr_pdf_pages(file_path: Path, page_numbers: list[int]) -> tuple[list[dict], str]:
    """Render scanned PDF pages via pypdfium2 and transcribe using local Ollama vision model."""
    import pypdfium2 as pdfium

    gateway = get_ollama_gateway()
    settings = get_settings()
    ocr_blocks: list[dict] = []
    pdf = pdfium.PdfDocument(str(file_path))
    try:
        for page_num in page_numbers:
            page = pdf[page_num - 1]
            bitmap = page.render(scale=2.0)
            pil_img = bitmap.to_pil()
            buf = io.BytesIO()
            pil_img.save(buf, format="PNG")
            img_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            transcribed = await gateway.ocr_image_base64(img_b64, model=settings.default_ocr_model)
            if transcribed:
                ocr_blocks.append(
                    {
                        "heading": f"Page {page_num} (OCR)",
                        "heading_path": f"Page {page_num} (OCR)",
                        "text": transcribed,
                        "page_number": page_num,
                        "bbox": None,
                        "is_table": False,
                        "is_ocr": True,
                    }
                )
    finally:
        pdf.close()
    return ocr_blocks, settings.default_ocr_model


async def _set_version_status(
    db: AsyncSession,
    version: DocumentVersion,
    status: str,
    error_message: str | None = None,
) -> None:
    version.status = status
    version.error_message = error_message
    await db.commit()


async def run_ingestion_for_version(db: AsyncSession, document_version_id: uuid.UUID) -> None:
    """Execute full ingestion state machine for one document version:
    uploaded -> validated -> parsed -> chunked -> embedded -> indexed -> ready (and enqueue conflicts).
    """
    settings = get_settings()
    version = (await db.execute(select(DocumentVersion).where(DocumentVersion.id == document_version_id))).scalar_one()
    doc = (await db.execute(select(Document).where(Document.id == version.document_id))).scalar_one()
    ws = (await db.execute(select(Workspace).where(Workspace.id == version.workspace_id))).scalar_one()

    file_path = settings.storage_path / version.storage_key
    if not file_path.exists():
        await _set_version_status(db, version, "failed", "Stored upload file is missing on disk.")
        return

    try:
        # Step 1: validated
        await _set_version_status(db, version, "validated")

        # Step 2: parsed (isolated subprocess + optional Ollama vision OCR for scanned pages)
        ext = Path(version.sanitized_filename).suffix.lower()
        parsed = await _run_parser_subprocess(file_path, ext)
        full_text: str = parsed.get("full_text") or ""
        blocks: list[dict] = parsed.get("blocks") or []
        ocr_pages: list[int] = parsed.get("ocr_pages") or []
        version.page_count = parsed.get("page_count")

        if ocr_pages and ext == ".pdf":
            ocr_blocks, ocr_model = await _ocr_pdf_pages(file_path, ocr_pages)
            cursor = len(full_text)
            for ob in ocr_blocks:
                if cursor > 0:
                    full_text += "\n\n"
                    cursor += 2
                ob["char_start"] = cursor
                full_text += ob["text"]
                cursor += len(ob["text"])
                ob["char_end"] = cursor
                blocks.append(ob)
            if ocr_blocks:
                version.ocr_used = True
                version.ocr_model = ocr_model

        if not full_text.strip() or not blocks:
            raise ValueError("No readable text could be extracted from the uploaded file.")

        # Persist canonical parsed text alongside the blob for exact offset resolution & evidence drawer
        canonical_text_path = settings.storage_path / f"{version.storage_key}.txt"
        canonical_text_path.write_text(full_text, encoding="utf-8")
        await _set_version_status(db, version, "parsed")

        # Step 3: chunked (structure-aware parent-child)
        parsed_sections, parsed_chunks = build_sections_and_chunks(
            document_title=doc.title,
            full_text=full_text,
            blocks=blocks,
        )
        if not parsed_chunks:
            raise ValueError("Chunking produced zero non-empty chunks.")

        # Clean prior partial rows if retrying a failed ingestion
        await db.execute(delete(ChunkEmbedding).where(ChunkEmbedding.document_version_id == version.id))
        await db.execute(delete(Chunk).where(Chunk.document_version_id == version.id))
        await db.execute(delete(Section).where(Section.document_version_id == version.id))
        await db.flush()

        section_map: dict[int, uuid.UUID] = {}
        for ps in parsed_sections:
            sec_id = uuid.uuid4()
            section_map[ps.section_order] = sec_id
            db.add(
                Section(
                    id=sec_id,
                    workspace_id=version.workspace_id,
                    document_id=version.document_id,
                    document_version_id=version.id,
                    heading=ps.heading,
                    heading_path=ps.heading_path,
                    section_order=ps.section_order,
                    content=ps.content,
                    page_start=ps.page_start,
                    page_end=ps.page_end,
                    char_start=ps.char_start,
                    char_end=ps.char_end,
                )
            )
        await db.flush()

        chunk_models: list[Chunk] = []
        for pc in parsed_chunks:
            ch = Chunk(
                id=uuid.uuid4(),
                workspace_id=version.workspace_id,
                document_id=version.document_id,
                document_version_id=version.id,
                section_id=section_map.get(pc.section_order),
                chunk_index=pc.chunk_index,
                content=pc.content,
                embedded_text=pc.embedded_text,
                heading_path=pc.heading_path,
                page_number=pc.page_number,
                char_start=pc.char_start,
                char_end=pc.char_end,
                bbox_json=pc.bbox,
                token_count=pc.token_count,
                is_ocr=pc.is_ocr,
                is_current=version.is_current,
                metadata_json=pc.metadata,
            )
            db.add(ch)
            chunk_models.append(ch)
        await db.flush()
        await _set_version_status(db, version, "chunked")

        # Step 4: embedded (batched local Ollama /api/embed)
        gateway = get_ollama_gateway()
        embed_model = ws.active_embedding_model or settings.default_embedding_model
        embed_digest = await gateway.get_model_digest(embed_model)
        texts_to_embed = [c.embedded_text for c in chunk_models]
        vectors = await gateway.embed_texts(texts_to_embed, model=embed_model)
        await _set_version_status(db, version, "embedded")

        # Step 5: indexed (insert chunk_embeddings, flip superseded versions' is_current if needed)
        for ch, vec in zip(chunk_models, vectors, strict=True):
            db.add(
                ChunkEmbedding(
                    id=uuid.uuid4(),
                    workspace_id=version.workspace_id,
                    chunk_id=ch.id,
                    document_id=version.document_id,
                    document_version_id=version.id,
                    model_name=embed_model,
                    model_digest=embed_digest,
                    index_version=ws.active_index_version,
                    is_current=version.is_current,
                    embedding=vec,
                )
            )

        if version.is_current:
            # Mark older versions of this same document as non-current (preserving them for old citations!)
            await db.execute(
                update(DocumentVersion)
                .where(DocumentVersion.document_id == doc.id, DocumentVersion.id != version.id)
                .values(is_current=False)
            )
            await db.execute(
                update(Chunk)
                .where(Chunk.document_id == doc.id, Chunk.document_version_id != version.id)
                .values(is_current=False)
            )
            await db.execute(
                update(ChunkEmbedding)
                .where(ChunkEmbedding.document_id == doc.id, ChunkEmbedding.document_version_id != version.id)
                .values(is_current=False)
            )
            doc.current_version_id = version.id

        ws.corpus_revision += 1
        ws.active_embedding_digest = embed_digest
        await _set_version_status(db, version, "indexed")

        # Step 6: Mark ready immediately so conflict scanning NEVER blocks Q&A,
        # and enqueue non-blocking background conflict extraction job.
        version.status = "ready"
        version.error_message = None
        await enqueue_job(
            db,
            workspace_id=version.workspace_id,
            job_type="extract_conflicts",
            document_version_id=version.id,
            idempotency_key=f"conflicts:{version.id}",
            priority=-1,
        )
        await record_audit_event(
            db,
            action="document.ingested",
            resource_type="document_version",
            resource_id=str(version.id),
            workspace_id=version.workspace_id,
            details={"chunks": len(chunk_models), "ocr_used": version.ocr_used, "embedding_model": embed_model},
        )
        await db.commit()
        logger.info("document_version_ready", version_id=str(version.id), chunks=len(chunk_models))

    except Exception as exc:
        logger.exception("document_ingestion_failed", version_id=str(document_version_id), error=str(exc))
        await db.rollback()
        ver_reload = (await db.execute(select(DocumentVersion).where(DocumentVersion.id == document_version_id))).scalar_one()
        ver_reload.status = "failed"
        ver_reload.error_message = str(exc)[:2000]
        await db.commit()
        raise


async def run_workspace_reindex(db: AsyncSession, workspace_id: uuid.UUID, target_embedding_model: str) -> None:
    """Versioned background re-index with atomic switch-over; never mixes vectors from different models."""
    ws = (await db.execute(select(Workspace).where(Workspace.id == workspace_id))).scalar_one()
    gateway = get_ollama_gateway()
    new_index_version = ws.active_index_version + 1
    model_digest = await gateway.get_model_digest(target_embedding_model)

    chunks = list(
        (
            await db.execute(
                select(Chunk).where(Chunk.workspace_id == workspace_id).order_by(Chunk.created_at.asc())
            )
        ).scalars().all()
    )

    # Clear any interrupted attempt for this target index_version
    await db.execute(
        delete(ChunkEmbedding).where(
            ChunkEmbedding.workspace_id == workspace_id,
            ChunkEmbedding.index_version == new_index_version,
        )
    )
    await db.flush()

    batch_size = 32
    for i in range(0, len(chunks), batch_size):
        batch = chunks[i : i + batch_size]
        vectors = await gateway.embed_texts([c.embedded_text for c in batch], model=target_embedding_model)
        for ch, vec in zip(batch, vectors, strict=True):
            db.add(
                ChunkEmbedding(
                    id=uuid.uuid4(),
                    workspace_id=workspace_id,
                    chunk_id=ch.id,
                    document_id=ch.document_id,
                    document_version_id=ch.document_version_id,
                    model_name=target_embedding_model,
                    model_digest=model_digest,
                    index_version=new_index_version,
                    is_current=ch.is_current,
                    embedding=vec,
                )
            )
        await db.flush()

    # Atomic switch-over in one transaction
    old_version = ws.active_index_version
    ws.active_index_version = new_index_version
    ws.active_embedding_model = target_embedding_model
    ws.active_embedding_digest = model_digest
    ws.corpus_revision += 1
    await record_audit_event(
        db,
        action="workspace.reindexed",
        resource_type="workspace",
        resource_id=str(workspace_id),
        workspace_id=workspace_id,
        details={
            "old_index_version": old_version,
            "new_index_version": new_index_version,
            "embedding_model": target_embedding_model,
            "model_digest": model_digest,
            "chunks_reindexed": len(chunks),
        },
    )
    await db.commit()
    # Cleanup superseded embeddings after switch-over
    await db.execute(
        delete(ChunkEmbedding).where(
            ChunkEmbedding.workspace_id == workspace_id,
            ChunkEmbedding.index_version < new_index_version,
        )
    )
    await db.commit()
