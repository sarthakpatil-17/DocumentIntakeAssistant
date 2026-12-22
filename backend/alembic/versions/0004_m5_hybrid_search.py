"""Milestone 5 hybrid search PostgreSQL full-text search column and GIN index.

Adds a stored generated `tsvector` column `search_vector` (weighting chunk
body text as 'A' and section_path as 'B') plus a GIN index on
`document_chunks` for PostgreSQL. Existing chunks and embeddings are
preserved untouched and automatically populated by PostgreSQL.

Revision ID: 0004_m5_hybrid_search
Revises: 0003_m3_chunks_embeddings
Create Date: 2026-12-22
"""
from typing import Sequence, Union

from alembic import op


revision: str = "0004_m5_hybrid_search"
down_revision: Union[str, None] = "0003_m3_chunks_embeddings"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # Stored generated column automatically backfills existing rows and stays
    # synchronized on INSERT/UPDATE without changing ingestion or indexing code.
    op.execute(
        """
        ALTER TABLE document_chunks
        ADD COLUMN IF NOT EXISTS search_vector tsvector
        GENERATED ALWAYS AS (
            setweight(to_tsvector('english', coalesce(section_path, '')), 'B') ||
            setweight(to_tsvector('english', coalesce(text, '')), 'A')
        ) STORED;
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_document_chunks_search_vector_gin
        ON document_chunks
        USING gin (search_vector);
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute("DROP INDEX IF EXISTS ix_document_chunks_search_vector_gin;")
    op.execute("ALTER TABLE document_chunks DROP COLUMN IF EXISTS search_vector;")
