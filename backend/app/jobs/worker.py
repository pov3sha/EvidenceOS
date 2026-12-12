"""Dedicated Evidence OS background worker process (`python -m app.jobs.worker`)."""
from __future__ import annotations

import asyncio
import os
import signal
import socket
import uuid

from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.db.models import IngestionJob
from app.db.session import close_engines, get_session_factory
from app.inference.ollama_gateway import get_ollama_gateway
from app.jobs.queue import claim_next_job, complete_job, fail_job, heartbeat_job, requeue_stale_jobs

logger = get_logger(__name__)


async def process_job(job: IngestionJob) -> None:
    factory = get_session_factory()
    async with factory() as db:
        if job.job_type == "ingest_document":
            from app.ingestion.pipeline import run_ingestion_for_version

            assert job.document_version_id is not None
            await run_ingestion_for_version(db, job.document_version_id)
        elif job.job_type == "extract_conflicts":
            from app.conflicts.service import run_incremental_conflict_scan

            assert job.document_version_id is not None
            await run_incremental_conflict_scan(db, job.workspace_id, job.document_version_id)
        elif job.job_type == "reindex_workspace":
            from app.ingestion.pipeline import run_workspace_reindex

            target_model = str(job.payload_json.get("embedding_model", ""))
            await run_workspace_reindex(db, job.workspace_id, target_model)
        else:
            raise ValueError(f"Unknown job_type: {job.job_type}")


async def _heartbeat_loop(job_id: uuid.UUID, worker_id: str, stop_event: asyncio.Event) -> None:
    settings = get_settings()
    factory = get_session_factory()
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.job_heartbeat_seconds)
            break
        except TimeoutError:
            async with factory() as db:
                await heartbeat_job(db, job_id, worker_id)


async def run_worker_once(worker_id: str) -> bool:
    """Process at most one queued job. Returns True if a job was claimed."""
    factory = get_session_factory()
    async with factory() as db:
        job = await claim_next_job(db, worker_id)
    if job is None:
        return False

    logger.info("worker_job_claimed", job_id=str(job.id), job_type=job.job_type, attempts=job.attempts)
    hb_stop = asyncio.Event()
    hb_task = asyncio.create_task(_heartbeat_loop(job.id, worker_id, hb_stop))
    try:
        await process_job(job)
        async with factory() as db:
            await complete_job(db, job.id)
        logger.info("worker_job_completed", job_id=str(job.id), job_type=job.job_type)
    except Exception as exc:
        logger.exception("worker_job_failed", job_id=str(job.id), job_type=job.job_type, error=str(exc))
        async with factory() as db:
            new_status = await fail_job(db, job, str(exc))
        logger.warning("worker_job_rescheduled", job_id=str(job.id), new_status=new_status)
    finally:
        hb_stop.set()
        hb_task.cancel()
        try:
            await hb_task
        except asyncio.CancelledError:
            pass
    return True


async def worker_main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    worker_id = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    logger.info("worker_started", worker_id=worker_id)
    factory = get_session_factory()
    ticks = 0
    try:
        while not stop_event.is_set():
            try:
                if ticks % 30 == 0:
                    async with factory() as db:
                        recovered = await requeue_stale_jobs(db)
                        if recovered:
                            logger.warning("worker_recovered_stale_jobs", count=recovered)
                ticks += 1
                worked = await run_worker_once(worker_id)
                if not worked:
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=settings.worker_poll_interval_seconds)
                    except TimeoutError:
                        continue
            except Exception as exc:
                logger.warning("worker_loop_transient_error", error=str(exc))
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=2.0)
                except TimeoutError:
                    continue
    finally:
        await get_ollama_gateway().close()
        await close_engines()
        logger.info("worker_stopped", worker_id=worker_id)


if __name__ == "__main__":
    asyncio.run(worker_main())
