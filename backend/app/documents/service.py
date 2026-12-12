"""Document upload, deduplication, immutable versioning, ACLs, content retrieval, and hard delete."""
from __future__ import annotations

import uuid
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import record_audit_event
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.models import (
    Chunk,
    ChunkEmbedding,
    Conflict,
    Document,
    DocumentACL,
    DocumentVersion,
    PolicyClaim,
    Section,
    Workspace,
)
from app.ingestion.safety import validate_upload
from app.jobs.queue import enqueue_job


async def upload_document_version(
    db: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    filename: str,
    content: bytes,
    declared_mime: str | None = None,
    title: str | None = None,
    document_id: uuid.UUID | None = None,
    department: str | None = None,
    jurisdiction: str | None = None,
    owner_name: str | None = None,
    effective_date: date | None = None,
    expiry_date: date | None = None,
    ip_address: str | None = None,
) -> tuple[Document, DocumentVersion, bool]:
    """Validate, deduplicate, persist upload outside web root, and enqueue ingestion.

    Returns `(document, version, deduplicated)`.
    """
    validated = validate_upload(filename, content, declared_mime)
    settings = get_settings()

    # SHA-256 deduplication check within workspace
    existing_ver_stmt = (
        select(DocumentVersion, Document)
        .join(Document, DocumentVersion.document_id == Document.id)
        .where(
            DocumentVersion.workspace_id == workspace_id,
            DocumentVersion.sha256 == validated.sha256,
            Document.is_deleted.is_(False),
        )
        .order_by(DocumentVersion.created_at.desc())
        .limit(1)
    )
    if document_id is not None:
        existing_ver_stmt = existing_ver_stmt.where(DocumentVersion.document_id == document_id)
    existing = (await db.execute(existing_ver_stmt)).first()
    if existing is not None:
        ex_ver, ex_doc = existing
        return ex_doc, ex_ver, True

    supersedes_id: uuid.UUID | None = None
    if document_id is not None:
        doc = (
            await db.execute(
                select(Document).where(
                    Document.id == document_id,
                    Document.workspace_id == workspace_id,
                    Document.is_deleted.is_(False),
                )
            )
        ).scalar_one_or_none()
        if doc is None:
            raise AppError(404, "Document Not Found", "Target document does not exist in this workspace.", code="document_not_found")
        max_ver = (
            await db.execute(
                select(func.coalesce(func.max(DocumentVersion.version_number), 0)).where(
                    DocumentVersion.document_id == doc.id
                )
            )
        ).scalar_one()
        version_number = int(max_ver) + 1
        supersedes_id = doc.current_version_id
        if title:
            doc.title = title.strip()[:500]
        if department is not None:
            doc.department = department
        if jurisdiction is not None:
            doc.jurisdiction = jurisdiction
        if owner_name is not None:
            doc.owner_name = owner_name
    else:
        doc = Document(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            title=(title or Path(validated.sanitized_filename).stem).strip()[:500],
            department=department,
            jurisdiction=jurisdiction,
            owner_name=owner_name,
        )
        db.add(doc)
        await db.flush()
        version_number = 1

    ver_id = uuid.uuid4()
    storage_key = f"{workspace_id}/{doc.id}/v{version_number}_{ver_id}_{validated.sanitized_filename}"
    dest = settings.storage_path / storage_key
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(content)

    version = DocumentVersion(
        id=ver_id,
        workspace_id=workspace_id,
        document_id=doc.id,
        version_number=version_number,
        filename=filename[:512],
        sanitized_filename=validated.sanitized_filename,
        mime_type=validated.mime_type,
        sha256=validated.sha256,
        size_bytes=validated.size_bytes,
        storage_key=storage_key,
        status="uploaded",
        effective_date=effective_date,
        expiry_date=expiry_date,
        supersedes_version_id=supersedes_id,
        is_current=True,
        uploaded_by=user_id,
        metadata_json={"department": department, "jurisdiction": jurisdiction, "owner_name": owner_name},
    )
    db.add(version)
    await db.flush()

    await enqueue_job(
        db,
        workspace_id=workspace_id,
        job_type="ingest_document",
        document_version_id=version.id,
        idempotency_key=f"ingest:{version.id}",
        priority=10,
    )
    await record_audit_event(
        db,
        action="document.uploaded",
        resource_type="document_version",
        resource_id=str(version.id),
        workspace_id=workspace_id,
        actor_user_id=user_id,
        ip_address=ip_address,
        details={
            "document_id": str(doc.id),
            "version_number": version_number,
            "filename": validated.sanitized_filename,
            "sha256": validated.sha256,
            "size_bytes": validated.size_bytes,
        },
    )
    await db.commit()
    return doc, version, False


