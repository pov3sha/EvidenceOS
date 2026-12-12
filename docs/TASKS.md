# Evidence OS — Execution Tracker

Source of truth: [MASTER_SPEC.md](MASTER_SPEC.md).

| Phase | Name | Status | Evidence / Notes |
|---|---|---|---|
| 0 | First Actions & Environment | `DONE` | `docs/ENVIRONMENT.md`, `docs/MASTER_SPEC.md`, `AGENTS.md`, `.agents/rules/`, `docs/TASKS.md`, `docs/adr/` |
| 1 | Inspect & Design (Architecture, Schema, Threat Model, ADRs) | `DONE` | `docs/ARCHITECTURE.md`, `docs/THREAT_MODEL.md`, `docs/adr/0001..0004` |
| 2 | Risk Spikes (BM25 filtering, pgvector recall, Ollama reranker, verifier latency) | `DONE` | `scripts/spikes/spike_pg_hybrid.py` (100% iterative HNSW recall, 0.19ms BM25), `scripts/spikes/spike_ollama_rerank_verify.py` (caught broken `dengcao` GGUF; verified `hf.co/Mungert/Qwen3-Reranker-0.6B-GGUF:Q8_0` at `0.9994` vs `0.0000`) |
| 3 | Foundation (Compose, PG17+extensions, Alembic, Auth, RBAC, Ollama Gateway, CI) | `DONE` | `deploy/`, `backend/alembic/versions/0001_initial_schema.py` (tested up/down/up), `backend/app/{core,db,auth,inference,jobs,audit}`, `.github/workflows/ci.yml` |
| 4 | Ingestion Pipeline (PDF/DOCX/MD/HTML/TXT/CSV/XLSX, OCR, parent-child chunks, offsets/bboxes) | `DONE` | `backend/app/{documents,ingestion}`, subprocess parser isolation, SHA-256 dedup, atomic workspace reindex |
| 5 | Retrieval & Evaluation Harness (Hybrid BM25+HNSW+RRF+Rerank, Ablations) | `DONE` | `backend/app/retrieval`, `eval/datasets/` (310 Qs + 60 SQL Qs), `eval/reports/eval_20261211T214834Z.{json,md}`, `eval/reports/bench_20261211T183245Z.{json,md}`, `docs/EXPLAIN_PLANS.md` |
| 6 | Grounded Generation, Citations, Verification & Abstention | `DONE` | `backend/app/{generation,verification}`, SSE streaming, independent verifier + deterministic checks, 1 bounded repair pass |
| 7 | Policy-Conflict Detection & Review | `DONE` | `backend/app/conflicts`, deterministic + verified LLM classification, audited review queue (`100%` precision/recall on seeded set) |
| 8 | Secure Natural-Language-to-SQL (3 layers + 12 core tests + bypass tests) | `DONE` | `backend/app/analytics`, `backend/tests/security/test_sql_security_12.py` (12/12 + 11/11 fuzz + Layer 2 DB bypass PASS) |
| 9 | Frontend ("The Reading Room" + Evidence Drawer + Library + Settings + 3D Constellation) | `DONE` | `frontend/`, OpenAPI TS types (`src/lib/api/schema.d.ts`), self-hosted WOFF2 fonts, Three.js code-split out of main bundle, `vite build` & `vitest` PASS |
| 10 | Hardening (Security, Load, Failure Injection, Accessibility) | `PARTIAL` | Offline local-only test PASS, RBAC/CSRF/tenancy/upload/audit tests PASS, failure-injection tests PASS. Interactive browser UI walkthrough blocked by Chrome remote-debugging approval timeout (`chrome_devtools` MCP). |
| 11 | Release (Deployment, Backup/Restore, Reports, `IMPLEMENTATION_STATUS.md`) | `DONE` | `scripts/backup.sh` & `scripts/restore.sh` verified into clean DB, `README.md`, `docs/{SECURITY,EVALUATION,DEPLOYMENT,OPERATIONS,IMPLEMENTATION_STATUS}.md` |
