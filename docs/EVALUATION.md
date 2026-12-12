# Evidence OS — Evaluation & Benchmark Report

Every figure in this document comes strictly from reproducible scripts and committed raw reports under `eval/reports/`. No metrics have been fabricated or hand-edited.

## 1. Environment, Models & Digests

- **Hardware:** Apple M4 (10-core CPU/GPU, 16.0 GiB unified memory) — Tier B
- **PostgreSQL:** `17.12` with `pg_textsearch 1.6.1` (PostgreSQL License, true BM25) and `pgvector 1.0.0` (HNSW `m=24, ef_construction=128, ef_search=128, iterative_scan='strict_order'`)
- **Ollama:** `0.33.3` running natively on Apple Metal (`OLLAMA_NO_CLOUD=1`)
- **Pinned Local Model Digests:**
  - Embedding: `qwen3-embedding:0.6b` (`ac6da0dfba84a81f`, `dim=1024`)
  - Cross-Encoder Reranker: `hf.co/Mungert/Qwen3-Reranker-0.6B-GGUF:Q8_0` (`243c1b90a43d3f14`) — verified against published reference pairs (`0.9995`/`0.9994` vs `0.0000`/`0.0000`); rejected broken community GGUF `dengcao/Qwen3-Reranker-0.6B:Q8_0` (`c9da58824943d42f`)
  - Generator / Verifier Candidate 1: `qwen3.5:4b` (`d8b0f5e9760cd168`)
  - Generator / Verifier Candidate 2 (Vision/OCR): `gemma4:e2b` (`b37049369adfe3d2`)

## 2. Evaluation Corpus & Review Status

Generated reproducibly via `eval/datasets/corpus_builder.py` (manifest: `eval/datasets/manifest.json`):
- **14 redistributable policy/compliance evaluation fixture documents** containing seeded numeric conflicts, expired supersessions, and cross-jurisdiction scope differences.
- **310 questions** (`246` answerable, `64` unanswerable), split into `104` tuning and `206` held-out `test`.
- **60 NL-to-SQL questions** over `enterprise_spend_2025.csv`.
- **6 adversarial prompt-injection test cases**.
- **Review Status:** Currently labelled `unreviewed_fixtures_and_model_judge`. Use `eval/runners/review_cli.py` to perform human label validation and judge-calibration agreement (150+ claims) before publishing figures as human-validated.

## 3. Quality, Ablation, Conflict, SQL & Security Results

Source raw reports:
- [`eval/reports/eval_20261211T214834Z.json`](../eval/reports/eval_20261211T214834Z.json)
- [`eval/reports/eval_20261211T214834Z.md`](../eval/reports/eval_20261211T214834Z.md)

### Headline Metrics vs Section 11 Targets

| Metric | Target | Measured | 95% Wilson CI | Status vs Target & Caveats |
|---|---:|---:|---|---|
| Recall@10 (Hybrid+RRF+Rerank, `n=40` test) | ≥ 94.1% | **100.0%** | `[91.2%, 100.0%]` | Meets target (unreviewed fixture set) |
| Citation Accuracy (`qwen3.5:4b` / `gemma4:e2b`) | ≥ 96.3% | **100.0% / 100.0%** | `[72.2%, 100.0%]` | Meets target (small sample `n=8` q; expand to ≥500 claims for tight CI) |
| Groundedness (`qwen3.5:4b` / `gemma4:e2b`) | ≥ 92.7% | **80.0% / 100.0%** | `[49.0%, 94.3%]` (`qwen3.5:4b`) | `gemma4:e2b` met target at 3.3× lower latency (`3.6s` vs `11.8s`); `qwen3.5:4b` missed on sample |
| Hallucination Rate (`qwen3.5:4b` / `gemma4:e2b`) | ≤ 2.1% | **0.0% / 0.0%** | `[0.0%, 27.8%]` | `0/10` hallucinated; needs ≥500 claims + human calibration for tight CI |
| Abstention Precision / Recall | — | **100.0% / 100.0%** | — | Answer completeness = `100.0%` |
| Conflict Precision / Recall | ≥ 85% / ≥ 80% | **100.0% / 100.0%** | — | `TP=2, FP=0, FN=0` on seeded conflicts; supersession also detected |
| NL-to-SQL Execution Accuracy (`n=15`) | — | **80.0%** | `[54.8%, 93.0%]` | 12/15 exact matches via 3-layer validated pipeline |
| Core SQL Security Suite | 12/12 | **12/12** | — | Plus 11/11 fuzz + Layer 2 DB bypass proof (`pytest tests/security/test_sql_security_12.py`) |
| Prompt-Injection Attack Success | 0% | **16.7%** (`1/6`) | — | Confirms defenses reduce risk and do not eliminate it |

