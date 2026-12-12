---
trigger: model_decision
description: Apply when implementing or modifying Ollama inference, ingestion, retrieval, reranking, grounded generation, verification, or policy conflict detection.
---

# Inference, Retrieval & Verification Rules

- All model calls go through `backend/app/inference/` using typed interfaces (`Generator`, `Embedder`, `Reranker`, `Verifier`, `LexicalIndex`, `VectorIndex`).
- Disable HTTP proxy inheritance (`trust_env=False`) for local Ollama connections so traffic stays strictly on loopback / Docker host network.
- Always set `num_ctx` explicitly and enforce a token budget before calling Ollama.
- Reject any model tag ending in `:cloud` or `-cloud` (or declaring cloud capability). Never surface embedding-only or decision-only models in chat selectors.
- Use true BM25 (`pg_textsearch` `<@>` with `USING bm25`) — never label `ts_rank` as BM25.
- Apply workspace, ACL, version, and metadata filters INSIDE both BM25 and vector queries before ranking.
- Reranking must use real joint query–passage scoring (Qwen3-Reranker raw-mode `yes`/`no` logprobs or `/v1/systemone` decision probability when supported). Never rank by vector norm or a second bi-encoder pass.
- Verification must use a verifier model distinct from the generator, plus deterministic checks for numbers, dates, units, negations, and named entities. Never mark an unverified stream draft as final.

