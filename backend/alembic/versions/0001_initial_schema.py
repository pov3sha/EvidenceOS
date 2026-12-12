"""Initial Evidence OS schema: all 27 tables, pgvector HNSW, pg_textsearch BM25, and append-only audit trigger.

Revision ID: 0001_initial_schema
Revises: None
Create Date: 2026-12-11
"""
from __future__ import annotations

from alembic import op
from app.db.base import Base
from app.db import models  # noqa: F401

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()

    # Extensions (already created by DB init script as superuser; IF NOT EXISTS is safe)
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_textsearch")

    # Create all 27 tables from declarative metadata cleanly
    Base.metadata.create_all(bind=bind, checkfirst=True)

    # Sequence for audit_events.seq (one statement per execute for asyncpg)
    op.execute("CREATE SEQUENCE IF NOT EXISTS audit_events_seq_seq")
    op.execute("ALTER TABLE audit_events ALTER COLUMN seq SET DEFAULT nextval('audit_events_seq_seq')")
    op.execute("ALTER SEQUENCE audit_events_seq_seq OWNED BY audit_events.seq")

    # True BM25 index (pg_textsearch) on chunks.embedded_text
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_chunks_bm25 "
        "ON chunks USING bm25(embedded_text) WITH (text_config = 'english')"
    )

    # pgvector HNSW indexes (tuned from Phase 2 spike: m=24, ef_construction=128)
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_chunk_embeddings_hnsw "
        "ON chunk_embeddings USING hnsw (embedding vector_cosine_ops) "
        "WITH (m = 24, ef_construction = 128)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_policy_claims_hnsw "
        "ON policy_claims USING hnsw (embedding vector_cosine_ops) "
        "WITH (m = 16, ef_construction = 64)"
    )

    # Enforce append-only immutability on audit_events at the database layer
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_audit_event_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'audit_events is append-only; UPDATE and DELETE are forbidden';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute("DROP TRIGGER IF EXISTS trg_audit_events_immutable ON audit_events")
    op.execute(
        """
        CREATE TRIGGER trg_audit_events_immutable
        BEFORE UPDATE OR DELETE ON audit_events
        FOR EACH ROW EXECUTE FUNCTION prevent_audit_event_mutation()
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    op.execute("DROP TRIGGER IF EXISTS trg_audit_events_immutable ON audit_events")
    op.execute("DROP FUNCTION IF EXISTS prevent_audit_event_mutation()")
    op.execute("DROP INDEX IF EXISTS ix_policy_claims_hnsw")
    op.execute("DROP INDEX IF EXISTS ix_chunk_embeddings_hnsw")
    op.execute("DROP INDEX IF EXISTS ix_chunks_bm25")
    Base.metadata.drop_all(bind=bind, checkfirst=True)
    op.execute("DROP SEQUENCE IF EXISTS audit_events_seq_seq")
