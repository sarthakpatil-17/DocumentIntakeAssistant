"""Milestone 3 document chunks and pgvector embeddings schema.

Creates `document_chunks` with `vector(768)` (matching live-verified
`gemini-embedding-001` output_dimensionality=768) plus indexing lifecycle
fields on `document_versions`, a partial HNSW cosine index on PostgreSQL,
and explicit least-privilege grants for `documind_app`.

Revision ID: 0003_m3_chunks_embeddings
Revises: 0002_m2_ingestion_parsing
Create Date: 2026-12-22
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.core.database import GUID, JSONType, VectorType

revision: str = "0003_m3_chunks_embeddings"
down_revision: Union[str, None] = "0002_m2_ingestion_parsing"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

EMBEDDING_VECTOR_DIM = 768


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    json_empty_array = sa.text("'[]'::jsonb") if is_postgres else sa.text("'[]'")

    if is_postgres:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector;")

    with op.batch_alter_table("document_versions") as batch_op:
        batch_op.add_column(
            sa.Column(
                "indexing_status",
                sa.String(length=24),
                nullable=False,
                server_default="not_indexed",
            )
        )
        batch_op.add_column(sa.Column("indexing_run_id", GUID(), nullable=True))
        batch_op.add_column(
            sa.Column("indexing_lease_owner", sa.String(length=128), nullable=True)
        )
        batch_op.add_column(
            sa.Column("indexing_lease_expires_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "chunk_count",
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )
        batch_op.add_column(sa.Column("embedding_model", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("embedding_dim", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("indexing_error_code", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column("indexing_error_detail_safe", sa.String(length=500), nullable=True)
        )
        batch_op.create_check_constraint(
            "indexing_status_valid",
            "indexing_status IN ('not_indexed', 'queued', 'indexing', 'indexed', 'failed', 'blocked_local_only')",
        )
        batch_op.create_check_constraint(
            "chunk_count_non_negative",
            "chunk_count >= 0",
        )
        batch_op.create_check_constraint(
            "embedding_dim_positive",
            "embedding_dim IS NULL OR embedding_dim > 0",
        )
        batch_op.create_index(
            "ix_document_versions_workspace_idx_status",
            ["workspace_id", "indexing_status", "updated_at"],
            unique=False,
        )

    op.create_table(
        "document_chunks",
        sa.Column("id", GUID(), nullable=False),
        sa.Column("workspace_id", GUID(), nullable=False),
        sa.Column("document_id", GUID(), nullable=False),
        sa.Column("document_version_id", GUID(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("token_estimate", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("section_path", sa.Text(), nullable=True),
        sa.Column(
            "source_block_ids_json",
            JSONType(),
            nullable=False,
            server_default=json_empty_array,
        ),
        sa.Column("primary_bbox_json", JSONType(), nullable=True),
        sa.Column("char_start", sa.Integer(), nullable=True),
        sa.Column("char_end", sa.Integer(), nullable=True),
        sa.Column("embedding", VectorType(EMBEDDING_VECTOR_DIM), nullable=True),
        sa.Column("embedding_model", sa.String(length=64), nullable=True),
        sa.Column("embedding_dim", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "chunk_index >= 0", name=op.f("ck_document_chunks_chunk_index_non_negative")
        ),
        sa.CheckConstraint(
            "token_estimate >= 0", name=op.f("ck_document_chunks_token_estimate_non_negative")
        ),
        sa.CheckConstraint(
            "page_start IS NULL OR page_start >= 1",
            name=op.f("ck_document_chunks_page_start_positive"),
        ),
        sa.CheckConstraint(
            "page_end IS NULL OR page_end >= 1",
            name=op.f("ck_document_chunks_page_end_positive"),
        ),
        sa.CheckConstraint(
            "page_start IS NULL OR page_end IS NULL OR page_end >= page_start",
            name=op.f("ck_document_chunks_page_range_valid"),
        ),
        sa.CheckConstraint(
            "embedding_dim IS NULL OR embedding_dim > 0",
            name=op.f("ck_document_chunks_embedding_dim_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_document_chunks_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_document_chunks_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["document_version_id"],
            ["document_versions.id"],
            name=op.f("fk_document_chunks_document_version_id_document_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_chunks")),
        sa.UniqueConstraint(
            "document_version_id", "chunk_index", name="uq_document_chunks_version_index"
        ),
    )
    op.create_index(
        op.f("ix_document_chunks_workspace_id"), "document_chunks", ["workspace_id"], unique=False
    )
    op.create_index(
        op.f("ix_document_chunks_document_id"), "document_chunks", ["document_id"], unique=False
    )
    op.create_index(
        op.f("ix_document_chunks_document_version_id"),
        "document_chunks",
        ["document_version_id"],
        unique=False,
    )
    op.create_index(
        "ix_document_chunks_workspace_version_index",
        "document_chunks",
        ["workspace_id", "document_version_id", "chunk_index"],
        unique=False,
    )
    op.create_index(
        "ix_document_chunks_workspace_doc",
        "document_chunks",
        ["workspace_id", "document_id"],
        unique=False,
    )

    if is_postgres:
        op.execute(
            """
            CREATE INDEX ix_document_chunks_embedding_hnsw
            ON document_chunks
            USING hnsw (embedding vector_cosine_ops)
            WHERE embedding IS NOT NULL;
            """
        )
        op.execute(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'documind_app') THEN
                    GRANT SELECT, INSERT, UPDATE, DELETE ON document_chunks TO documind_app;
                END IF;
            END
            $$;
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    if is_postgres:
        op.execute("DROP INDEX IF EXISTS ix_document_chunks_embedding_hnsw;")

    op.drop_index("ix_document_chunks_workspace_doc", table_name="document_chunks")
    op.drop_index("ix_document_chunks_workspace_version_index", table_name="document_chunks")
    op.drop_index(op.f("ix_document_chunks_document_version_id"), table_name="document_chunks")
    op.drop_index(op.f("ix_document_chunks_document_id"), table_name="document_chunks")
    op.drop_index(op.f("ix_document_chunks_workspace_id"), table_name="document_chunks")
    op.drop_table("document_chunks")

    with op.batch_alter_table("document_versions") as batch_op:
        batch_op.drop_index("ix_document_versions_workspace_idx_status")
        batch_op.drop_constraint("embedding_dim_positive", type_="check")
        batch_op.drop_constraint("chunk_count_non_negative", type_="check")
        batch_op.drop_constraint("indexing_status_valid", type_="check")
        batch_op.drop_column("indexing_error_detail_safe")
        batch_op.drop_column("indexing_error_code")
        batch_op.drop_column("indexed_at")
        batch_op.drop_column("embedding_dim")
        batch_op.drop_column("embedding_model")
        batch_op.drop_column("chunk_count")
        batch_op.drop_column("indexing_lease_expires_at")
        batch_op.drop_column("indexing_lease_owner")
        batch_op.drop_column("indexing_run_id")
        batch_op.drop_column("indexing_status")
