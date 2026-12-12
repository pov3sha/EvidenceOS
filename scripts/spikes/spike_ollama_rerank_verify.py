"""Phase 2 Risk Spike 2: Ollama embeddings, Qwen3-Reranker raw logprobs, and structured generation/verification.

Verifies on live local Ollama:
1. /api/embed batching, vector dim, and warm latency.
2. Qwen3-Reranker-0.6B GGUF using exact published prompt template in raw mode with
   num_predict=1, logprobs=True, top_logprobs=10 -> P(yes) / (P(yes) + P(no))
   against published reference relevance pairs.
3. Structured JSON-Schema output with /api/chat (generator vs verifier latency & validity).
4. Model digests recorded for ADR 0002.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import time

import httpx

OLLAMA_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
EMBED_MODEL = os.environ.get("SPIKE_EMBED_MODEL", "qwen3-embedding:0.6b")
RERANK_MODEL = os.environ.get("SPIKE_RERANK_MODEL", "dengcao/Qwen3-Reranker-0.6B:Q8_0")
GEN_MODELS = [m.strip() for m in os.environ.get("SPIKE_GEN_MODELS", "qwen3.5:4b,gemma4:e2b").split(",") if m.strip()]

QWEN3_RERANK_INSTRUCT = "Given a web search query, retrieve relevant passages that answer the query"


def format_qwen3_rerank_prompt(query: str, document: str, instruct: str = QWEN3_RERANK_INSTRUCT) -> str:
    return (
        '<|im_start|>system\n'
        'Judge whether the Document meets the requirements based on the Query and the Instruct provided. '
        'Note that the answer can only be "yes" or "no".<|im_end|>\n'
        '<|im_start|>user\n'
        f'<Instruct>: {instruct}\n'
        f'<Query>: {query}\n'
        f'<Document>: {document}<|im_end|>\n'
        '<|im_start|>assistant\n'
        '<think>\n\n</think>\n\n'
    )


def extract_yes_no_prob(logprobs_payload: list[dict]) -> tuple[float, dict]:
    if not logprobs_payload:
        raise RuntimeError("Ollama returned empty logprobs list — verify Ollama version supports logprobs")
    first_tok = logprobs_payload[0]
    candidates = first_tok.get("top_logprobs") or [first_tok]
    yes_lp = None
    no_lp = None
    debug = {}
    for item in candidates:
        tok = item.get("token", "").strip().lower()
        lp = float(item.get("logprob", -100.0))
        debug[item.get("token", "")] = round(lp, 4)
        if tok == "yes" and (yes_lp is None or lp > yes_lp):
            yes_lp = lp
        elif tok == "no" and (no_lp is None or lp > no_lp):
            no_lp = lp
    if yes_lp is None and no_lp is None:
        raise RuntimeError(f"Neither 'yes' nor 'no' found in top_logprobs: {debug}")
    yes_lp = yes_lp if yes_lp is not None else -20.0
    no_lp = no_lp if no_lp is not None else -20.0
    # Numerically stable softmax over {yes, no}
    m = max(yes_lp, no_lp)
    p_yes = math.exp(yes_lp - m)
    p_no = math.exp(no_lp - m)
    score = p_yes / (p_yes + p_no)
    return score, debug


async def main() -> None:
    async with httpx.AsyncClient(base_url=OLLAMA_URL, timeout=120.0, trust_env=False) as client:
        ver = (await client.get("/api/version")).json()
        tags = (await client.get("/api/tags")).json()
        installed = {m["name"]: m.get("digest", "")[:16] for m in tags.get("models", [])}
        print("Ollama version:", ver)
        print("Installed models:", json.dumps(installed, indent=2))

        # 1. Embed spike
        if EMBED_MODEL in installed:
            # Warmup
            await client.post("/api/embed", json={"model": EMBED_MODEL, "input": "warmup"})
            t0 = time.perf_counter()
            r = await client.post(
                "/api/embed",
                json={"model": EMBED_MODEL, "input": ["What is the remote work stipend?", "Data retention schedule is 7 years."]},
            )
            r.raise_for_status()
            embs = r.json()["embeddings"]
            embed_ms = (time.perf_counter() - t0) * 1000
            print(f"\n[Embed] model={EMBED_MODEL} batch=2 dim={len(embs[0])} latency={embed_ms:.1f}ms")

            # Single query latency (10 runs)
            q_times = []
            for _ in range(10):
                t0 = time.perf_counter()
                r = await client.post("/api/embed", json={"model": EMBED_MODEL, "input": "What is the remote work home office stipend?"})
                r.raise_for_status()
                q_times.append((time.perf_counter() - t0) * 1000)
            q_times.sort()
            print(f"[Embed single query] median={q_times[5]:.1f}ms p95={q_times[9]:.1f}ms")

        # 2. Reranker spike (published Qwen3-Reranker reference examples!)
        if RERANK_MODEL in installed:
            ref_pairs = [
                ("What is the capital of China?", "The capital of China is Beijing.", True),
                ("Explain gravity", "Gravity is a force that attracts two bodies towards each other. It gives weight to physical objects and is responsible for the movement of planets around the sun.", True),
                ("What is the capital of China?", "Gravity is a force that attracts two bodies towards each other.", False),
                ("Explain gravity", "The capital of China is Beijing.", False),
            ]
            # Warmup
            await client.post(
                "/api/generate",
                json={
                    "model": RERANK_MODEL,
                    "prompt": format_qwen3_rerank_prompt(ref_pairs[0][0], ref_pairs[0][1]),
                    "raw": True,
                    "stream": False,
                    "logprobs": True,
                    "top_logprobs": 10,
                    "options": {"num_predict": 1, "temperature": 0.0, "num_ctx": 2048},
                },
            )
            print(f"\n[Reranker] model={RERANK_MODEL}")
            scores = []
            for q, d, expected in ref_pairs:
                t0 = time.perf_counter()
                resp = await client.post(
                    "/api/generate",
                    json={
                        "model": RERANK_MODEL,
                        "prompt": format_qwen3_rerank_prompt(q, d),
                        "raw": True,
                        "stream": False,
                        "logprobs": True,
                        "top_logprobs": 10,
                        "options": {"num_predict": 1, "temperature": 0.0, "num_ctx": 2048},
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                dt_ms = (time.perf_counter() - t0) * 1000
                score, debug = extract_yes_no_prob(data.get("logprobs", []))
                scores.append((expected, score, dt_ms))
                print(f"  expected={str(expected):5s} score={score:.4f} latency={dt_ms:.1f}ms top_logprobs={debug}")
            pos_min = min(s for e, s, _ in scores if e)
            neg_max = max(s for e, s, _ in scores if not e)
            print(f"  Separation: min_positive={pos_min:.4f} vs max_negative={neg_max:.4f}")
            assert pos_min > 0.85 and neg_max < 0.15, "Reranker failed reference sanity separation!"

        # 3. Generator / Verifier structured output spike
        schema = {
            "type": "object",
            "properties": {
                "verdict": {"type": "string", "enum": ["supported", "partially_supported", "unsupported", "contradicted"]},
                "rationale": {"type": "string"},
            },
            "required": ["verdict", "rationale"],
        }
        for gm in GEN_MODELS:
            if gm not in installed:
                continue
            show = (await client.post("/api/show", json={"name": gm})).json()
            caps = show.get("capabilities", [])
            t0 = time.perf_counter()
            resp = await client.post(
                "/api/chat",
                json={
                    "model": gm,
                    "stream": False,
                    "format": schema,
                    "think": False,
                    "options": {"num_ctx": 4096, "temperature": 0.0},
                    "messages": [
                        {"role": "system", "content": "Verify whether the claim is supported by the evidence. Output JSON."},
                        {"role": "user", "content": "Evidence: Employees receive a $750 annual home office stipend.\nClaim: Employees receive a $750 annual home office stipend."},
                    ],
                },
            )
            resp.raise_for_status()
            dt_ms = (time.perf_counter() - t0) * 1000
            content = resp.json()["message"]["content"]
            parsed = json.loads(content)
            print(f"\n[Chat/Verify] model={gm} caps={caps} latency={dt_ms:.1f}ms output={parsed}")


if __name__ == "__main__":
    asyncio.run(main())