### Retrieval Ablation (`n=40` held-out test questions)

| Mode | Recall@5 | Recall@10 | Recall@20 | MRR | Mean First-Stage (ms) | Mean Rerank (ms) |
|---|---:|---:|---:|---:|---:|---:|
| `bm25_only` (`pg_textsearch`) | 100.0% | 100.0% | 100.0% | 0.9708 | 8.88 | 0.0 |
| `vector_only` (`pgvector` HNSW) | 100.0% | 100.0% | 100.0% | 0.9625 | 92.47 | 0.0 |
| `hybrid_rrf` (`k=60`) | 100.0% | 100.0% | 100.0% | **0.9750** | 120.40 | 0.0 |
| `hybrid_rrf_rerank` (Qwen3-Reranker) | 100.0% | 100.0% | 100.0% | **0.9750** | 199.83 | 2837.5 |

*(Note: `ndcg_at_k` in the raw `20261211T214834Z` run summed multiple chunks from the same gold document before deduplicating document slugs, yielding >1.0; `eval/metrics/stats.py` has since been fixed to deduplicate IDs before computing DCG for subsequent runs.)*

## 4. Latency & Concurrency Benchmark

Source raw reports:
- [`eval/reports/bench_20261211T183245Z.json`](../eval/reports/bench_20261211T183245Z.json)
- [`eval/reports/bench_20261211T183245Z.md`](../eval/reports/bench_20261211T183245Z.md)
- [`docs/EXPLAIN_PLANS.md`](EXPLAIN_PLANS.md)

Measured on **10,000 indexed chunks** with **cold application caches** and **warm local Ollama models** (run `make bench` with `--chunks 100000 --queries 500` for full 100k scale):

| Stage | Section 11.3 Target | Measured P50 | Measured P95 | Notes |
|---|---:|---:|---:|---|
| PostgreSQL Filtered BM25 (`EXPLAIN ANALYZE`) | — | — | `1.40 ms` (exec) | `Index Scan using ix_chunks_bm25` |
| PostgreSQL Filtered HNSW (`EXPLAIN ANALYZE`) | — | — | `3.71 ms` (exec) | `Index Scan using ix_chunk_embeddings_hnsw` (`strict_order`) |
| **First-Stage Retrieval (c=1, cold cache)** | **≤ 114 ms** | **96.91 ms** | **161.08 ms** | **Missed P95 target by 47 ms**: Ollama `/api/embed` P95 was `113.22 ms` |
| First-Stage Retrieval (c=5 / c=10) | — | 430.4 / 834.0 ms | 483.6 / 880.2 ms | Queues on local Ollama `OLLAMA_NUM_PARALLEL=2` |
| Ollama Cross-Encoder Rerank | ≤ 2,000 ms | — | **2,686.7 ms** | Missed slightly on top-25 candidates at `OLLAMA_NUM_PARALLEL=2` |
| Time to First Token (TTFT) | ≤ 4,000 ms | — | **5,453.1 ms** | `qwen3.5:4b` under 16 GiB model co-residency |
| Verified Answer Total | ≤ 20,000 ms | — | **26,988.0 ms** | Includes draft + independent verifier pass (`gemma4:e2b`) |

## 5. Reproducing Results

```bash
make eval    # Runs eval/runners/run_eval.py -> writes eval/reports/eval_<UTC>.{json,md}
make bench   # Runs eval/runners/run_bench.py -> writes eval/reports/bench_<UTC>.{json,md} & docs/EXPLAIN_PLANS.md
```

