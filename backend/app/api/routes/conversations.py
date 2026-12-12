"""Conversations, SSE streaming messages, stop/regenerate, traces, citations, and feedback."""
from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.service import (
    AuthContext,
    get_current_auth,
    get_permitted_document_ids,
    get_workspace_membership,
)
from app.core.config import is_cloud_model_tag
from app.core.errors import AppError
from app.db.models import (
    AnswerClaim,
    Chunk,
    Citation,
    Conflict,
    Conversation,
    Document,
    DocumentVersion,
    Feedback,
    Message,
    RetrievalCandidate,
    RetrievalTrace,
    SqlExecution,
    Workspace,
)
from app.db.session import get_db_session
from app.documents.service import get_version_canonical_text
from app.generation.pipeline import request_stop, stream_answer_events

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["conversations"])


class CreateConversationRequest(BaseModel):
    title: str = Field(default="New conversation", max_length=300)
    scoped_document_ids: list[uuid.UUID] = Field(default_factory=list)


class UpdateConversationRequest(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    scoped_document_ids: list[uuid.UUID] | None = None


class SendMessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=8000)
    scoped_document_ids: list[uuid.UUID] | None = None
    route_override: str | None = Field(default=None, pattern="^(document|data|both)$")
    model: str | None = None


class FeedbackRequest(BaseModel):
    rating: str = Field(pattern="^(up|down)$")
    comment: str | None = Field(default=None, max_length=2000)


