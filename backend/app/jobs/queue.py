"""PostgreSQL-backed job queue using FOR UPDATE SKIP LOCKED.

Supports idempotency keys, exponential backoff retries, worker heartbeats,
stale-lock recovery, and dead-letter states.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import IngestionJob


async def enqueue_job(
    db: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    job_type: str,
    idempotency_key: str,
    document_version_id: uuid.UUID | None = None,
    payload: dict[str, Any] | None = None,
    priority: int = 0,
    max_attempts: int | None = None,
) -> IngestionJob:
    settings = get_settings()
    stmt = (
        insert(IngestionJob)
        .values(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            document_version_id=document_version_id,
            job_type=job_type,
            status="queued",
            priority=priority,
            idempotency_key=idempotency_key,
            payload_json=payload or {},
            attempts=0,
            max_attempts=max_attempts or settings.job_max_attempts,
            run_after=datetime.now(UTC),
        )
        .on_conflict_do_nothing(index_elements=["idempotency_key"])
        .returning(IngestionJob.id)
    )
    inserted_id = (await db.execute(stmt)).scalar_one_or_none()
    if inserted_id is not None:
        job = (await db.execute(select(IngestionJob).where(IngestionJob.id == inserted_id))).scalar_one()
    else:
        job = (await db.execute(select(IngestionJob).where(IngestionJob.idempotency_key == idempotency_key))).scalar_one()
    return job


async def claim_next_job(db: AsyncSession, worker_id: str) -> IngestionJob | None:
    """Atomically claim one ready job using PostgreSQL FOR UPDATE SKIP LOCKED."""
    now = datetime.now(UTC)
    claim_sql = text(
        """
        WITH next_job AS (
            SELECT id
            FROM ingestion_jobs
            WHERE status = 'queued' AND run_after <= :now
            ORDER BY priority DESC, created_at ASC
            FOR UPDATE SKIP LOCKED
            LIMIT 1
        )
        UPDATE ingestion_jobs
        SET status = 'running',
            started_at = :now,
            heartbeat_at = :now,
            worker_id = :worker_id,
            attempts = attempts + 1,
            updated_at = :now
        FROM next_job
        WHERE ingestion_jobs.id = next_job.id
        RETURNING ingestion_jobs.id;
        """
    )
    job_id = (await db.execute(claim_sql, {"now": now, "worker_id": worker_id})).scalar_one_or_none()
    await db.commit()
    if job_id is None:
        return None
    return (
        await db.execute(select(IngestionJob).where(IngestionJob.id == job_id).execution_options(populate_existing=True))
    ).scalar_one()


async def heartbeat_job(db: AsyncSession, job_id: uuid.UUID, worker_id: str) -> None:
    now = datetime.now(UTC)
    await db.execute(
        update(IngestionJob)
        .where(IngestionJob.id == job_id, IngestionJob.worker_id == worker_id, IngestionJob.status == "running")
        .values(heartbeat_at=now, updated_at=now)
    )
    await db.commit()


async def complete_job(db: AsyncSession, job_id: uuid.UUID) -> None:
    now = datetime.now(UTC)
    await db.execute(
        update(IngestionJob)
        .where(IngestionJob.id == job_id)
        .values(status="completed", completed_at=now, error_message=None, updated_at=now)
    )
    await db.commit()


async def fail_job(db: AsyncSession, job: IngestionJob, error_message: str) -> str:
    now = datetime.now(UTC)
    if job.attempts >= job.max_attempts:
        new_status = "dead_letter"
        run_after = now
    else:
        new_status = "queued"
        backoff_seconds = min(300, (2 ** job.attempts) * 5)
        run_after = now + timedelta(seconds=backoff_seconds)
    await db.execute(
        update(IngestionJob)
        .where(IngestionJob.id == job.id)
        .values(
            status=new_status,
            error_message=error_message[:2000],
            run_after=run_after,
            worker_id=None,
            updated_at=now,
        )
    )
    await db.commit()
    return new_status


async def requeue_stale_jobs(db: AsyncSession) -> int:
    """Recover jobs whose worker died mid-execution (stale heartbeat)."""
    settings = get_settings()
    now = datetime.now(UTC)
    cutoff = now - timedelta(seconds=settings.job_stale_seconds)
    res = await db.execute(
        update(IngestionJob)
        .where(
            IngestionJob.status == "running",
            IngestionJob.heartbeat_at < cutoff,
            IngestionJob.attempts < IngestionJob.max_attempts,
        )
        .values(status="queued", worker_id=None, run_after=now, updated_at=now)
    )
    await db.execute(
        update(IngestionJob)
        .where(
            IngestionJob.status == "running",
            IngestionJob.heartbeat_at < cutoff,
            IngestionJob.attempts >= IngestionJob.max_attempts,
        )
        .values(
            status="dead_letter",
            worker_id=None,
            error_message="Worker heartbeat timed out after max attempts",
            updated_at=now,
        )
    )
    await db.commit()
    return int(getattr(res, "rowcount", 0) or 0)
