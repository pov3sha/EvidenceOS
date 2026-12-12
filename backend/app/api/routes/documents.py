"""Document library endpoints: upload, versions, status, content, PDF file serving, ACL, delete, reindex, suggestions."""
from __future__ import annotations

import re
import uuid
from datetime import date

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.service import (
    AuthContext,
    get_current_auth,
    get_permitted_document_ids,
    get_workspace_membership,
)
from app.core.config import get_settings, is_cloud_model_tag
from app.core.errors import AppError
from app.db.models import Chunk, Dataset, Document, DocumentACL, DocumentVersion, Section, Workspace
from app.db.session import get_db_session
from app.documents.service import (
    get_version_canonical_text,
    hard_delete_document,
    retry_version_ingestion,
    set_document_acl,
    upload_document_version,
)
from app.jobs.queue import enqueue_job

router = APIRouter(prefix="/workspaces/{workspace_id}/documents", tags=["documents"])


class AclEntryIn(BaseModel):
    principal_type: str = Field(pattern="^(role|user)$")
    principal_value: str = Field(min_length=1, max_length=128)
    permission: str = Field(default="read", pattern="^(read|write|admin)$")


class SetAclRequest(BaseModel):
    entries: list[AclEntryIn]


class ReindexRequest(BaseModel):
    embedding_model: str | None = None


@router.post("", status_code=201)
async def upload_document(
    workspace_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    title: str | None = Form(default=None),
    document_id: uuid.UUID | None = Form(default=None),
    department: str | None = Form(default=None),
    jurisdiction: str | None = Form(default=None),
    owner_name: str | None = Form(default=None),
    effective_date: date | None = Form(default=None),
    expiry_date: date | None = Form(default=None),
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="editor")
    raw = await file.read()
    doc, ver, deduplicated = await upload_document_version(
        db,
        workspace_id=workspace_id,
        user_id=auth.user.id,
        filename=file.filename or "upload.txt",
        content=raw,
        declared_mime=file.content_type,
        title=title,
        document_id=document_id,
        department=department,
        jurisdiction=jurisdiction,
        owner_name=owner_name,
        effective_date=effective_date,
        expiry_date=expiry_date,
        ip_address=request.client.host if request.client else None,
    )
    return {
        "document_id": str(doc.id),
        "version_id": str(ver.id),
        "title": doc.title,
        "version_number": ver.version_number,
        "status": ver.status,
        "sha256": ver.sha256,
        "deduplicated": deduplicated,
    }


