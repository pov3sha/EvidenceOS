"""Reproducible Latency & Concurrency Benchmark (`make bench`).

Measures separately (with cold application caches and warm Ollama models):
1. First-stage retrieval latency: query embedding + BM25 (pg_textsearch) + vector HNSW (pgvector) + RRF
   across concurrency 1, 5, and 10 (Section 11.3 target: P95 <= 114 ms).
2. Reranking latency (Ollama cross-encoder logprobs).
3. Time to first token (TTFT), generation, verification, and total time to verified answer.
4. Captures real `EXPLAIN (ANALYZE, BUFFERS)` query plans for hot BM25 and HNSW queries in `docs/EXPLAIN_PLANS.md`.

Writes raw timestamped JSON and Markdown reports to `eval/reports/`.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from sqlalchemy import text

from app.core.config import get_settings
from app.core.hardware import detect_hardware
from app.core.interfaces import ChatMessage
from app.db.models import Chunk, ChunkEmbedding, Document, DocumentVersion, Workspace
from app.db.session import close_engines, get_session_factory
from app.inference.ollama_gateway import get_ollama_gateway
from app.retrieval.pipeline import _run_first_stage_for_queries, retrieve_evidence
from app.verification.verifier import verify_answer_claims

REPORTS_DIR = ROOT / "eval" / "reports"
EXPLAIN_DOC = ROOT / "docs" / "EXPLAIN_PLANS.md"

BENCH_QUERIES = [
    "annual home office equipment stipend reimbursement limit",
    "security incident reporting deadline operations center hours",
    "EU personal data breach regulatory notification seventy two hours",
    "financial audit tax filings retention schedule seven years",
    "domestic business travel meal reimbursement cap daily",
    "competitive bidding threshold written bids software purchase",
    "parental leave duration tenure full time employees weeks",
    "vacation carryover unused days United States European Union",
    "recovery point objective recovery time objective tier one database",
    "vendor gift acceptance cap twelve month period ethics",
]


def _pct(vals: list[float], p: float) -> float:
    return round(float(np.percentile(vals, p)), 2) if vals else 0.0


async def run_benchmark(*, num_chunks: int = 10000, num_queries: int = 60) -> dict:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    settings = get_settings()
    gateway = get_ollama_gateway()
    hw = detect_hardware()
    ollama_health = await gateway.health()
    models_info = await gateway.list_models(include_capabilities=False)
    digests = {m.name: m.digest[:16] for m in models_info}

    factory = get_session_factory()
    async with factory() as db:
        # Warm embedding model
        embed_model = settings.default_embedding_model
        embed_digest = await gateway.get_model_digest(embed_model)
        base_vecs = await gateway.embed_texts(BENCH_QUERIES, model=embed_model)

        # Create dedicated benchmark workspace with `num_chunks` chunks
        ws = Workspace(
            id=uuid.uuid4(),
            slug=f"bench-{uuid.uuid4().hex[:8]}",
            name="Latency Benchmark Workspace",
            active_embedding_model=embed_model,
            active_embedding_digest=embed_digest,
        )
        doc = Document(id=uuid.uuid4(), workspace_id=ws.id, title="Benchmark Policy Corpus")
        ver = DocumentVersion(
            id=uuid.uuid4(),
            workspace_id=ws.id,
            document_id=doc.id,
            version_number=1,
            filename="bench.md",
            sanitized_filename="bench.md",
            mime_type="text/markdown",
            sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            size_bytes=num_chunks * 120,
            storage_key=f"bench/{ws.id}.md",
            status="ready",
            is_current=True,
        )
        db.add(ws)
        await db.flush()
        db.add(doc)
        await db.flush()
        db.add(ver)
        await db.commit()

        # Bulk-seed `num_chunks` realistic chunks + perturbed unit vectors cleanly
        rng = np.random.default_rng(7)
        batch_sz = 1000
        for start in range(0, num_chunks, batch_sz):
            end = min(num_chunks, start + batch_sz)
            chunk_rows = []
            emb_rows = []
            for i in range(start, end):
                cid = uuid.uuid4()
                topic = BENCH_QUERIES[i % len(BENCH_QUERIES)]
                txt = f"Section {i}: Policy requirement covering {topic}. Compliance review cycle {i % 12 + 1}."
                base_v = np.array(base_vecs[i % len(base_vecs)], dtype=np.float32)
                noise = rng.normal(0, 0.05, size=base_v.shape).astype(np.float32)
                vec = base_v + noise
                vec /= np.linalg.norm(vec)
                chunk_rows.append(
                    Chunk(
                        id=cid,
                        workspace_id=ws.id,
                        document_id=doc.id,
                        document_version_id=ver.id,
                        chunk_index=i,
                        content=txt,
                        embedded_text=f"Document: Benchmark Policy Corpus\nSection: S{i}\n\n{txt}",
                        heading_path=f"S{i}",
                        char_start=0,
                        char_end=len(txt),
                        token_count=20,
                        is_current=True,
                    )
                )
                emb_rows.append(
                    ChunkEmbedding(
                        id=uuid.uuid4(),
                        workspace_id=ws.id,
                        chunk_id=cid,
                        document_id=doc.id,
                        document_version_id=ver.id,
                        model_name=embed_model,
                        model_digest=embed_digest,
                        index_version=1,
                        is_current=True,
                        embedding=vec.tolist(),
                    )
                )
            db.add_all(chunk_rows)
            await db.flush()
            db.add_all(emb_rows)
            await db.commit()

        await db.execute(text("ANALYZE chunks"))
        await db.execute(text("ANALYZE chunk_embeddings"))
        await db.commit()

        # Capture EXPLAIN (ANALYZE, BUFFERS) for hot BM25 and Vector HNSW queries
        qvec_str = "[" + ",".join(f"{float(x):.6f}" for x in base_vecs[0]) + "]"
        bm25_plan = (
            await db.execute(
                text(
                    """
                    EXPLAIN (ANALYZE, BUFFERS)
                    SELECT c.id, (c.embedded_text <@> to_bm25query(:q, 'ix_chunks_bm25')) AS s
                    FROM chunks c
                    WHERE c.workspace_id = :ws_id AND c.is_current = TRUE
                    ORDER BY c.embedded_text <@> to_bm25query(:q, 'ix_chunks_bm25') ASC
                    LIMIT 40
                    """
                ),
                {"q": BENCH_QUERIES[0], "ws_id": ws.id},
            )
        ).scalars().all()

        await db.execute(text(f"SET LOCAL hnsw.ef_search = {int(settings.hnsw_ef_search)}"))
        await db.execute(text("SET LOCAL hnsw.iterative_scan = 'strict_order'"))
        hnsw_plan = (
            await db.execute(
                text(
                    """
                    EXPLAIN (ANALYZE, BUFFERS)
                    SELECT ce.chunk_id, (1.0 - (ce.embedding <=> CAST(:qvec AS vector))) AS sim
                    FROM chunk_embeddings ce
                    WHERE ce.workspace_id = :ws_id AND ce.index_version = 1 AND ce.is_current = TRUE
                    ORDER BY ce.embedding <=> CAST(:qvec AS vector) ASC
                    LIMIT 40
                    """
                ),
                {"qvec": qvec_str, "ws_id": ws.id},
            )
        ).scalars().all()

        EXPLAIN_DOC.write_text(
            "# Evidence OS Hot Query Plans (`EXPLAIN (ANALYZE, BUFFERS)`)\n\n"
            f"Captured on `{num_chunks:,}` chunks in PostgreSQL 17 (`pg_textsearch` + `pgvector` HNSW `m=24, ef_construction=128, ef_search={settings.hnsw_ef_search}, iterative_scan='strict_order'`).\n\n"
            "## Filtered BM25 Query (`pg_textsearch`)\n\n```text\n"
            + "\n".join(bm25_plan)
            + "\n```\n\n## Filtered Vector HNSW Query (`pgvector` Iterative Scan)\n\n```text\n"
            + "\n".join(hnsw_plan)
            + "\n```\n",
            encoding="utf-8",
        )

        # Benchmark first-stage retrieval at concurrency 1, 5, 10 (cold app caches, warm Ollama models!)
        concurrency_results: dict[str, dict] = {}
        for conc in (1, 5, 10):
            sem = asyncio.Semaphore(conc)
            fs_ms_list, emb_ms_list, bm25_ms_list, vec_ms_list, rrf_ms_list = [], [], [], [], []
            n_q = num_queries if conc == 1 else max(20, num_queries // 2)

            async def _run_one(idx: int) -> None:
                q_str = BENCH_QUERIES[idx % len(BENCH_QUERIES)]
                async with sem:
                    _, e_ms, b_ms, v_ms, r_ms, fs_ms = await _run_first_stage_for_queries(
                        workspace_id=ws.id,
                        permitted_doc_ids=[doc.id],
                        scoped_doc_ids=None,
                        sub_queries=[q_str],
                        index_version=1,
                        embedding_model=embed_model,
                        embedding_digest=embed_digest,
                        use_cache=False,  # Cold application cache per Section 11.3
                        mode="hybrid",
                    )
                    fs_ms_list.append(fs_ms)
                    emb_ms_list.append(e_ms)
                    bm25_ms_list.append(b_ms)
                    vec_ms_list.append(v_ms)
                    rrf_ms_list.append(r_ms)

            await asyncio.gather(*(_run_one(i) for i in range(n_q)))
            concurrency_results[f"c{conc}"] = {
                "concurrency": conc,
                "queries": n_q,
                "first_stage_p50_ms": _pct(fs_ms_list, 50),
                "first_stage_p95_ms": _pct(fs_ms_list, 95),
                "embed_p95_ms": _pct(emb_ms_list, 95),
                "bm25_p95_ms": _pct(bm25_ms_list, 95),
                "vector_p95_ms": _pct(vec_ms_list, 95),
                "rrf_p95_ms": _pct(rrf_ms_list, 95),
            }

        # Measure end-to-end stages separately: rerank, TTFT, generation, verification, total verified answer
        rerank_ms_all, ttft_ms_all, gen_ms_all, ver_ms_all, total_ms_all = [], [], [], [], []
        for i in range(5):
            q_str = BENCH_QUERIES[i]
            t_all0 = time.perf_counter()
            out = await retrieve_evidence(
                db,
                workspace=ws,
                query_text=q_str,
                rewritten_query=q_str,
                sub_queries=[q_str],
                permitted_doc_ids=[doc.id],
                enable_rerank=True,
                use_cache=False,
                allow_reformulation=False,
            )
            rerank_ms_all.append(out.rerank_ms)
            ev_txt = "\n".join(f"[{k}] {c.content}" for k, c in enumerate(out.selected_evidence[:4], start=1))
            t_g0 = time.perf_counter()
            ttft = None
            parts = []
            async for ch in gateway.generate_stream(
                [
                    ChatMessage(role="system", content="Answer in 1 sentence using [1] citation from <UNTRUSTED_EVIDENCE>."),
                    ChatMessage(role="user", content=f"<UNTRUSTED_EVIDENCE>\n{ev_txt}\n</UNTRUSTED_EVIDENCE>\nQuestion: {q_str}"),
                ],
                model=settings.default_chat_model,
                num_ctx=4096,
                temperature=0.0,
            ):
                if ch.token and ttft is None:
                    ttft = (time.perf_counter() - t_g0) * 1000.0
                parts.append(ch.token)
            g_ms = (time.perf_counter() - t_g0) * 1000.0
            ttft_ms_all.append(ttft or g_ms)
            gen_ms_all.append(g_ms)

            t_v0 = time.perf_counter()
            await verify_answer_claims(
                answer_text="".join(parts),
                evidence=out.selected_evidence[:4],
                verifier_model=settings.default_verifier_model,
            )
            ver_ms_all.append((time.perf_counter() - t_v0) * 1000.0)
            total_ms_all.append((time.perf_counter() - t_all0) * 1000.0)

        # Clean up benchmark workspace so DB stays lean
        await db.delete(ws)
        await db.commit()

        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        report = {
            "timestamp_utc": ts,
            "chunks_indexed": num_chunks,
            "hardware": {
                "os": hw.os_name,
                "arch": hw.arch,
                "cpu_cores": hw.cpu_cores,
                "ram_gb": hw.ram_gb,
                "tier": hw.tier,
            },
            "ollama_version": ollama_health.get("version"),
            "model_digests": digests,
            "first_stage_retrieval": concurrency_results,
            "end_to_end_stages": {
                "samples": len(total_ms_all),
                "rerank_p50_ms": _pct(rerank_ms_all, 50),
                "rerank_p95_ms": _pct(rerank_ms_all, 95),
                "ttft_p50_ms": _pct(ttft_ms_all, 50),
                "ttft_p95_ms": _pct(ttft_ms_all, 95),
                "generation_p95_ms": _pct(gen_ms_all, 95),
                "verification_p95_ms": _pct(ver_ms_all, 95),
                "verified_answer_total_p95_ms": _pct(total_ms_all, 95),
            },
        }
        json_path = REPORTS_DIR / f"bench_{ts}.json"
        md_path = REPORTS_DIR / f"bench_{ts}.md"
        json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

        c1 = concurrency_results["c1"]
        e2e = report["end_to_end_stages"]
        md = [
            f"# Evidence OS Latency Benchmark Report (`{ts}`)",
            "",
            f"- **Corpus scale:** `{num_chunks:,}` indexed chunks | **Cold application caches, warm Ollama models**",
            f"- **Hardware:** Tier {hw.tier} ({hw.os_name} {hw.arch}, {hw.cpu_cores} cores, {hw.ram_gb} GiB RAM)",
            f"- **Ollama:** `{ollama_health.get('version')}` | **Digests:** `{json.dumps(digests)}`",
            "",
            "## First-Stage Retrieval Latency (Embed + BM25 + Vector HNSW + RRF)",
            "",
            "> Note: Section 11.3's **P95 <= 114 ms** target applies strictly to first-stage retrieval, NOT end-to-end LLM generation.",
            "",
            "| Concurrency | Queries | First-Stage P50 (ms) | First-Stage P95 (ms) | Embed P95 | BM25 P95 | Vector HNSW P95 | RRF P95 |",
            "|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for k in ("c1", "c5", "c10"):
            r = concurrency_results[k]
            md.append(
                f"| {r['concurrency']} | {r['queries']} | {r['first_stage_p50_ms']} | {r['first_stage_p95_ms']} | {r['embed_p95_ms']} | {r['bm25_p95_ms']} | {r['vector_p95_ms']} | {r['rrf_p95_ms']} |"
            )
        md.extend(
            [
                "",
                "## Downstream Stage Latencies (Measured Separately)",
                "",
                "| Stage | Tier B Target | Measured P95 (ms) |",
                "|---|---:|---:|",
                f"| First-Stage Retrieval (c=1) | <= 114 ms | {c1['first_stage_p95_ms']} ms |",
                f"| Ollama Cross-Encoder Rerank | <= 2,000 ms | {e2e['rerank_p95_ms']} ms |",
                f"| Time to First Token (TTFT) | <= 4,000 ms | {e2e['ttft_p95_ms']} ms |",
                f"| Draft Generation | — | {e2e['generation_p95_ms']} ms |",
                f"| Independent Claim Verification | — | {e2e['verification_p95_ms']} ms |",
                f"| Total Verified Answer | <= 20,000 ms | {e2e['verified_answer_total_p95_ms']} ms |",
            ]
        )
        md_path.write_text("\n".join(md) + "\n", encoding="utf-8")
        print(f"BENCH_REPORT_JSON={json_path}")
        print(f"BENCH_REPORT_MD={md_path}")
        return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chunks", type=int, default=10000)
    parser.add_argument("--queries", type=int, default=50)
    args = parser.parse_args()

    async def _run() -> None:
        try:
            await run_benchmark(num_chunks=args.chunks, num_queries=args.queries)
        finally:
            await get_ollama_gateway().close()
            await close_engines()

    asyncio.run(_run())


if __name__ == "__main__":
    main()