@router.get("/conversations")
async def list_conversations(
    workspace_id: uuid.UUID,
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    stmt = (
        select(Conversation)
        .where(Conversation.workspace_id == workspace_id, Conversation.user_id == auth.user.id)
        .order_by(Conversation.updated_at.desc())
        .limit(limit)
    )
    if q and q.strip():
        stmt = stmt.where(Conversation.title.ilike(f"%{q.strip()}%"))
    convs = list((await db.execute(stmt)).scalars().all())
    return {
        "items": [
            {
                "id": str(c.id),
                "title": c.title,
                "scoped_document_ids": c.scoped_document_ids_json,
                "updated_at": c.updated_at.isoformat(),
                "created_at": c.created_at.isoformat(),
            }
            for c in convs
        ]
    }


@router.post("/conversations", status_code=201)
async def create_conversation(
    workspace_id: uuid.UUID,
    body: CreateConversationRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    conv = Conversation(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        user_id=auth.user.id,
        title=body.title.strip() or "New conversation",
        scoped_document_ids_json=[str(d) for d in body.scoped_document_ids],
    )
    db.add(conv)
    await db.commit()
    return {
        "id": str(conv.id),
        "title": conv.title,
        "scoped_document_ids": conv.scoped_document_ids_json,
        "created_at": conv.created_at.isoformat(),
    }


@router.patch("/conversations/{conversation_id}")
async def update_conversation(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    body: UpdateConversationRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    conv = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.workspace_id == workspace_id,
                Conversation.user_id == auth.user.id,
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise AppError(404, "Conversation Not Found", "Conversation not found.", code="conversation_not_found")
    if body.title is not None:
        conv.title = body.title.strip() or conv.title
    if body.scoped_document_ids is not None:
        conv.scoped_document_ids_json = [str(d) for d in body.scoped_document_ids]
    await db.commit()
    return {"id": str(conv.id), "title": conv.title, "scoped_document_ids": conv.scoped_document_ids_json}


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    conv = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.workspace_id == workspace_id,
                Conversation.user_id == auth.user.id,
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise AppError(404, "Conversation Not Found", "Conversation not found.", code="conversation_not_found")
    await db.delete(conv)
    await db.commit()
    return {"ok": True}


@router.get("/conversations/{conversation_id}/messages")
async def list_messages(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    membership = await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    conv = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.workspace_id == workspace_id,
                Conversation.user_id == auth.user.id,
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise AppError(404, "Conversation Not Found", "Conversation not found.", code="conversation_not_found")

    permitted_docs = set(
        await get_permitted_document_ids(db, workspace_id=workspace_id, user_id=auth.user.id, user_role=membership.role)
    )

    msgs = list(
        (
            await db.execute(
                select(Message)
                .where(Message.conversation_id == conv.id)
                .order_by(Message.created_at.asc())
            )
        ).scalars().all()
    )
    msg_ids = [m.id for m in msgs]
    claims_rows = list(
        (
            await db.execute(
                select(AnswerClaim).where(AnswerClaim.message_id.in_(msg_ids)).order_by(AnswerClaim.claim_index.asc())
            )
        ).scalars().all()
    ) if msg_ids else []
    cits_rows = list(
        (
            await db.execute(
                select(Citation).where(Citation.message_id.in_(msg_ids)).order_by(Citation.citation_number.asc())
            )
        ).scalars().all()
    ) if msg_ids else []
    sql_rows = list(
        (await db.execute(select(SqlExecution).where(SqlExecution.message_id.in_(msg_ids)))).scalars().all()
    ) if msg_ids else []

    doc_ids = {c.document_id for c in cits_rows if c.document_id in permitted_docs}
    docs_map = {
        d.id: d for d in (await db.execute(select(Document).where(Document.id.in_(doc_ids)))).scalars().all()
    } if doc_ids else {}

    claims_by_msg: dict[uuid.UUID, list[dict]] = {}
    for cl in claims_rows:
        claims_by_msg.setdefault(cl.message_id, []).append(
            {
                "id": str(cl.id),
                "claim_index": cl.claim_index,
                "claim_text": cl.claim_text,
                "sentence_start": cl.sentence_start,
                "sentence_end": cl.sentence_end,
                "verdict": cl.verdict,
                "rationale": cl.rationale,
                "deterministic_flags": cl.deterministic_flags_json,
                "verifier_model": cl.verifier_model,
                "was_repaired": cl.was_removed_or_repaired,
            }
        )

    cits_by_msg: dict[uuid.UUID, list[dict]] = {}
    for cit in cits_rows:
        # Re-check permissions on old citations!
        if cit.document_id not in permitted_docs:
            continue
        doc = docs_map.get(cit.document_id)
        cits_by_msg.setdefault(cit.message_id, []).append(
            {
                "id": str(cit.id),
                "claim_id": str(cit.claim_id) if cit.claim_id else None,
                "citation_number": cit.citation_number,
                "sentence_start": cit.sentence_start,
                "sentence_end": cit.sentence_end,
                "chunk_id": str(cit.chunk_id),
                "document_id": str(cit.document_id),
                "document_version_id": str(cit.document_version_id),
                "document_title": doc.title if doc else "Document",
                "page_number": cit.page_number,
                "char_start": cit.char_start,
                "char_end": cit.char_end,
                "bbox": cit.bbox_json,
                "quoted_span": cit.quoted_span,
                "verdict": cit.verdict,
            }
        )

    sql_by_msg: dict[uuid.UUID, dict] = {}
    for s in sql_rows:
        if s.message_id:
            preview = s.result_preview_json or {}
            sql_by_msg[s.message_id] = {
                "id": str(s.id),
                "decision": s.decision,
                "validated_sql": s.validated_sql,
                "rule_triggered": s.rule_triggered,
                "explain_cost": s.explain_cost,
                "duration_ms": s.duration_ms,
                "columns": preview.get("columns", []),
                "rows": preview.get("rows", []),
                "row_count": s.row_count,
                "explanation": s.explanation,
            }

    return {
        "conversation": {"id": str(conv.id), "title": conv.title, "scoped_document_ids": conv.scoped_document_ids_json},
        "items": [
            {
                "id": str(m.id),
                "role": m.role,
                "content": m.content,
                "status": m.status,
                "route": m.route,
                "rewritten_query": m.rewritten_query,
                "sub_queries": m.sub_queries_json,
                "model_used": m.model_used,
                "verifier_model_used": m.verifier_model_used,
                "verification_summary": m.verification_summary_json,
                "abstention_reason": m.abstention_reason,
                "was_repaired": m.was_repaired,
                "reranked": m.reranked,
                "latency_ms": m.latency_ms_json,
                "claims": claims_by_msg.get(m.id, []),
                "citations": cits_by_msg.get(m.id, []),
                "sql_execution": sql_by_msg.get(m.id),
                "created_at": m.created_at.isoformat(),
            }
            for m in msgs
        ],
    }


@router.post("/conversations/{conversation_id}/messages")
async def send_message_stream(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    body: SendMessageRequest,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> StreamingResponse:
    membership = await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    if body.model and is_cloud_model_tag(body.model):
        raise AppError(400, "Cloud Model Forbidden", f"Model '{body.model}' is forbidden.", code="cloud_model_forbidden")

    ws = (await db.execute(select(Workspace).where(Workspace.id == workspace_id))).scalar_one()
    conv = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.workspace_id == workspace_id,
                Conversation.user_id == auth.user.id,
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise AppError(404, "Conversation Not Found", "Conversation not found.", code="conversation_not_found")

    scoped_ids = body.scoped_document_ids
    if scoped_ids is None and conv.scoped_document_ids_json:
        scoped_ids = [uuid.UUID(x) for x in conv.scoped_document_ids_json]

    async def event_gen() -> AsyncIterator[str]:
        async for env in stream_answer_events(
            db,
            workspace=ws,
            conversation=conv,
            user_id=auth.user.id,
            user_role=membership.role,
            question=body.content,
            scoped_document_ids=scoped_ids,
            route_override=body.route_override,
            chat_model=body.model,
            ip_address=request.client.host if request.client else None,
        ):
            if await request.is_disconnected():
                break
            yield env.format_sse()

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/conversations/{conversation_id}/messages/{message_id}/stop")
async def stop_message(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    stopped = request_stop(message_id)
    return {"message_id": str(message_id), "stop_requested": stopped}


@router.post("/conversations/{conversation_id}/messages/{message_id}/regenerate")
async def regenerate_message(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> StreamingResponse:
    membership = await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    ws = (await db.execute(select(Workspace).where(Workspace.id == workspace_id))).scalar_one()
    conv = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.workspace_id == workspace_id,
                Conversation.user_id == auth.user.id,
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise AppError(404, "Conversation Not Found", "Conversation not found.", code="conversation_not_found")

    # Find the preceding user message
    msgs = list(
        (
            await db.execute(
                select(Message).where(Message.conversation_id == conv.id).order_by(Message.created_at.asc())
            )
        ).scalars().all()
    )
    target_question = ""
    for i, m in enumerate(msgs):
        if m.id == message_id and i > 0:
            for prev in reversed(msgs[:i]):
                if prev.role == "user":
                    target_question = prev.content
                    break
            break
    if not target_question:
        raise AppError(404, "Message Not Found", "Could not find original prompt to regenerate.", code="message_not_found")

    scoped_ids = [uuid.UUID(x) for x in conv.scoped_document_ids_json] if conv.scoped_document_ids_json else None

    async def event_gen() -> AsyncIterator[str]:
        async for env in stream_answer_events(
            db,
            workspace=ws,
            conversation=conv,
            user_id=auth.user.id,
            user_role=membership.role,
            question=target_question,
            scoped_document_ids=scoped_ids,
            create_user_message=False,
            ip_address=request.client.host if request.client else None,
        ):
            if await request.is_disconnected():
                break
            yield env.format_sse()

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/messages/{message_id}/trace")
async def get_message_trace(
    workspace_id: uuid.UUID,
    message_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    membership = await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    permitted = set(
        await get_permitted_document_ids(db, workspace_id=workspace_id, user_id=auth.user.id, user_role=membership.role)
    )
    msg = (
        await db.execute(select(Message).where(Message.id == message_id, Message.workspace_id == workspace_id))
    ).scalar_one_or_none()
    if msg is None:
        raise AppError(404, "Message Not Found", "Message not found.", code="message_not_found")

    trace = (
        await db.execute(select(RetrievalTrace).where(RetrievalTrace.message_id == msg.id))
    ).scalar_one_or_none()
    if trace is None:
        return {"trace": None, "candidates": [], "constellation": {"nodes": [], "edges": []}}

    cands = (
        await db.execute(
            select(RetrievalCandidate, Chunk, Document, DocumentVersion)
            .join(Chunk, RetrievalCandidate.chunk_id == Chunk.id)
            .join(Document, RetrievalCandidate.document_id == Document.id)
            .join(DocumentVersion, RetrievalCandidate.document_version_id == DocumentVersion.id)
            .where(RetrievalCandidate.trace_id == trace.id)
            .order_by(RetrievalCandidate.final_rank.asc())
        )
    ).all()

    claims = list(
        (await db.execute(select(AnswerClaim).where(AnswerClaim.message_id == msg.id).order_by(AnswerClaim.claim_index.asc()))).scalars().all()
    )
    cits = list((await db.execute(select(Citation).where(Citation.message_id == msg.id))).scalars().all())

    # Build real Evidence Constellation graph (claims, passages, source documents, conflicts)
    nodes: list[dict] = []
    edges: list[dict] = []
    seen_docs: set[uuid.UUID] = set()
    cand_items: list[dict] = []
    permitted_cand_doc_ids: set[uuid.UUID] = set()

    for rc, ch, doc, ver in cands:
        if doc.id not in permitted:
            continue
        permitted_cand_doc_ids.add(doc.id)
        cand_items.append(
            {
                "chunk_id": str(ch.id),
                "document_id": str(doc.id),
                "document_version_id": str(ver.id),
                "document_title": doc.title,
                "version_number": ver.version_number,
                "heading_path": ch.heading_path,
                "page_number": ch.page_number,
                "excerpt": ch.content[:400],
                "bm25_rank": rc.bm25_rank,
                "bm25_score": rc.bm25_score,
                "vector_rank": rc.vector_rank,
                "vector_score": rc.vector_score,
                "rrf_score": rc.rrf_score,
                "rerank_score": rc.rerank_score,
                "final_rank": rc.final_rank,
                "included_in_context": rc.included_in_context,
            }
        )
        if doc.id not in seen_docs:
            seen_docs.add(doc.id)
            nodes.append(
                {
                    "id": f"doc:{doc.id}",
                    "kind": "document",
                    "label": doc.title,
                    "document_id": str(doc.id),
                    "version_id": str(ver.id),
                    "version_number": ver.version_number,
                    "depth": 2,
                }
            )
        nodes.append(
            {
                "id": f"chunk:{ch.id}",
                "kind": "passage",
                "label": f"{doc.title} · {ch.heading_path or f'p.{ch.page_number or 1}'}",
                "excerpt": ch.content[:240],
                "chunk_id": str(ch.id),
                "document_id": str(doc.id),
                "version_id": str(ver.id),
                "final_rank": rc.final_rank,
                "rerank_score": rc.rerank_score,
                "depth": rc.final_rank,
            }
        )
        edges.append({"source": f"chunk:{ch.id}", "target": f"doc:{doc.id}", "relation": "from_document"})

    for cl in claims:
        nodes.append(
            {
                "id": f"claim:{cl.id}",
                "kind": "claim",
                "label": cl.claim_text[:120],
                "verdict": cl.verdict,
                "depth": 0,
            }
        )
    for cit in cits:
        if cit.claim_id and cit.document_id in permitted:
            rel = "supports" if cit.verdict == "supported" else ("contradicts" if cit.verdict == "contradicted" else "cites")
            edges.append({"source": f"claim:{cit.claim_id}", "target": f"chunk:{cit.chunk_id}", "relation": rel})

    # Add real conflict/supersession edges between source documents if any exist
    if permitted_cand_doc_ids:
        confs = list(
            (
                await db.execute(
                    select(Conflict).where(
                        Conflict.workspace_id == workspace_id,
                        Conflict.status.in_(["open", "confirmed"]),
                        Conflict.document_a_id.in_(permitted_cand_doc_ids),
                        Conflict.document_b_id.in_(permitted_cand_doc_ids),
                    )
                )
            ).scalars().all()
        )
        for cf in confs:
            rel = "supersedes" if cf.classification == "superseded" else "contradicts"
            edges.append({"source": f"doc:{cf.document_a_id}", "target": f"doc:{cf.document_b_id}", "relation": rel})

    return {
        "trace": {
            "id": str(trace.id),
            "query_text": trace.query_text,
            "rewritten_query": trace.rewritten_query,
            "sub_queries": trace.sub_queries_json,
            "rrf_k": trace.rrf_k,
            "embed_ms": trace.embed_ms,
            "bm25_ms": trace.bm25_ms,
            "vector_ms": trace.vector_ms,
            "rrf_ms": trace.rrf_ms,
            "first_stage_ms": trace.first_stage_ms,
            "rerank_ms": trace.rerank_ms,
            "rerank_method": trace.rerank_method,
            "reranked": trace.reranked,
            "sufficiency_score": trace.sufficiency_score,
            "abstained": trace.abstained,
            "reformulated": trace.reformulated,
            "cache_hit": trace.cache_hit,
        },
        "candidates": cand_items,
        "constellation": {"nodes": nodes, "edges": edges},
    }


@router.get("/citations/{citation_id}")
async def get_citation_detail(
    workspace_id: uuid.UUID,
    citation_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    membership = await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    permitted = set(
        await get_permitted_document_ids(db, workspace_id=workspace_id, user_id=auth.user.id, user_role=membership.role)
    )
    cit = (
        await db.execute(select(Citation).where(Citation.id == citation_id, Citation.workspace_id == workspace_id))
    ).scalar_one_or_none()
    if cit is None:
        raise AppError(404, "Citation Not Found", "Citation not found.", code="citation_not_found")
    if cit.document_id not in permitted:
        raise AppError(403, "Access Denied", "You no longer have permission to view this cited document.", code="document_forbidden")

    ch = (await db.execute(select(Chunk).where(Chunk.id == cit.chunk_id))).scalar_one()
    doc = (await db.execute(select(Document).where(Document.id == cit.document_id))).scalar_one()
    ver = (await db.execute(select(DocumentVersion).where(DocumentVersion.id == cit.document_version_id))).scalar_one()
    canonical = await get_version_canonical_text(ver)

    ctx_start = max(0, cit.char_start - 400)
    ctx_end = min(len(canonical), cit.char_end + 400) if canonical else 0
    return {
        "id": str(cit.id),
        "citation_number": cit.citation_number,
        "verdict": cit.verdict,
        "document_id": str(doc.id),
        "document_title": doc.title,
        "document_version_id": str(ver.id),
        "version_number": ver.version_number,
        "is_current_version": ver.is_current,
        "filename": ver.sanitized_filename,
        "mime_type": ver.mime_type,
        "effective_date": ver.effective_date.isoformat() if ver.effective_date else None,
        "heading_path": ch.heading_path,
        "page_number": cit.page_number,
        "char_start": cit.char_start,
        "char_end": cit.char_end,
        "bbox": cit.bbox_json,
        "passage": ch.content,
        "context_before": canonical[ctx_start : cit.char_start] if canonical else "",
        "highlight": canonical[cit.char_start : cit.char_end] if canonical else ch.content,
        "context_after": canonical[cit.char_end : ctx_end] if canonical else "",
        "file_url": f"/api/v1/workspaces/{workspace_id}/documents/{doc.id}/versions/{ver.id}/file",
    }


@router.post("/messages/{message_id}/feedback", status_code=201)
async def submit_feedback(
    workspace_id: uuid.UUID,
    message_id: uuid.UUID,
    body: FeedbackRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    msg = (
        await db.execute(select(Message).where(Message.id == message_id, Message.workspace_id == workspace_id))
    ).scalar_one_or_none()
    if msg is None:
        raise AppError(404, "Message Not Found", "Message not found.", code="message_not_found")
    fb = Feedback(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        message_id=msg.id,
        user_id=auth.user.id,
        rating=body.rating,
        comment=body.comment,
    )
    db.add(fb)
    await db.commit()
    return {"id": str(fb.id), "rating": fb.rating}

