"""Unit and failure-injection tests for Evidence OS core, Ollama gateway, caching, and worker recovery."""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import update

from app.core.config import Settings
from app.core.errors import AppError
from app.core.interfaces import ChatMessage
from app.db.models import IngestionJob, Workspace
from app.inference.ollama_gateway import OllamaGateway, extract_yes_no_probability
from app.jobs.queue import claim_next_job, enqueue_job, fail_job, requeue_stale_jobs
from app.retrieval.cache import permission_scope_hash
from app.verification.verifier import deterministic_evidence_checks, split_sentences_with_offsets


def test_settings_reject_cloud_models_and_disabled_no_cloud() -> None:
    with pytest.raises(ValueError, match="Cloud-tagged"):
        Settings(default_chat_model="qwen3.5:cloud")
    with pytest.raises(ValueError, match="OLLAMA_NO_CLOUD"):
        Settings(ollama_no_cloud=False)


def test_extract_yes_no_probability_math() -> None:
    pos = [{"token": "yes", "logprob": -0.1, "top_logprobs": [{"token": "yes", "logprob": -0.1}, {"token": "no", "logprob": -7.5}]}]
    neg = [{"token": "No", "logprob": -0.2, "top_logprobs": [{"token": "No", "logprob": -0.2}, {"token": "yes", "logprob": -8.0}]}]
    assert extract_yes_no_probability(pos) > 0.99
    assert extract_yes_no_probability(neg) < 0.01


def test_permission_scope_cache_key_never_collides_across_scopes() -> None:
    ws = uuid.uuid4()
    d1, d2 = uuid.uuid4(), uuid.uuid4()
    h_all = permission_scope_hash(ws, [d1, d2], None)
    h_one = permission_scope_hash(ws, [d1], None)
    h_other_ws = permission_scope_hash(uuid.uuid4(), [d1, d2], None)
    assert h_all != h_one
    assert h_all != h_other_ws
    # Order-independent for identical set
    assert permission_scope_hash(ws, [d2, d1], None) == h_all


def test_deterministic_verification_flags_number_date_and_negation_mismatches() -> None:
    ev = "Employees receive an annual home office stipend of $750 effective 2025-01-01."
    flags_ok = deterministic_evidence_checks("Employees receive a $750 stipend effective 2025-01-01 [1].", ev)
    assert flags_ok == []

    flags_bad_num = deterministic_evidence_checks("Employees receive a $1,200 stipend [1].", ev)
    assert any("number_not_in_evidence" in f for f in flags_bad_num)

    flags_bad_neg = deterministic_evidence_checks("Employees are never eligible for a stipend [1].", ev)
    assert "negation_polarity_mismatch" in flags_bad_neg

    spans = split_sentences_with_offsets("First factual sentence [1]. Second factual sentence [2].")
    assert len(spans) == 2
    assert spans[0].cited_ids == [1]
    assert spans[1].cited_ids == [2]


@pytest.mark.asyncio
async def test_failure_injection_ollama_down_context_overflow_queue_full_and_rerank_fallback() -> None:
    # 1. Ollama unreachable -> clean 503 + graceful reranker RRF fallback!
    bad_settings = Settings(
        ollama_base_url="http://127.0.0.1:19999",
        ollama_timeout_seconds=1.5,
        ollama_rerank_timeout_seconds=1.0,
        ollama_max_concurrent_per_model=1,
        ollama_max_queue_depth=1,
    )
    gw = OllamaGateway(bad_settings)
    try:
        health = await gw.health()
        assert health["healthy"] is False

        with pytest.raises(AppError) as exc_down:
            await gw.list_models()
        assert exc_down.value.code == "ollama_down"

        # Reranker failure MUST fall back gracefully to RRF order with reranked=False
        rr = await gw.rerank("query", ["doc A", "doc B"])
        assert len(rr) == 2
        assert all(r.reranked is False and r.method == "rrf_fallback" for r in rr)
        assert [r.index for r in rr] == [0, 1]

        # 2. Context budget overflow rejected BEFORE calling Ollama
        huge_prompt = "policy " * 5000
        with pytest.raises(AppError) as exc_ctx:
            async for _ in gw.generate_stream([ChatMessage(role="user", content=huge_prompt)], num_ctx=1024):
                pass
        assert exc_ctx.value.code == "context_budget_exceeded"

        # 3. Bounded queue overflow returns 503 ollama_queue_full
        slot = gw._get_slot("qwen3.5:4b")
        slot.waiting = bad_settings.ollama_max_queue_depth
        with pytest.raises(AppError) as exc_q:
            await gw._acquire_slot("qwen3.5:4b")
        assert exc_q.value.code == "ollama_queue_full"
    finally:
        await gw.close()


@pytest.mark.asyncio
async def test_failure_injection_worker_crash_stale_lock_recovery_and_dead_letter(db_session) -> None:
    """Simulate a worker killed mid-job -> heartbeat expires -> stale job recovered & dead-lettered after max attempts."""
    ws = Workspace(id=uuid.uuid4(), slug=f"jobtest-{uuid.uuid4().hex[:6]}", name="Job Recovery WS")
    db_session.add(ws)
    await db_session.commit()

    job = await enqueue_job(
        db_session,
        workspace_id=ws.id,
        job_type="ingest_document",
        idempotency_key=f"crash-sim:{uuid.uuid4().hex}",
        max_attempts=2,
        priority=100,
    )
    await db_session.commit()

    claimed = await claim_next_job(db_session, "worker-a")
    assert claimed is not None and claimed.id == job.id and claimed.status == "running" and claimed.attempts == 1

    # Simulate worker crash: backdate heartbeat past stale threshold
    stale_time = datetime.now(timezone.utc) - timedelta(seconds=600)
    await db_session.execute(update(IngestionJob).where(IngestionJob.id == job.id).values(heartbeat_at=stale_time))
    await db_session.commit()

    recovered = await requeue_stale_jobs(db_session)
    assert recovered >= 1

    # Re-claim by worker-b (attempt 2 == max_attempts), then fail -> MUST transition to dead_letter!
    reclaimed = await claim_next_job(db_session, "worker-b")
    assert reclaimed is not None and reclaimed.id == job.id and reclaimed.attempts == 2
    final_status = await fail_job(db_session, reclaimed, "Simulated unrecoverable parser error")
    assert final_status == "dead_letter"

