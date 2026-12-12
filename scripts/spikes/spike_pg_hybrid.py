"""Phase 2 Risk Spike 1: PostgreSQL 17 + pg_textsearch (BM25) + pgvector (HNSW iterative scan).

Verifies:
1. Both `vector` and `pg_textsearch` extensions load and report versions.
2. Filtered BM25 (`WHERE workspace_id = ... AND is_current = true`) returns true BM25 scores
   excluding other workspaces BEFORE ranking, with EXPLAIN (ANALYZE, BUFFERS).
3. Filtered pgvector HNSW with `hnsw.iterative_scan = 'strict_order'` matches exact brute-force
   top-k recall on selective workspace filters.
4. Measures latency on multi-workspace synthetic corpus.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import random
import time
import uuid

import asyncpg
import numpy as np
from pgvector.asyncpg import register_vector

DSN = os.environ.get("SPIKE_PG_DSN", "postgresql://evidence:evidence@127.0.0.1:5433/evidence_spike")


async def main() -> None:
    conn = await asyncpg.connect(DSN)
    try:
        await conn.execute("CREATE EXTENSION IF NOT EXISTS vector;")
        await conn.execute("CREATE EXTENSION IF NOT EXISTS pg_textsearch;")
        await register_vector(conn)

        exts = await conn.fetch(
            "SELECT extname, extversion FROM pg_extension WHERE extname IN ('vector', 'pg_textsearch') ORDER BY extname;"
        )
        pg_ver = await conn.fetchval("SHOW server_version;")
        print(f"PostgreSQL: {pg_ver}")
        for row in exts:
            print(f"  Extension {row['extname']}: {row['extversion']}")

        await conn.execute("DROP TABLE IF EXISTS spike_chunks;")
        await conn.execute(
            """
            CREATE TABLE spike_chunks (
                id UUID PRIMARY KEY,
                workspace_id UUID NOT NULL,
                is_current BOOLEAN NOT NULL DEFAULT TRUE,
                content TEXT NOT NULL,
                embedding vector(128) NOT NULL
            );
            """
        )

        # Create 10 workspaces; workspace 0 has 10% of rows (selective filter test)
        rng = np.random.default_rng(42)
        py_rng = random.Random(42)
        workspaces = [uuid.uuid4() for _ in range(10)]
        topics = [
            "remote work reimbursement policy home office stipend equipment",
            "data retention schedule audit logs seven years deletion compliance",
            "expense approval threshold manager signoff travel airfare economy",
            "incident response breach notification seventy two hours security",
            "vacation accrual carryover limit parental leave benefits handbook",
            "vendor procurement competitive bidding contract review legal",
        ]

        rows = []
        n_rows = 3000
        for i in range(n_rows):
            ws = workspaces[i % len(workspaces)]
            is_curr = ((i // len(workspaces)) % 5) != 0
            base_topic = topics[(i // len(workspaces)) % len(topics)]
            noise = " ".join(py_rng.choices(["policy", "section", "clause", "annual", "quarter", "standard", "employee", "enterprise", "review"], k=12))
            text = f"Document {i}: {base_topic}. {noise}."
            vec = rng.normal(size=128).astype(np.float32)
            vec /= np.linalg.norm(vec)
            rows.append((uuid.uuid4(), ws, is_curr, text, vec))

        await conn.copy_records_to_table(
            "spike_chunks",
            records=rows,
            columns=["id", "workspace_id", "is_current", "content", "embedding"],
        )

        # Create true BM25 index (pg_textsearch) and HNSW vector index (pgvector)
        await conn.execute(
            "CREATE INDEX spike_chunks_bm25_idx ON spike_chunks USING bm25(content) WITH (text_config = 'english');"
        )
        await conn.execute(
            "CREATE INDEX spike_chunks_ws_idx ON spike_chunks (workspace_id, is_current);"
        )
        await conn.execute(
            "CREATE INDEX spike_chunks_hnsw_idx ON spike_chunks USING hnsw (embedding vector_cosine_ops) WITH (m = 24, ef_construction = 128);"
        )
        await conn.execute("ANALYZE spike_chunks;")

        target_ws = workspaces[0]

        # Test 1: Filtered BM25 query
        bm25_sql = """
            SELECT id, workspace_id, is_current,
                   (content <@> to_bm25query('remote work reimbursement stipend', 'spike_chunks_bm25_idx')) AS bm25_score
            FROM spike_chunks
            WHERE workspace_id = $1 AND is_current = TRUE
            ORDER BY content <@> to_bm25query('remote work reimbursement stipend', 'spike_chunks_bm25_idx') ASC
            LIMIT 10;
        """
        t0 = time.perf_counter()
        bm25_rows = await conn.fetch(bm25_sql, target_ws)
        bm25_ms = (time.perf_counter() - t0) * 1000

        assert len(bm25_rows) == 10, f"Expected 10 filtered BM25 rows, got {len(bm25_rows)}"
        assert all(r["workspace_id"] == target_ws and r["is_current"] for r in bm25_rows), "Tenant/version filter leaked!"
        assert bm25_rows[0]["bm25_score"] < 0, f"Expected negative BM25 score from pg_textsearch, got {bm25_rows[0]['bm25_score']}"

        explain_bm25 = await conn.fetch(f"EXPLAIN (ANALYZE, BUFFERS) {bm25_sql}", target_ws)
        print(f"\n[BM25 Filtered] rows={len(bm25_rows)} top_score={bm25_rows[0]['bm25_score']:.4f} latency={bm25_ms:.2f}ms")
        for line in explain_bm25:
            print("  " + line[0])

        # Test 2: Filtered pgvector HNSW iterative scan vs exact brute-force recall
        recalls_default = []
        recalls_iterative = []
        iter_latencies = []

        for q_idx in range(25):
            q = rng.normal(size=128).astype(np.float32)
            q /= np.linalg.norm(q)

            # Exact ground truth (disable index scan)
            async with conn.transaction():
                await conn.execute("SET LOCAL enable_indexscan = off;")
                await conn.execute("SET LOCAL enable_bitmapscan = off;")
                exact = await conn.fetch(
                    """
                    SELECT id FROM spike_chunks
                    WHERE workspace_id = $1 AND is_current = TRUE
                    ORDER BY embedding <=> $2 ASC
                    LIMIT 10;
                    """,
                    target_ws,
                    q,
                )
            exact_ids = {r["id"] for r in exact}

            # Default HNSW (no iterative scan)
            async with conn.transaction():
                await conn.execute("SET LOCAL hnsw.ef_search = 40;")
                await conn.execute("SET LOCAL hnsw.iterative_scan = 'off';")
                default_res = await conn.fetch(
                    """
                    SELECT id FROM spike_chunks
                    WHERE workspace_id = $1 AND is_current = TRUE
                    ORDER BY embedding <=> $2 ASC
                    LIMIT 10;
                    """,
                    target_ws,
                    q,
                )
            recalls_default.append(len(exact_ids & {r["id"] for r in default_res}) / len(exact_ids))

            # Iterative HNSW scan (strict_order, ef_search=128)
            t0 = time.perf_counter()
            async with conn.transaction():
                await conn.execute("SET LOCAL hnsw.ef_search = 128;")
                await conn.execute("SET LOCAL hnsw.iterative_scan = 'strict_order';")
                await conn.execute("SET LOCAL hnsw.max_scan_tuples = 20000;")
                iter_res = await conn.fetch(
                    """
                    SELECT id, workspace_id, is_current FROM spike_chunks
                    WHERE workspace_id = $1 AND is_current = TRUE
                    ORDER BY embedding <=> $2 ASC
                    LIMIT 10;
                    """,
                    target_ws,
                    q,
                )
            iter_latencies.append((time.perf_counter() - t0) * 1000)
            assert all(r["workspace_id"] == target_ws and r["is_current"] for r in iter_res)
            recalls_iterative.append(len(exact_ids & {r["id"] for r in iter_res}) / len(exact_ids))

        summary = {
            "postgres_version": pg_ver,
            "extensions": {r["extname"]: r["extversion"] for r in exts},
            "bm25_filtered_latency_ms": round(bm25_ms, 2),
            "bm25_top_score": round(float(bm25_rows[0]["bm25_score"]), 4),
            "hnsw_filtered_recall_default_off": round(sum(recalls_default) / len(recalls_default), 4),
            "hnsw_filtered_recall_iterative_strict": round(sum(recalls_iterative) / len(recalls_iterative), 4),
            "hnsw_iterative_p95_ms": round(float(np.percentile(iter_latencies, 95)), 2),
        }
        print("\n[SUMMARY]", json.dumps(summary, indent=2))
        assert summary["hnsw_filtered_recall_iterative_strict"] >= 0.95, "Iterative HNSW recall too low!"
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