async def get_version_canonical_text(version: DocumentVersion) -> str:
    settings = get_settings()
    txt_path = settings.storage_path / f"{version.storage_key}.txt"
    if txt_path.exists():
        return txt_path.read_text(encoding="utf-8", errors="replace")
    return ""


async def hard_delete_document(
    db: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    ip_address: str | None = None,
) -> None:
    """Permitted hard delete removing files, canonical text, chunks, vectors, claims, conflicts, and bumping corpus revision."""
    doc = (
        await db.execute(
            select(Document).where(Document.id == document_id, Document.workspace_id == workspace_id)
        )
    ).scalar_one_or_none()
    if doc is None:
        raise AppError(404, "Document Not Found", "Document does not exist in this workspace.", code="document_not_found")

    versions = list(
        (await db.execute(select(DocumentVersion).where(DocumentVersion.document_id == doc.id))).scalars().all()
    )
    settings = get_settings()
    for v in versions:
        for candidate in (settings.storage_path / v.storage_key, settings.storage_path / f"{v.storage_key}.txt"):
            try:
                if candidate.exists():
                    candidate.unlink()
            except OSError:
                pass

    # Delete dependent vectors, claims, conflicts, chunks, sections, ACLs, document
    await db.execute(delete(Conflict).where((Conflict.document_a_id == doc.id) | (Conflict.document_b_id == doc.id)))
    await db.execute(delete(PolicyClaim).where(PolicyClaim.document_id == doc.id))
    await db.execute(delete(ChunkEmbedding).where(ChunkEmbedding.document_id == doc.id))
    await db.execute(delete(Chunk).where(Chunk.document_id == doc.id))
    await db.execute(delete(Section).where(Section.document_id == doc.id))
    await db.execute(delete(DocumentACL).where(DocumentACL.document_id == doc.id))
    await db.delete(doc)

    ws = (await db.execute(select(Workspace).where(Workspace.id == workspace_id))).scalar_one()
    ws.corpus_revision += 1

    await record_audit_event(
        db,
        action="document.hard_deleted",
        resource_type="document",
        resource_id=str(document_id),
        workspace_id=workspace_id,
        actor_user_id=actor_user_id,
        ip_address=ip_address,
        details={"versions_removed": len(versions)},
    )
    await db.commit()


async def retry_version_ingestion(
    db: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    version_id: uuid.UUID,
    actor_user_id: uuid.UUID,
) -> DocumentVersion:
    ver = (
        await db.execute(
            select(DocumentVersion).where(
                DocumentVersion.id == version_id, DocumentVersion.workspace_id == workspace_id
            )
        )
    ).scalar_one_or_none()
    if ver is None:
        raise AppError(404, "Version Not Found", "Document version not found.", code="version_not_found")
    ver.status = "uploaded"
    ver.error_message = None
    await enqueue_job(
        db,
        workspace_id=workspace_id,
        job_type="ingest_document",
        document_version_id=ver.id,
        idempotency_key=f"ingest:{ver.id}:retry:{uuid.uuid4().hex[:8]}",
        priority=10,
    )
    await record_audit_event(
        db,
        action="document.retry_ingestion",
        resource_type="document_version",
        resource_id=str(ver.id),
        workspace_id=workspace_id,
        actor_user_id=actor_user_id,
    )
    await db.commit()
    return ver


async def set_document_acl(
    db: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    entries: list[dict[str, Any]],
    actor_user_id: uuid.UUID,
) -> list[DocumentACL]:
    doc = (
        await db.execute(
            select(Document).where(Document.id == document_id, Document.workspace_id == workspace_id)
        )
    ).scalar_one_or_none()
    if doc is None:
        raise AppError(404, "Document Not Found", "Document not found.", code="document_not_found")

    await db.execute(delete(DocumentACL).where(DocumentACL.document_id == doc.id))
    created: list[DocumentACL] = []
    for entry in entries:
        acl = DocumentACL(
            workspace_id=workspace_id,
            document_id=doc.id,
            principal_type=str(entry["principal_type"]),
            principal_value=str(entry["principal_value"]),
            permission=str(entry.get("permission", "read")),
        )
        db.add(acl)
        created.append(acl)

    ws = (await db.execute(select(Workspace).where(Workspace.id == workspace_id))).scalar_one()
    ws.corpus_revision += 1

    await record_audit_event(
        db,
        action="document.acl_updated",
        resource_type="document",
        resource_id=str(document_id),
        workspace_id=workspace_id,
        actor_user_id=actor_user_id,
        details={"rule_count": len(created)},
    )
    await db.commit()
    return created
