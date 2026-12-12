# ADR 0003: Modular Monolith + PostgreSQL `FOR UPDATE SKIP LOCKED` Job Queue

- **Status:** Accepted
- **Date:** 2026-12-11

## Context

Evidence OS must process asynchronous workloads (document parsing, OCR, chunking, embedding, indexing, incremental policy-conflict extraction/verification, and versioned embedding re-indexing) without introducing Kafka, RabbitMQ, Redis, or microservices.

## Decision

Implement a lightweight, transactional PostgreSQL job queue using `FOR UPDATE SKIP LOCKED` inside `backend/app/jobs/`, executed by a single dedicated worker process (`python -m app.jobs.worker`).

### Guarantees
- **Idempotency keys:** Unique active/completed idempotency key per logical job (`document_version_id + stage`, `reindex_run_id`, `conflict_scan_doc_version_id`) prevents duplicate enqueueing.
- **Atomic claiming:** Worker claims jobs with `SELECT ... FROM ingestion_jobs WHERE status = 'queued' AND run_after <= now() ORDER BY priority DESC, created_at ASC FOR UPDATE SKIP LOCKED LIMIT 1`.
- **Heartbeats & stale-lock recovery:** Worker updates `heartbeat_at` periodically; a sweeper re-queues jobs whose `heartbeat_at` exceeds `JOB_STALE_SECONDS` (up to `max_attempts`), enabling clean recovery if the worker is killed mid-job.
- **Retries & exponential backoff:** Transient failures increment `attempts` and set `run_after = now() + backoff`; exceeding `max_attempts` moves the job to `dead_letter` with full error details and manual retry endpoint.
- **Non-blocking conflict scanning:** Documents reach `ready` immediately after indexing; policy-conflict extraction/scanning runs as a follow-on background job so question answering is never blocked.

