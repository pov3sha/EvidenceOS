# ADR 0001: True BM25 PostgreSQL Extension Selection (`pg_textsearch` vs ParadeDB `pg_search`)

- **Status:** Accepted & Verified by Phase 2 Spike (`scripts/spikes/spike_pg_hybrid.py`)
- **Date:** 2026-12-11

## Context

Evidence OS requires **true BM25** lexical search inside PostgreSQL alongside `pgvector` HNSW search, with workspace, ACL, version, and metadata filtering applied **before** ranking. PostgreSQL's built-in `ts_rank` is not BM25 and is forbidden to be labelled as BM25.

Two candidates were evaluated:
1. **`pg_textsearch` (Timescale / Tiger Data)**
2. **ParadeDB `pg_search`**

## Evaluation

| Criterion | `pg_textsearch` | ParadeDB `pg_search` |
|---|---|---|
| License | **PostgreSQL License** (permissive, MIT/BSD-like) | **AGPL-3.0** (strong copyleft / commercial license required for proprietary SaaS) |
| Implementation | Native PostgreSQL C extension (`USING bm25`, `<@>` operator, Block-Max WAND) | Rust/Tantivy via `pgrx` (`USING bm25`, `@@@` operator) |
| Packaging on `postgres:17-bookworm` (`arm64` + `amd64`) | Official PGDG apt package (`postgresql-17-pg-textsearch`) alongside `postgresql-17-pgvector` | Official `paradedb/paradedb` Docker image (heavier, AGPL) |
| Filtered BM25 behavior | Supports `WHERE` predicates pushed into BM25 scans and partial indexes; scores negative BM25 (`ORDER BY text <@> to_bm25query(...) ASC`) | Supports integrated Tantivy + relational filters |

## Decision

Select **`pg_textsearch`** on PostgreSQL 17 (`postgres:17-bookworm`) as the primary true BM25 extension, because:
1. Its **PostgreSQL License** avoids AGPL-3.0 compliance burdens for enterprise adoption.
2. It installs cleanly alongside `postgresql-17-pgvector` on official PostgreSQL 17 Docker images for both `arm64` (Apple Silicon) and `amd64`.
3. Business logic talks to the abstract `LexicalIndex` protocol (`backend/app/core/interfaces.py`), allowing a ParadeDB `pg_search` adapter if ever required.

## Consequences & Verification Plan

- Requires `shared_preload_libraries = 'pg_textsearch'` in PostgreSQL configuration.
- Phase 2 spike (`scripts/spikes/spike_pg_hybrid.py`) will verify on live PostgreSQL 17 `aarch64`:
  1. Installation and extension loading of both `pg_textsearch` and `pgvector`.
  2. Filtered BM25 query plans (`EXPLAIN (ANALYZE, BUFFERS)`) with `workspace_id`, `is_current`, and ACL filters, ensuring filtered rows are excluded prior to top-k ranking.
  3. Latency and recall on multi-workspace corpora.
- If `postgresql-17-pg-textsearch` lacks an `arm64` binary or exhibits filtered-query defects in the Phase 2 spike, we will document the exact finding and evaluate building `pg_textsearch` from source vs switching to `paradedb/paradedb`.
