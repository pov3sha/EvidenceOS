# Evidence OS — System Architecture

## 1. Architectural Style

Evidence OS is a **modular monolith + single background worker** backed by a single **PostgreSQL 17** database (with `pgvector` and `pg_textsearch`) and a single local **Ollama** inference server. There are no microservices, external vector databases, or external message brokers.

```mermaid
flowchart LR
    U[Browser / Reading Room UI] -->|HTTPS / SSE / Same-Origin| Edge[Caddy Reverse Proxy]
    Edge -->|/api/v1/*| API[FastAPI Modular Monolith]
    Edge -->|/*| Static[Static React/Vite Bundle]
    API -->|SQL / BM25 / HNSW / Jobs| PG[(PostgreSQL 17 + pgvector + pg_textsearch)]
    API -->|analytics_reader Pool + RLS| PG
    Worker[Background Worker Process] -->|SKIP LOCKED Jobs| PG
    API -->|Typed Gateway / trust_env=False| Ollama[Local Ollama Server]
    Worker -->|Typed Gateway / trust_env=False| Ollama
    API <--> Files[(Document Blob Store)]
    Worker <--> Files
```

## 2. Backend Module Boundaries (`backend/app/`)

Every module exposes clear service boundaries; business logic depends on abstract protocols (`backend/app/core/interfaces.py`):

- `Generator`, `Embedder`, `Reranker`, `Verifier`, `LexicalIndex`, `VectorIndex`
- `core/`: settings validation (Pydantic Settings), structured JSON logging + redaction, OpenTelemetry tracing, problem-details error handlers, interfaces, hardware tier detection.
- `db/`: SQLAlchemy 2 async engine & session management (app pool + separate `analytics_reader` pool), ORM models covering all 27 tables, Alembic migrations.
- `auth/`: Argon2id password hashing, server-side sessions (`HttpOnly`, `SameSite=Lax`, optional `Secure` in HTTPS), CSRF double-submit / header verification, login throttling, first-run owner bootstrap, workspace RBAC (`owner`, `admin`, `editor`, `viewer`).
- `inference/`: Typed Ollama HTTP gateway (`trust_env=False`), `OLLAMA_NO_CLOUD=1` enforcement & `:cloud` rejection, capability inspection (`/api/show`), explicit `num_ctx` & token budgeting, JSON-Schema structured outputs + 1 bounded repair retry, per-model concurrency semaphores, bounded queue with status reporting, cancellation propagation, circuit breaker, startup prewarm, Path A (`Qwen3-Reranker` raw logprobs) + Path B (`/v1/systemone` auto-detect) rerankers.
- `documents/` & `ingestion/`: Upload validation (MIME, magic bytes, decompression/size/page caps, filename sanitization), SHA-256 deduplication, immutable `document_versions`, subprocess-isolated deterministic parsers (`pypdfium2`/`pdfplumber`, `python-docx`, `openpyxl`, `beautifulsoup4`/HTML, Markdown, CSV, TXT) with CPU/RAM/wall-clock limits, Ollama vision OCR fallback for scanned PDFs/images, structure-aware parent-child chunking with character offsets & PDF bounding boxes, state machine `uploaded -> validated -> parsed -> chunked -> embedded -> indexed -> claims_extracted -> ready | failed`.
- `retrieval/`: Intent classifier (`document`, `data`, `both`, `clarification`), follow-up query rewriter, sub-query decomposer (≤4), concurrent filtered BM25 (`pg_textsearch` `<@>`) + filtered vector HNSW (`pgvector` iterative scan), Reciprocal Rank Fusion (`k=60` tuned), Ollama reranking with fallback notice, deduplication + source diversity + parent expansion + token budget fit, calibrated sufficiency gate with 1 reformulation retry & abstention, permission-scoped query & retrieval caches, full `retrieval_traces` & `retrieval_candidates` persistence.
- `generation/` & `verification/`: Delimited untrusted evidence prompting, SSE streaming marked `"verifying"`, sentence & atomic claim splitting, independent verifier model entailment + deterministic checks (numbers, dates, units, negations, named entities), 1 bounded repair/removal pass, persisted `answer_claims` and `citations` (sentence offsets, chunk ID, version, page, char span, bbox, verdict).
- `conflicts/`: Incremental normative claim extraction (`policy_claims`), candidate pair blocking (entity/subject overlap + embedding similarity), deterministic comparison (opposite modality, conflicting thresholds/deadlines, overlapping effective dates), LLM classification (`conflict`, `superseded`, `exception`, `different_scope`, `consistent`, `uncertain`) with exact-substring span validation, second-pass verification, human review (`confirm`/`dismiss`/`resolve`) persisted and audited.
- `analytics/`: CSV/XLSX dataset ingestion into isolated `analytics` schema with `workspace_id` + `FORCE ROW LEVEL SECURITY` + `security_invoker` views, schema retrieval, structured SQL generation, 3-layer defense (SQLGlot PostgreSQL AST allowlist + regenerated SQL, `analytics_reader` least-privilege DB role & read-only tx, runtime EXPLAIN cost/row/byte/timeout caps), ≤2 fully-revalidated repair attempts, grounded result explanation.
- `jobs/`: PostgreSQL `FOR UPDATE SKIP LOCKED` job queue (`ingestion_jobs` + general background tasks) with idempotency keys, exponential backoff retries, worker heartbeats, stale-lock recovery, dead-letter state.
- `audit/`: Append-only, SHA-256 hash-chained `audit_events` covering auth, RBAC, document lifecycle, conflict reviews, SQL executions, and settings changes.
- `api/`: FastAPI `/api/v1` routers, SSE streaming with event IDs, sequence numbers, reconnect (`Last-Event-ID`), and cancellation (`Stop`), OpenAPI schema export for frontend TypeScript client generation.

## 3. Data Model Overview

All tenant-scoped tables include UUID primary keys, `workspace_id`, foreign keys with explicit delete behavior, timestamps, and constraints:

`users`, `sessions`, `workspaces`, `memberships`, `documents`, `document_versions`, `document_acl`, `sections`, `chunks`, `chunk_embeddings`, `ingestion_jobs`, `conversations`, `messages`, `retrieval_traces`, `retrieval_candidates`, `answer_claims`, `citations`, `policy_claims`, `conflicts`, `conflict_reviews`, `datasets`, `dataset_columns`, `sql_executions`, `feedback`, `settings`, `audit_events`, `evaluation_runs`.

## 4. Frontend Architecture ("The Reading Room")

- React + TypeScript strict mode + Vite + TanStack Query + Zustand + Tailwind CSS (custom paper/ink/ochre/oxblood/sage tokens) + Radix UI accessible primitives + PDF.js + lazy-loaded React Three Fiber / Drei (`EvidenceConstellation`).
- Generated TypeScript API client from backend OpenAPI schema (`frontend/src/lib/api/`).
- SSE client supporting sequence ordering, reconnect, Stop abort, live `"verifying"` banner, and post-verification claim patch updates.
- Strict CSP, Markdown rendering with raw HTML disabled, sanitized URLs, and blocked remote images.

