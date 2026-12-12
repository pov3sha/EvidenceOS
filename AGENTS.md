# Evidence OS — Agent Guide

The full product, architectural, evaluation, security, and acceptance specification lives at `docs/MASTER_SPEC.md`. Re-read the relevant section of `docs/MASTER_SPEC.md` before starting any phase or major edit. Track phase progress in `docs/TASKS.md` and architectural decisions in `docs/adr/`.

## Non-Negotiables

1. **100% Local Ollama Inference:** All AI inference (generation, embeddings, reranking, verification, classification, SQL generation, OCR) runs exclusively through local Ollama via `backend/app/inference/`. No OpenAI, Anthropic, Gemini, or hosted inference; no `sentence-transformers`, `transformers`, local HuggingFace rerankers, ML layout models, or non-Ollama ML OCR.
2. **No Ollama Cloud:** Enforce `OLLAMA_NO_CLOUD=1` and reject any cloud-tagged model (`:cloud`, `-cloud`) at startup, in API requests, and in Settings.
3. **Zero Fabrication or Dead Code:** No simulated AI, hardcoded answers, mock responses in production paths, fabricated metrics, fake users, TODOs, or dead UI controls. Test doubles belong strictly inside `tests/`.
4. **Reproducible Metrics Only:** Every number in `README.md` or `docs/EVALUATION.md` must come from a reproducible script and a committed raw report under `eval/reports/`.
5. **Chat-First Reading Room UI:** No card dashboards, decorative charts, purple-blue gradients, or neon glow. Warm paper `#F6F3EE`, ink `#1C1B19`, ochre/oxblood/sage muted accents.
6. **Evidence First:** Every factual claim must map to permitted, verified evidence spans or be visibly withheld/marked unverified. Abstention ("The documents do not answer this") is a first-class outcome.

## Repository Layout

- `backend/app/{api,auth,core,db,documents,ingestion,retrieval,generation,verification,conflicts,analytics,inference,audit,jobs}`
- `backend/tests/{unit,integration,security,ai}`
- `frontend/src/{app,features/{chat,evidence,library,conflicts,settings},components,lib,three}`
- `eval/{datasets,runners,metrics,reports}`
- `deploy/`, `docs/`, `scripts/`

## Build, Run & Test Commands

```bash
make setup      # Install backend (uv/Python 3.12+) and frontend dependencies
make models     # Pull configured local Ollama models (with OLLAMA_NO_CLOUD=1)
make up         # Start PostgreSQL (pgvector + pg_textsearch), API, worker, proxy
make test       # Run backend unit, integration, security, AI, and frontend tests
make eval       # Run retrieval ablation, citation/groundedness, conflict, and SQL evals
make bench      # Run latency & concurrency benchmark and save raw reports
make backup     # Consistent PostgreSQL + uploaded-files backup
make restore    # Restore backup into a clean target environment
```

## Domain Rules

See `.agents/rules/` for domain-specific rules covering inference/RAG, security/NL-to-SQL, and frontend UX.