@router.get("")
async def list_documents(
    workspace_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    membership = await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    permitted = await get_permitted_document_ids(
        db, workspace_id=workspace_id, user_id=auth.user.id, user_role=membership.role
    )
    if not permitted:
        return {"items": [], "total": 0}

    total = int(
        (
            await db.execute(
                select(func.count(Document.id)).where(
                    Document.workspace_id == workspace_id,
                    Document.id.in_(permitted),
                    Document.is_deleted.is_(False),
                )
            )
        ).scalar_one()
    )
    docs = list(
        (
            await db.execute(
                select(Document)
                .where(
                    Document.workspace_id == workspace_id,
                    Document.id.in_(permitted),
                    Document.is_deleted.is_(False),
                )
                .order_by(Document.updated_at.desc())
                .offset(offset)
                .limit(limit)
            )
        ).scalars().all()
    )
    doc_ids = [d.id for d in docs]
    versions = list(
        (
            await db.execute(
                select(DocumentVersion)
                .where(DocumentVersion.document_id.in_(doc_ids))
                .order_by(DocumentVersion.version_number.desc())
            )
        ).scalars().all()
    )
    vers_by_doc: dict[uuid.UUID, list[DocumentVersion]] = {}
    for v in versions:
        vers_by_doc.setdefault(v.document_id, []).append(v)

    acls = list(
        (await db.execute(select(DocumentACL).where(DocumentACL.document_id.in_(doc_ids)))).scalars().all()
    )
    acls_by_doc: dict[uuid.UUID, list[dict]] = {}
    for a in acls:
        acls_by_doc.setdefault(a.document_id, []).append(
            {"principal_type": a.principal_type, "principal_value": a.principal_value, "permission": a.permission}
        )

    items = []
    for d in docs:
        d_vers = vers_by_doc.get(d.id, [])
        latest = d_vers[0] if d_vers else None
        items.append(
            {
                "id": str(d.id),
                "title": d.title,
                "department": d.department,
                "jurisdiction": d.jurisdiction,
                "owner_name": d.owner_name,
                "current_version_id": str(d.current_version_id) if d.current_version_id else (str(latest.id) if latest else None),
                "status": latest.status if latest else "uploaded",
                "error_message": latest.error_message if latest else None,
                "mime_type": latest.mime_type if latest else None,
                "size_bytes": latest.size_bytes if latest else 0,
                "page_count": latest.page_count if latest else None,
                "ocr_used": latest.ocr_used if latest else False,
                "effective_date": latest.effective_date.isoformat() if (latest and latest.effective_date) else None,
                "version_count": len(d_vers),
                "versions": [
                    {
                        "id": str(v.id),
                        "version_number": v.version_number,
                        "filename": v.sanitized_filename,
                        "mime_type": v.mime_type,
                        "size_bytes": v.size_bytes,
                        "status": v.status,
                        "error_message": v.error_message,
                        "is_current": v.is_current,
                        "ocr_used": v.ocr_used,
                        "ocr_model": v.ocr_model,
                        "effective_date": v.effective_date.isoformat() if v.effective_date else None,
                        "created_at": v.created_at.isoformat(),
                    }
                    for v in d_vers
                ],
                "acl": acls_by_doc.get(d.id, []),
                "updated_at": d.updated_at.isoformat(),
            }
        )
    return {"items": items, "total": total}


@router.get("/suggestions")
async def get_document_suggestions(
    workspace_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    """Derive up to 3 grounded, non-redundant prompt suggestions from the user's actual indexed documents & datasets."""
    membership = await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    permitted = await get_permitted_document_ids(
        db, workspace_id=workspace_id, user_id=auth.user.id, user_role=membership.role
    )
    datasets = list(
        (
            await db.execute(
                select(Dataset.name, Dataset.description)
                .where(Dataset.workspace_id == workspace_id, Dataset.status == "ready")
                .order_by(Dataset.created_at.desc())
                .limit(3)
            )
        ).all()
    )
    if not permitted and not datasets:
        return {"suggestions": [], "has_documents": False}

    generic_headings = {
        "document",
        "page 1",
        "untitled",
        "introduction",
        "overview",
        "summary",
        "table of contents",
        "contents",
        "preamble",
    }

    secs = (
        await db.execute(
            select(Document.title, Section.heading, Section.section_order)
            .join(Section, Section.document_id == Document.id)
            .join(DocumentVersion, DocumentVersion.id == Section.document_version_id)
            .where(
                Document.workspace_id == workspace_id,
                Document.id.in_(permitted),
                Document.is_deleted.is_(False),
                DocumentVersion.is_current.is_(True),
                DocumentVersion.status == "ready",
            )
            .order_by(Document.updated_at.desc(), Section.section_order.asc())
            .limit(40)
        )
    ).all() if permitted else []

    _GENERIC_HEADING_RE = re.compile(
        r"^(?:page|slide|sheet|part|chapter|section)\s*\d+$",
        re.IGNORECASE,
    )

    def _is_meaningful_heading(doc_title: str, heading: str | None) -> bool:
        if not heading:
            return False
        h = heading.strip()
        if len(h) < 3 or len(h) > 100:
            return False
        hl = h.lower()
        tl = doc_title.strip().lower()
        if hl in generic_headings or _GENERIC_HEADING_RE.match(hl):
            return False
        if hl == tl or hl in tl or tl in hl:
            return False
        return True

    # Group real headings across documents to spot shared topics (great for comparison/conflict questions)
    heading_to_docs: dict[str, tuple[str, list[str]]] = {}
    valid_pairs: list[tuple[str, str]] = []
    for title, heading, _order in secs:
        if not _is_meaningful_heading(title, heading):
            continue
        clean_h = heading.strip()
        key = clean_h.lower()
        if key not in heading_to_docs:
            heading_to_docs[key] = (clean_h, [title])
        elif title not in heading_to_docs[key][1]:
            heading_to_docs[key][1].append(title)
        valid_pairs.append((title, clean_h))

    suggestions: list[str] = []
    used_headings: set[str] = set()
    used_docs: set[str] = set()

    # 1. If two or more documents share a topic heading, propose a comparison question first
    for key, (clean_h, doc_titles) in heading_to_docs.items():
        if len(doc_titles) >= 2 and len(suggestions) < 1:
            suggestions.append(
                f"Compare what {doc_titles[0]} and {doc_titles[1]} state about {clean_h}."
            )
            used_headings.add(key)
            break

    # 2. Pick distinct, specific section questions across documents
    for title, clean_h in valid_pairs:
        if len(suggestions) >= 3:
            break
        key = clean_h.lower()
        if key in used_headings:
            continue
        if title in used_docs and len(heading_to_docs) > len(used_headings) + 1:
            continue
        suggestions.append(f"What does {title} require regarding {clean_h}?")
        used_headings.add(key)
        used_docs.add(title)

    # 3. Allow a second section from the same doc if we still need suggestions
    for title, clean_h in valid_pairs:
        if len(suggestions) >= 3:
            break
        key = clean_h.lower()
        if key in used_headings:
            continue
        suggestions.append(f"What does {title} state about {clean_h}?")
        used_headings.add(key)

    # 4. Include a structured dataset question if datasets exist and we have room
    for ds_name, _ds_desc in datasets:
        if len(suggestions) >= 3:
            break
        suggestions.append(f"Show a summary breakdown of the {ds_name} dataset.")

    # 5. Fallback to useful document-level questions (never redundant "Page 2" or "X about X")
    if len(suggestions) < 3 and permitted:
        docs = list(
            (
                await db.execute(
                    select(Document.title)
                    .where(
                        Document.workspace_id == workspace_id,
                        Document.id.in_(permitted),
                        Document.is_deleted.is_(False),
                    )
                    .order_by(Document.updated_at.desc())
                    .limit(5)
                )
            ).scalars().all()
        )
        for t in docs:
            if len(suggestions) >= 3:
                break
            q = f"Summarize the key obligations, limits, and terms in {t}."
            if q not in suggestions and t not in used_docs:
                suggestions.append(q)
                used_docs.add(t)

        # If workspace has only 1–2 docs with page-numbered PDF sections, provide diverse grounded angles
        if docs and len(suggestions) < 3:
            primary = docs[0]
            fallback_templates = [
                f"What key obligations, deliverables, or requirements are specified in {primary}?",
                f"What deadlines, financial terms, or thresholds appear in {primary}?",
                f"What restrictions, exceptions, or termination terms are stated in {primary}?",
            ]
            for q in fallback_templates:
                if len(suggestions) >= 3:
                    break
                if q not in suggestions:
                    suggestions.append(q)

    return {"suggestions": suggestions[:3], "has_documents": bool(permitted or datasets)}


@router.get("/{document_id}/versions/{version_id}/status")
async def get_version_status(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    membership = await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    permitted = await get_permitted_document_ids(db, workspace_id=workspace_id, user_id=auth.user.id, user_role=membership.role)
    if document_id not in permitted:
        raise AppError(403, "Forbidden", "You do not have access to this document.", code="document_forbidden")
    ver = (
        await db.execute(
            select(DocumentVersion).where(
                DocumentVersion.id == version_id,
                DocumentVersion.document_id == document_id,
                DocumentVersion.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if ver is None:
        raise AppError(404, "Version Not Found", "Document version not found.", code="version_not_found")
    chunk_count = int(
        (await db.execute(select(func.count(Chunk.id)).where(Chunk.document_version_id == ver.id))).scalar_one()
    )
    return {
        "version_id": str(ver.id),
        "document_id": str(ver.document_id),
        "version_number": ver.version_number,
        "status": ver.status,
        "error_message": ver.error_message,
        "page_count": ver.page_count,
        "chunk_count": chunk_count,
        "ocr_used": ver.ocr_used,
        "ocr_model": ver.ocr_model,
    }


@router.get("/{document_id}/versions/{version_id}/content")
async def get_version_content(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    membership = await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    permitted = await get_permitted_document_ids(db, workspace_id=workspace_id, user_id=auth.user.id, user_role=membership.role)
    if document_id not in permitted:
        raise AppError(403, "Forbidden", "You do not have access to this document.", code="document_forbidden")
    ver = (
        await db.execute(
            select(DocumentVersion).where(
                DocumentVersion.id == version_id,
                DocumentVersion.document_id == document_id,
                DocumentVersion.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if ver is None:
        raise AppError(404, "Version Not Found", "Document version not found.", code="version_not_found")
    doc = (await db.execute(select(Document).where(Document.id == document_id))).scalar_one()
    canonical = await get_version_canonical_text(ver)
    return {
        "document_id": str(doc.id),
        "title": doc.title,
        "version_id": str(ver.id),
        "version_number": ver.version_number,
        "filename": ver.sanitized_filename,
        "mime_type": ver.mime_type,
        "effective_date": ver.effective_date.isoformat() if ver.effective_date else None,
        "page_count": ver.page_count,
        "ocr_used": ver.ocr_used,
        "ocr_model": ver.ocr_model,
        "canonical_text": canonical,
    }


@router.get("/{document_id}/versions/{version_id}/file")
async def download_version_file(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> FileResponse:
    membership = await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    permitted = await get_permitted_document_ids(db, workspace_id=workspace_id, user_id=auth.user.id, user_role=membership.role)
    if document_id not in permitted:
        raise AppError(403, "Forbidden", "You do not have access to this document.", code="document_forbidden")
    ver = (
        await db.execute(
            select(DocumentVersion).where(
                DocumentVersion.id == version_id,
                DocumentVersion.document_id == document_id,
                DocumentVersion.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if ver is None:
        raise AppError(404, "Version Not Found", "Document version not found.", code="version_not_found")
    file_path = get_settings().storage_path / ver.storage_key
    if not file_path.exists():
        raise AppError(404, "File Missing", "Original file is no longer present in storage.", code="file_missing")
    return FileResponse(path=str(file_path), media_type=ver.mime_type, filename=ver.sanitized_filename)


@router.post("/{document_id}/versions/{version_id}/retry")
async def retry_ingestion(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="editor")
    ver = await retry_version_ingestion(db, workspace_id=workspace_id, version_id=version_id, actor_user_id=auth.user.id)
    return {"version_id": str(ver.id), "status": ver.status}


@router.put("/{document_id}/acl")
async def update_acl(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    body: SetAclRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="admin")
    created = await set_document_acl(
        db,
        workspace_id=workspace_id,
        document_id=document_id,
        entries=[e.model_dump() for e in body.entries],
        actor_user_id=auth.user.id,
    )
    return {
        "document_id": str(document_id),
        "acl": [
            {"principal_type": a.principal_type, "principal_value": a.principal_value, "permission": a.permission}
            for a in created
        ],
    }


@router.delete("/{document_id}")
async def delete_document(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="admin")
    await hard_delete_document(
        db,
        workspace_id=workspace_id,
        document_id=document_id,
        actor_user_id=auth.user.id,
        ip_address=request.client.host if request.client else None,
    )
    return {"ok": True}


@router.post("/reindex")
async def trigger_reindex(
    workspace_id: uuid.UUID,
    body: ReindexRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="admin")
    ws = (await db.execute(select(Workspace).where(Workspace.id == workspace_id))).scalar_one()
    target_model = (body.embedding_model or ws.active_embedding_model).strip()
    if is_cloud_model_tag(target_model):
        raise AppError(400, "Cloud Model Forbidden", f"Model '{target_model}' is forbidden.", code="cloud_model_forbidden")
    job = await enqueue_job(
        db,
        workspace_id=workspace_id,
        job_type="reindex_workspace",
        idempotency_key=f"reindex:{workspace_id}:{target_model}:{ws.active_index_version + 1}",
        payload={"embedding_model": target_model},
        priority=5,
    )
    await db.commit()
    return {"job_id": str(job.id), "status": job.status, "target_embedding_model": target_model}

