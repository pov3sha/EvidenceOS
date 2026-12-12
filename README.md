# Evidence OS

**An evidence-first, 100% local enterprise RAG platform.**

Upload policies, contracts, handbooks, and structured datasets. Ask questions in one Reading Room interface and receive streamed answers with sentence-level verified citations, clickable passage & PDF bounding-box highlights, side-by-side policy-conflict detection, three-layer validated NL-to-SQL results, and full retrieval traces (`BM25 rank`, `vector rank`, `RRF score`, `Ollama cross-encoder rerank score`).

---

## Key Guarantees

- **100% Local Ollama Inference (`OLLAMA_NO_CLOUD=1`):** Generation, embeddings, cross-encoder reranking, independent claim verification, SQL generation, and vision OCR run exclusively through local Ollama. Cloud-tagged models (`:cloud`, `-cloud`) are rejected at startup, in Settings, and in API requests. Verified with outbound network blocked (`backend/tests/security/test_offline_local_only.py`).
- **Modular Monolith + Single Worker:** Python 3.12+ FastAPI API + PostgreSQL `FOR UPDATE SKIP LOCKED` worker + PostgreSQL 17 (`pgvector 1.0.0` HNSW iterative scans + `pg_textsearch 1.6.1` true BM25 under the permissive PostgreSQL License) + Caddy same-origin proxy + React/TypeScript "Reading Room" UI.
- **Evidence First & Independent Verification:** Every answer streams clearly marked `"Verifying claims…"` and is verified sentence-by-sentence by a model distinct from the generator plus deterministic checks for numbers, dates, units, negations, and named entities. Unanswerable questions trigger first-class abstention.
- **Three-Layer Secure NL-to-SQL:** (1) Deny-by-default SQLGlot PostgreSQL AST allowlist executing ONLY AST-regenerated SQL; (2) dedicated `analytics_reader` role & pool with `SELECT` only on `security_invoker` views over `FORCE ROW LEVEL SECURITY` tables; (3) runtime `EXPLAIN` cost gate, row/byte caps, and audit trail. **12/12 core SQL security tests + Layer 2 DB bypass tests pass.**
- **Reading Room UX + Lazy-Loaded 3D Evidence Constellation:** Warm paper `#F6F3EE`, ink `#1C1B19`, self-hosted `Newsreader`/`Inter`/`JetBrains Mono` fonts, closed-by-default Evidence Drawer with PDF.js page highlighting, and optional lazy-loaded React Three Fiber constellation (excluded from main chat bundle, with automatic 2D keyboard-accessible fallback).

---

## Quick Start

```bash
# 1. Configure environment
cp .env.example .env

# 2. Pull local-only Ollama models (OLLAMA_NO_CLOUD=1 enforced)
make models

# 3. Build & start PostgreSQL 17, migrations, API, worker, and Caddy reverse proxy
make up
```

Open `http://127.0.0.1:8080` and complete the first-run owner setup (no default credentials exist).

### Local Development Commands

```bash
make setup      # Install Python 3.12 backend (.venv via uv) and frontend dependencies
make models     # Pull configured local Ollama models with OLLAMA_NO_CLOUD=1
make up         # Start PostgreSQL 17, migrations, API, worker, and Caddy proxy
make test       # Run backend unit, integration, security, AI, and frontend tests
make eval       # Run retrieval ablation, citation/groundedness, conflict, SQL & injection evals
make bench      # Run latency & concurrency benchmark and capture EXPLAIN ANALYZE plans
make backup     # Consistent PostgreSQL + uploads backup with SHA-256 manifest
make restore    # Restore backup into a clean target environment
```

---

## Measured Evaluation & Benchmark Summary

All numbers below come strictly from committed raw reports on Apple M4 (16 GiB unified memory, Tier B, Ollama `0.33.3`, PostgreSQL `17.12`):
- Raw evaluation report: [`eval/reports/eval_20261211T214834Z.md`](eval/reports/eval_20261211T214834Z.md) *(status: `unreviewed_fixtures_and_model_judge`)*
- Raw latency report: [`eval/reports/bench_20261211T183245Z.md`](eval/reports/bench_20261211T183245Z.md) *(10,000 chunks, cold app caches, warm Ollama models)*

| Metric | Target | Measured | Report |
|---|---:|---:|---|
| Recall@10 (Hybrid + RRF + Qwen3-Reranker, `n=40`) | ≥ 94.1% | **100.0%** (MRR `0.9750`) | `eval_20261211T214834Z.md` |
| Citation Accuracy (`qwen3.5:4b` / `gemma4:e2b`) | ≥ 96.3% | **100.0% / 100.0%** | `eval_20261211T214834Z.md` |
| Groundedness (`qwen3.5:4b` / `gemma4:e2b`) | ≥ 92.7% | **80.0% / 100.0%** | `eval_20261211T214834Z.md` |
| Hallucination Rate (`qwen3.5:4b` / `gemma4:e2b`) | ≤ 2.1% | **0.0% / 0.0%** | `eval_20261211T214834Z.md` |
| Abstention Precision / Recall | — | **100.0% / 100.0%** | `eval_20261211T214834Z.md` |
| Conflict Precision / Recall | ≥ 85% / ≥ 80% | **100.0% / 100.0%** | `eval_20261211T214834Z.md` |
| NL-to-SQL Execution Accuracy (`n=15`) | — | **80.0%** | `eval_20261211T214834Z.md` |
| Core SQL Security Suite + Layer 2 DB Bypass | 12/12 | **12/12 + Bypass PASS** | `tests/security/test_sql_security_12.py` |
| First-Stage Retrieval Latency (c=1, 10k chunks, cold cache) | P95 ≤ 114 ms | **P50 96.9 ms / P95 161.1 ms** | `bench_20261211T183245Z.md` |
| PostgreSQL Filtered BM25 / Iterative HNSW Execution | — | **1.40 ms / 3.71 ms** | `docs/EXPLAIN_PLANS.md` |

See [`docs/EVALUATION.md`](docs/EVALUATION.md) for full confidence intervals, generator candidate comparison, prompt-injection results (`1/6`), and latency breakdown.

---

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Security Controls](docs/SECURITY.md) & [Threat Model](docs/THREAT_MODEL.md)
- [Evaluation & Benchmarks](docs/EVALUATION.md) & [Hot Query Plans](docs/EXPLAIN_PLANS.md)
- [Deployment Guide](docs/DEPLOYMENT.md) & [Operations Runbook](docs/OPERATIONS.md)
- [Architecture Decision Records (ADRs)](docs/adr/README.md)
- [Implementation Status & Acceptance Verification](docs/IMPLEMENTATION_STATUS.md)
- [OpenAPI Specification](docs/openapi.json)

