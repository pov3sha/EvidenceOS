"""PostgreSQL true BM25 (pg_textsearch) and filtered HNSW (pgvector) index adapters.

Both indexes apply workspace_id, is_current, ACL (permitted_doc_ids), and optional
document scope filters INSIDE SQL BEFORE top-k ranking.
"""
from __future__ import annotations

import re
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.interfaces import RetrievedCandidate


def _sanitize_bm25_query(query: str) -> str:
    # Keep alphanumeric, hyphens, apostrophes, spaces; avoid empty/punctuation-only bm25query errors
    cleaned = re.sub(r"[^\w\s\-']", " ", query)
    cleaned = " ".join(cleaned.split())
    return cleaned[:500]


class PgBm25LexicalIndex:
    """True BM25 search powered by `pg_textsearch` (`USING bm25` + `<@>` operator)."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def search_bm25(
        self,
        query: str,
        *,
        workspace_id: UUID,
        permitted_doc_ids: list[UUID] | None,
        document_ids: list[UUID] | None = None,
        limit: int = 40,
    ) -> list[RetrievedCandidate]:
        cleaned = _sanitize_bm25_query(query)
        if not cleaned:
            return []
        effective_docs = permitted_doc_ids
        if document_ids is not None:
            if effective_docs is None:
                effective_docs = document_ids
            else:
                allowed_set = set(effective_docs)
                effective_docs = [d for d in document_ids if d in allowed_set]
        if effective_docs is not None and len(effective_docs) == 0:
            return []

        sql = text(
            """
            SELECT
                c.id AS chunk_id,
                c.document_id,
                c.document_version_id,
                c.section_id,
                c.content,
                s.content AS parent_content,
                d.title AS document_title,
                c.heading_path,
                c.page_number,
                c.char_start,
                c.char_end,
                c.bbox_json,
                dv.version_number,
                dv.effective_date,
                c.metadata_json,
                (c.embedded_text <@> to_bm25query(:q, 'ix_chunks_bm25')) AS raw_bm25
            FROM chunks c
            JOIN documents d ON d.id = c.document_id
            JOIN document_versions dv ON dv.id = c.document_version_id
            LEFT JOIN sections s ON s.id = c.section_id
            WHERE c.workspace_id = :ws_id
              AND c.is_current = TRUE
              AND d.is_deleted = FALSE
              AND dv.status IN ('indexed', 'claims_extracted', 'ready')
              AND (:has_doc_filter = FALSE OR c.document_id = ANY(:doc_ids))
            ORDER BY c.embedded_text <@> to_bm25query(:q, 'ix_chunks_bm25') ASC
            LIMIT :lim
            """
        )
        rows = (
            await self.db.execute(
                sql,
                {
                    "q": cleaned,
                    "ws_id": workspace_id,
                    "has_doc_filter": effective_docs is not None,
                    "doc_ids": effective_docs or [],
                    "lim": limit,
                },
            )
        ).mappings().all()

        results: list[RetrievedCandidate] = []
        for rank, row in enumerate(rows, start=1):
            raw_score = float(row["raw_bm25"])
            # pg_textsearch returns negative BM25 scores (more negative = higher relevance); ignore 0.0 non-matches
            if raw_score >= 0.0:
                continue
            results.append(
                RetrievedCandidate(
                    chunk_id=row["chunk_id"],
                    document_id=row["document_id"],
                    document_version_id=row["document_version_id"],
                    section_id=row["section_id"],
                    content=row["content"],
                    parent_content=row["parent_content"],
                    document_title=row["document_title"],
                    heading_path=row["heading_path"] or "",
                    page_number=row["page_number"],
                    char_start=int(row["char_start"]),
                    char_end=int(row["char_end"]),
                    bbox=row["bbox_json"],
                    version_number=int(row["version_number"]),
                    effective_date=row["effective_date"].isoformat() if row["effective_date"] else None,
                    bm25_rank=rank,
                    bm25_score=-raw_score,  # Positive BM25 magnitude for readability
                    metadata=row["metadata_json"] or {},
                )
            )
        return results


class PgVectorHnswIndex:
    """Filtered cosine-similarity vector search using pgvector HNSW iterative index scans."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def search_vector(
        self,
        query_embedding: list[float],
        *,
        workspace_id: UUID,
        permitted_doc_ids: list[UUID] | None,
        index_version: int,
        document_ids: list[UUID] | None = None,
        limit: int = 40,
    ) -> list[RetrievedCandidate]:
        effective_docs = permitted_doc_ids
        if document_ids is not None:
            if effective_docs is None:
                effective_docs = document_ids
            else:
                allowed_set = set(effective_docs)
                effective_docs = [d for d in document_ids if d in allowed_set]
        if effective_docs is not None and len(effective_docs) == 0:
            return []

        settings = get_settings()
        vec_literal = "[" + ",".join(f"{float(x):.6f}" for x in query_embedding) + "]"

        # Enable pgvector iterative HNSW scan so selective workspace/ACL filters keep high recall
        await self.db.execute(text(f"SET LOCAL hnsw.ef_search = {int(settings.hnsw_ef_search)}"))
        await self.db.execute(text("SET LOCAL hnsw.iterative_scan = 'strict_order'"))
        await self.db.execute(text("SET LOCAL hnsw.max_scan_tuples = 20000"))

        sql = text(
            """
            SELECT
                c.id AS chunk_id,
                c.document_id,
                c.document_version_id,
                c.section_id,
                c.content,
                s.content AS parent_content,
                d.title AS document_title,
                c.heading_path,
                c.page_number,
                c.char_start,
                c.char_end,
                c.bbox_json,
                dv.version_number,
                dv.effective_date,
                c.metadata_json,
                (1.0 - (ce.embedding <=> CAST(:qvec AS vector))) AS cosine_sim
            FROM chunk_embeddings ce
            JOIN chunks c ON c.id = ce.chunk_id
            JOIN documents d ON d.id = ce.document_id
            JOIN document_versions dv ON dv.id = ce.document_version_id
            LEFT JOIN sections s ON s.id = c.section_id
            WHERE ce.workspace_id = :ws_id
              AND ce.index_version = :idx_ver
              AND ce.is_current = TRUE
              AND d.is_deleted = FALSE
              AND dv.status IN ('indexed', 'claims_extracted', 'ready')
              AND (:has_doc_filter = FALSE OR ce.document_id = ANY(:doc_ids))
            ORDER BY ce.embedding <=> CAST(:qvec AS vector) ASC
            LIMIT :lim
            """
        )
        rows = (
            await self.db.execute(
                sql,
                {
                    "qvec": vec_literal,
                    "ws_id": workspace_id,
                    "idx_ver": index_version,
                    "has_doc_filter": effective_docs is not None,
                    "doc_ids": effective_docs or [],
                    "lim": limit,
                },
            )
        ).mappings().all()

        results: list[RetrievedCandidate] = []
        for rank, row in enumerate(rows, start=1):
            results.append(
                RetrievedCandidate(
                    chunk_id=row["chunk_id"],
                    document_id=row["document_id"],
                    document_version_id=row["document_version_id"],
                    section_id=row["section_id"],
                    content=row["content"],
                    parent_content=row["parent_content"],
                    document_title=row["document_title"],
                    heading_path=row["heading_path"] or "",
                    page_number=row["page_number"],
                    char_start=int(row["char_start"]),
                    char_end=int(row["char_end"]),
                    bbox=row["bbox_json"],
                    version_number=int(row["version_number"]),
                    effective_date=row["effective_date"].isoformat() if row["effective_date"] else None,
                    vector_rank=rank,
                    vector_score=float(row["cosine_sim"]),
                    metadata=row["metadata_json"] or {},
                )
            )
        return results

