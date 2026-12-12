"""Policy-conflict list, detail, and review queue endpoints."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.service import AuthContext, get_current_auth, get_workspace_membership
from app.conflicts.service import review_conflict
from app.core.errors import AppError
from app.db.models import Conflict, ConflictReview, Document, DocumentVersion, User
from app.db.session import get_db_session
from app.jobs.queue import enqueue_job

router = APIRouter(prefix="/workspaces/{workspace_id}/conflicts", tags=["conflicts"])


class ReviewConflictRequest(BaseModel):
    action: str = Field(pattern="^(confirm|dismiss|resolve|reopen)$")
    note: str | None = Field(default=None, max_length=2000)


@router.get("")
async def list_conflicts(
    workspace_id: uuid.UUID,
    status: str | None = Query(default=None, pattern="^(open|confirmed|dismissed|resolved)$"),
    classification: str | None = Query(default=None),
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    stmt = select(Conflict).where(Conflict.workspace_id == workspace_id).order_by(Conflict.created_at.desc())
    if status:
        stmt = stmt.where(Conflict.status == status)
    if classification:
        stmt = stmt.where(Conflict.classification == classification)
    rows = list((await db.execute(stmt.limit(100))).scalars().all())
    if not rows:
        return {"items": []}

    doc_ids = {d for r in rows for d in (r.document_a_id, r.document_b_id)}
    docs = {d.id: d for d in (await db.execute(select(Document).where(Document.id.in_(doc_ids)))).scalars().all()}
    ver_ids = {v for r in rows for v in (r.version_a_id, r.version_b_id)}
    vers = {
        v.id: v for v in (await db.execute(select(DocumentVersion).where(DocumentVersion.id.in_(ver_ids)))).scalars().all()
    }

    items_out = []
    for r in rows:
        va = vers.get(r.version_a_id)
        vb = vers.get(r.version_b_id)
        items_out.append(
            {
                "id": str(r.id),
                "classification": r.classification,
                "status": r.status,
                "detection_method": r.detection_method,
                "summary": r.summary,
                "preference_reason": r.preference_reason,
                "difference_details": r.difference_details_json,
                "verified_by_model": r.verified_by_model,
                "side_a": {
                    "document_id": str(r.document_a_id),
                    "version_id": str(r.version_a_id),
                    "document_title": docs[r.document_a_id].title if r.document_a_id in docs else "Document A",
                    "version_number": va.version_number if va else 1,
                    "effective_date": va.effective_date.isoformat() if (va and va.effective_date) else None,
                    "quote": r.quote_a,
                },
                "side_b": {
                    "document_id": str(r.document_b_id),
                    "version_id": str(r.version_b_id),
                    "document_title": docs[r.document_b_id].title if r.document_b_id in docs else "Document B",
                    "version_number": vb.version_number if vb else 1,
                    "effective_date": vb.effective_date.isoformat() if (vb and vb.effective_date) else None,
                    "quote": r.quote_b,
                },
                "created_at": r.created_at.isoformat(),
            }
        )
    return {"items": items_out}


@router.get("/{conflict_id}")
async def get_conflict_detail(
    workspace_id: uuid.UUID,
    conflict_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    r = (
        await db.execute(select(Conflict).where(Conflict.id == conflict_id, Conflict.workspace_id == workspace_id))
    ).scalar_one_or_none()
    if r is None:
        raise AppError(404, "Conflict Not Found", "Conflict not found.", code="conflict_not_found")
    reviews = (
        await db.execute(
            select(ConflictReview, User)
            .outerjoin(User, ConflictReview.reviewer_id == User.id)
            .where(ConflictReview.conflict_id == r.id)
            .order_by(ConflictReview.created_at.desc())
        )
    ).all()
    doc_a = await db.get(Document, r.document_a_id)
    doc_b = await db.get(Document, r.document_b_id)
    return {
        "id": str(r.id),
        "classification": r.classification,
        "status": r.status,
        "detection_method": r.detection_method,
        "summary": r.summary,
        "preference_reason": r.preference_reason,
        "difference_details": r.difference_details_json,
        "side_a": {"document_id": str(r.document_a_id), "document_title": doc_a.title if doc_a else "", "quote": r.quote_a},
        "side_b": {"document_id": str(r.document_b_id), "document_title": doc_b.title if doc_b else "", "quote": r.quote_b},
        "reviews": [
            {
                "id": str(rv.id),
                "action": rv.action,
                "note": rv.note,
                "reviewer": u.display_name if u else "System",
                "created_at": rv.created_at.isoformat(),
            }
            for rv, u in reviews
        ],
    }


@router.post("/scan", status_code=202)
async def trigger_conflict_scan(
    workspace_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    """Queue incremental policy-conflict scans for all current ready document versions."""
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="editor")
    vers = list(
        (
            await db.execute(
                select(DocumentVersion)
                .join(Document, Document.id == DocumentVersion.document_id)
                .where(
                    DocumentVersion.workspace_id == workspace_id,
                    DocumentVersion.is_current.is_(True),
                    DocumentVersion.status == "ready",
                    Document.is_deleted.is_(False),
                )
            )
        ).scalars().all()
    )
    queued = 0
    for v in vers:
        await enqueue_job(
            db,
            workspace_id=workspace_id,
            job_type="extract_conflicts",
            document_version_id=v.id,
            idempotency_key=f"manual-conflicts:{v.id}:{uuid.uuid4().hex[:8]}",
            payload={"document_version_id": str(v.id)},
            priority=50,
        )
        queued += 1
    await db.commit()
    return {"queued": queued}


@router.post("/{conflict_id}/review")
async def post_conflict_review(
    workspace_id: uuid.UUID,
    conflict_id: uuid.UUID,
    body: ReviewConflictRequest,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="editor")
    updated = await review_conflict(
        db,
        workspace_id=workspace_id,
        conflict_id=conflict_id,
        reviewer_id=auth.user.id,
        action=body.action,
        note=body.note,
        ip_address=request.client.host if request.client else None,
    )
    return {"id": str(updated.id), "status": updated.status}
