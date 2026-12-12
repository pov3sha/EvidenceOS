# ADR 0002: Local Ollama Model Profile, Hardware Tier, and Reranking Architecture

- **Status:** Accepted & Verified on Apple M4 (`2026-12-11`)
- **Date:** 2026-12-11

## Context

- Host hardware: **Apple M4 (10-core CPU/GPU, 16 GiB unified memory, ~36 GiB free disk)** → **Tier B (16 GB unified memory)**.
- Installed Ollama version: **`0.33.3`** running natively on macOS (`http://127.0.0.1:11434`) for Metal GPU acceleration.
- Live endpoint probe on Ollama `0.33.3`:
  - `/api/rerank`: `404` (not natively supported)
  - `/v1/systemone`: `404` (introduced in Ollama `0.35.0`)
  - `/api/tags`, `/api/show`, `/api/ps`, `/api/pull`, `/api/chat`, `/api/embed`, `/api/generate` (with `logprobs`/`top_logprobs`): verified working.

## Phase 2 Verification Spike Findings (`scripts/spikes/spike_ollama_rerank_verify.py`)

### Rejected Community Reranker GGUF
- `dengcao/Qwen3-Reranker-0.6B:Q8_0` (digest `c9da58824943d42f`, 639 MB): **REJECTED**.
  - On `/api/generate` raw mode, emitted uniform logits (`-11.9295` across every token, output `"%#(%"`) because the community conversion omitted the untied causal `lm_head` tensor. Removed from local Ollama.

### Verified Local Model Profile & Pinned Digests

| Role | Model Tag | Verified Digest Prefix | Capabilities | Spike Observation |
|---|---|---|---|---|
| **Embedding** | `qwen3-embedding:0.6b` | `ac6da0dfba84a81f` | embedding (`dim=1024`) | Warm single-query median `62.0 ms`, batch-2 `99.7 ms` |
| **Reranker (Path A Cross-Encoder)** | `hf.co/Mungert/Qwen3-Reranker-0.6B-GGUF:Q8_0` | `243c1b90a43d3f14` | causal cross-encoder (`lm_head` intact, 949 MB) | Reference positive scores `0.9995`, `0.9994`; reference negative scores `0.0000`, `0.0000`; `25–131 ms`/passage |
| **Generator / SQL** | `qwen3.5:4b` | `d8b0f5e9760cd168` | `completion`, `vision`, `tools`, `thinking` | Clean JSON-Schema structured outputs (`think: false`) |
| **Verifier / OCR (Independent Family)** | `gemma4:e2b` | `b37049369adfe3d2` | `completion`, `vision`, `audio`, `tools`, `thinking` | Clean JSON-Schema structured outputs (`think: false`); Apache 2.0; native vision OCR |

## Decisions

1. **Cloud Lockdown:** Enforce `OLLAMA_NO_CLOUD=1` in config, scripts, and Docker Compose; reject `:cloud` / `-cloud` tags in `Settings` and `OllamaGateway`; disable HTTP proxy inheritance (`trust_env=False`).
2. **Reranking:** Use **Path A (`cross_encoder_logprobs`)** with `hf.co/Mungert/Qwen3-Reranker-0.6B-GGUF:Q8_0` in raw mode (`num_predict=1`, `logprobs=True`, `top_logprobs=10`, `P(yes)/(P(yes)+P(no))`). Auto-detect **Path B (`decision_systemone`)** if running against Ollama ≥ 0.35 with `tev1`/`nimble`. Fall back gracefully to RRF ordering with visible `"Not reranked"` badge on timeout/failure.
3. **Independent Verification:** Default generator (`qwen3.5:4b`) and default verifier (`gemma4:e2b`) are strictly distinct model families. Both generator candidates will also be compared in the golden-set evaluation runner.
4. **Concurrency & Memory:** `OLLAMA_NUM_PARALLEL=2`, `OLLAMA_MAX_LOADED_MODELS=3`, `OLLAMA_KEEP_ALIVE=15m` — fits embedding (0.6B) + reranker (0.6B) + active generator/verifier comfortably within 16 GiB unified memory on Apple M4.
