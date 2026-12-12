"""Models, settings, health/live, health/ready, and admin diagnostics endpoints."""
from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import record_audit_event
from app.auth.service import AuthContext, get_current_auth, get_workspace_membership
from app.core.config import get_settings, is_cloud_model_tag
from app.core.errors import AppError
from app.core.hardware import detect_hardware
from app.db.models import IngestionJob, RetrievalTrace, Setting, Workspace
from app.db.session import get_db_session
from app.inference.ollama_gateway import get_ollama_gateway
from app.jobs.queue import enqueue_job

router = APIRouter(tags=["system"])


class PullModelRequest(BaseModel):
    name: str


class UpdateSettingsRequest(BaseModel):
    workspace_id: uuid.UUID
    chat_model: str | None = None
    verifier_model: str | None = None
    embedding_model: str | None = None
    reranker_model: str | None = None
    ocr_model: str | None = None
    sql_model: str | None = None


@router.get("/health/live")
async def health_live() -> dict:
    return {"status": "ok"}


@router.get("/health/ready")
async def health_ready(db: AsyncSession = Depends(get_db_session)) -> dict:
    db_ok = False
    pg_error = None
    try:
        await db.execute(text("SELECT 1"))
        db_ok = True
    except Exception as exc:
        pg_error = str(exc)

    ollama_info = await get_ollama_gateway().health()
    ready = db_ok and bool(ollama_info.get("healthy"))
    return {
        "ready": ready,
        "database": {"healthy": db_ok, "error": pg_error},
        "ollama": ollama_info,
    }


@router.get("/models")
async def list_models(auth: AuthContext = Depends(get_current_auth)) -> dict:
    gateway = get_ollama_gateway()
    health = await gateway.health()
    models = await gateway.list_models(include_capabilities=True) if health.get("healthy") else []
    hw = detect_hardware()
    return {
        "ollama": health,
        "hardware": {
            "os": hw.os_name,
            "arch": hw.arch,
            "cpu_cores": hw.cpu_cores,
            "ram_gb": hw.ram_gb,
            "free_disk_gb": hw.free_disk_gb,
            "accelerator": hw.accelerator,
            "tier": hw.tier,
            "recommended": {
                "chat_model": hw.recommended_chat_model,
                "verifier_model": hw.recommended_verifier_model,
                "embedding_model": hw.recommended_embedding_model,
                "reranker_model": hw.recommended_reranker_model,
                "ocr_model": hw.recommended_ocr_model,
            },
        },
        "models": [
            {
                "name": m.name,
                "digest": m.digest,
                "size_bytes": m.size_bytes,
                "capabilities": m.capabilities,
                "parameter_size": m.parameter_size,
                "quantization_level": m.quantization_level,
                "context_length": m.context_length,
                "is_chat": m.is_chat,
                "is_embedding": m.is_embedding,
                "is_reranker": m.is_reranker,
                "is_decision": m.is_decision,
                "is_vision": m.is_vision,
            }
            for m in models
        ],
    }


@router.post("/models/pull")
async def pull_model(
    body: PullModelRequest,
    auth: AuthContext = Depends(get_current_auth),
) -> StreamingResponse:
    if not auth.user.is_system_owner:
        raise AppError(403, "Owner Required", "Only the system owner may pull local Ollama models.", code="owner_required")
    if is_cloud_model_tag(body.name):
        raise AppError(
            400,
            "Cloud Model Forbidden",
            f"Refusing to pull cloud-tagged model '{body.name}'. Local models only.",
            code="cloud_model_forbidden",
        )
    gateway = get_ollama_gateway()

    async def stream() -> AsyncIterator[str]:
        try:
            async for chunk in gateway.pull_model_stream(body.name):
                yield f"event: progress\ndata: {json.dumps(chunk)}\n\n"
            yield f"event: done\ndata: {json.dumps({'model': body.name, 'status': 'success'})}\n\n"
        except Exception as exc:
            yield f"event: error\ndata: {json.dumps({'error': str(exc)})}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@router.get("/settings")
