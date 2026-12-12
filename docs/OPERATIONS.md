# Evidence OS — Operations Runbook

## 1. Health Checks & Diagnostics
- **Liveness:** `GET /api/v1/health/live` → `{"status": "ok"}`
- **Readiness:** `GET /api/v1/health/ready` → checks PostgreSQL connectivity and local Ollama server health/loaded models.
- **Admin Diagnostics:** `GET /api/v1/settings/diagnostics?workspace_id=<uuid>` (or Settings UI for `owner`/`admin`) reports background job queue depth, Ollama per-model concurrency/waiting queue, average first-stage retrieval & rerank latencies, and recent failed/dead-letter jobs.
- **Logs:** Structured JSON logs on stdout with `request_id` and `trace_id`. Secrets, passwords, cookies, and document contents are redacted by default (`LOG_DOCUMENT_CONTENT=false`).

## 2. Worker Queue & Stale Lock Recovery
- The single worker (`python -m app.jobs.worker`) claims jobs via PostgreSQL `FOR UPDATE SKIP LOCKED`.
- Heartbeats update every `JOB_HEARTBEAT_SECONDS` (default 15s). If a worker dies mid-job, stale locks older than `JOB_STALE_SECONDS` (default 120s) are automatically re-queued up to `JOB_MAX_ATTEMPTS` (default 3) with exponential backoff, then moved to `dead_letter`.
- Failed document ingestions can be retried from the Library UI or `POST /api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/retry`.

## 3. Embedding Model Upgrades (Atomic Re-Indexing)
Changing the workspace embedding model in Settings never mixes vectors from different models:
1. A `reindex_workspace` job embeds all chunks under `active_index_version + 1`.
2. In a single PostgreSQL transaction, `workspaces.active_index_version`, `active_embedding_model`, `active_embedding_digest`, and `corpus_revision` switch atomically.
3. Superseded embedding rows are cleaned up after switch-over.

## 4. Backup & Restore

### Create a Consistent Backup
```bash
make backup
```
Creates `backups/evidence_os_<UTC>.tar.gz` containing:
- `database.dump` (`pg_dump --format=custom`)
- `uploads.tar.gz` (stored document blobs + canonical text files)
- `SHA256SUMS` integrity manifest

### Restore Into a Clean Environment
```bash
./scripts/restore.sh backups/evidence_os_<UTC>.tar.gz <target_db_name> <target_storage_dir>
```
Verifies `SHA256SUMS`, creates a clean PostgreSQL database with `vector` and `pg_textsearch` extensions, restores the dump with `--exit-on-error`, and unpacks uploaded files.

## 5. Audit Chain Verification
Run inside `backend/`:
```bash
.venv/bin/python -c "import asyncio; from app.db.session import get_session_factory; from app.audit.service import verify_audit_chain; async def f(): async with get_session_factory()() as db: print(await verify_audit_chain(db)); asyncio.run(f())"
```