async def get_workspace_settings(
    workspace_id: uuid.UUID = Query(...),
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    settings = get_settings()
    ws = (await db.execute(select(Workspace).where(Workspace.id == workspace_id))).scalar_one()
    stored = (
        await db.execute(select(Setting).where(Setting.workspace_id == workspace_id, Setting.key == "model_roles"))
    ).scalar_one_or_none()
    roles = (stored.value_json if stored else {}) or {}
    return {
        "workspace_id": str(workspace_id),
        "active_index_version": ws.active_index_version,
        "active_embedding_model": ws.active_embedding_model,
        "active_embedding_digest": ws.active_embedding_digest,
        "ollama_no_cloud": settings.ollama_no_cloud,
        "model_roles": {
            "chat_model": roles.get("chat_model", settings.default_chat_model),
            "verifier_model": roles.get("verifier_model", settings.default_verifier_model),
            "embedding_model": ws.active_embedding_model or settings.default_embedding_model,
            "reranker_model": roles.get("reranker_model", settings.default_reranker_model),
            "ocr_model": roles.get("ocr_model", settings.default_ocr_model),
            "sql_model": roles.get("sql_model", settings.default_sql_model),
        },
    }


@router.put("/settings")
async def update_workspace_settings(
    body: UpdateSettingsRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=body.workspace_id, user_id=auth.user.id, min_role="admin")
    for field_name in ("chat_model", "verifier_model", "embedding_model", "reranker_model", "ocr_model", "sql_model"):
        val = getattr(body, field_name)
        if val and is_cloud_model_tag(val):
            raise AppError(
                400,
                "Cloud Model Forbidden",
                f"Model '{val}' for '{field_name}' is cloud-tagged and forbidden.",
                code="cloud_model_forbidden",
            )

    ws = (await db.execute(select(Workspace).where(Workspace.id == body.workspace_id))).scalar_one()
    stored = (
        await db.execute(select(Setting).where(Setting.workspace_id == body.workspace_id, Setting.key == "model_roles"))
    ).scalar_one_or_none()
    settings = get_settings()
    current = dict(stored.value_json) if stored else {}
    for key, attr in (
        ("chat_model", body.chat_model),
        ("verifier_model", body.verifier_model),
        ("reranker_model", body.reranker_model),
        ("ocr_model", body.ocr_model),
        ("sql_model", body.sql_model),
    ):
        if attr:
            current[key] = attr.strip()

    if stored is None:
        stored = Setting(workspace_id=body.workspace_id, key="model_roles", value_json=current, updated_by=auth.user.id)
        db.add(stored)
    else:
        stored.value_json = current
        stored.updated_by = auth.user.id

    reindex_job_id: str | None = None
    if body.embedding_model and body.embedding_model.strip() != ws.active_embedding_model:
        target_emb = body.embedding_model.strip()
        job = await enqueue_job(
            db,
            workspace_id=body.workspace_id,
            job_type="reindex_workspace",
            idempotency_key=f"reindex:{body.workspace_id}:{target_emb}:{ws.active_index_version + 1}",
            payload={"embedding_model": target_emb},
            priority=5,
        )
        reindex_job_id = str(job.id)

    await record_audit_event(
        db,
        action="settings.updated",
        resource_type="workspace",
        resource_id=str(body.workspace_id),
        workspace_id=body.workspace_id,
        actor_user_id=auth.user.id,
        details={"model_roles": current, "reindex_triggered": bool(reindex_job_id)},
    )
    await db.commit()
    return {
        "ok": True,
        "model_roles": {
            "chat_model": current.get("chat_model", settings.default_chat_model),
            "verifier_model": current.get("verifier_model", settings.default_verifier_model),
            "embedding_model": ws.active_embedding_model,
            "reranker_model": current.get("reranker_model", settings.default_reranker_model),
            "ocr_model": current.get("ocr_model", settings.default_ocr_model),
            "sql_model": current.get("sql_model", settings.default_sql_model),
        },
        "reindex_job_id": reindex_job_id,
    }


@router.get("/settings/diagnostics")
async def admin_diagnostics(
    workspace_id: uuid.UUID = Query(...),
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    """Admin-only operational diagnostics: queue depth, stage latencies, recent job errors."""
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="admin")
    job_counts_rows = (
        await db.execute(
            select(IngestionJob.status, func.count(IngestionJob.id))
            .where(IngestionJob.workspace_id == workspace_id)
            .group_by(IngestionJob.status)
        )
    ).all()
    job_counts = {status: int(cnt) for status, cnt in job_counts_rows}

    recent_errors = list(
        (
            await db.execute(
                select(IngestionJob)
                .where(
                    IngestionJob.workspace_id == workspace_id,
                    IngestionJob.status.in_(["failed", "dead_letter"]),
                )
                .order_by(IngestionJob.updated_at.desc())
                .limit(10)
            )
        ).scalars().all()
    )
    recent_traces = list(
        (
            await db.execute(
                select(RetrievalTrace)
                .where(RetrievalTrace.workspace_id == workspace_id)
                .order_by(RetrievalTrace.created_at.desc())
                .limit(50)
            )
        ).scalars().all()
    )
    avg_first_stage = (
        round(sum(t.first_stage_ms for t in recent_traces) / len(recent_traces), 2) if recent_traces else 0.0
    )
    avg_rerank = round(sum(t.rerank_ms for t in recent_traces) / len(recent_traces), 2) if recent_traces else 0.0

    return {
        "queue_depth": job_counts,
        "ollama_queue": get_ollama_gateway().get_queue_status(),
        "avg_first_stage_ms": avg_first_stage,
        "avg_rerank_ms": avg_rerank,
        "recent_errors": [
            {
                "job_id": str(j.id),
                "job_type": j.job_type,
                "status": j.status,
                "attempts": j.attempts,
                "error_message": j.error_message,
                "updated_at": j.updated_at.isoformat(),
            }
            for j in recent_errors
        ],
    }

