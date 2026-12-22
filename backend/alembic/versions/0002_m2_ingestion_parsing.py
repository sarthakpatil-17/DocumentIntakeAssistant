"""Milestone 2 ingestion and parsing schema (processing lifecycle, pages, blocks).

NOTE ON EMBEDDING / VECTOR MIGRATION:
`document_chunks` and `vector(768)` for `gemini-embedding-001` are intentionally NOT
created in this migration. They remain gated until live Gemini embedding API
verification succeeds.

Revision ID: 0002_m2_ingestion_parsing
Revises: 0001_m1_foundation
Create Date: 2026-12-22
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.core.database import GUID, JSONType

revision: str = "0002_m2_ingestion_parsing"
down_revision: Union[str, None] = "0001_m1_foundation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    bool_false_default = sa.text("false") if is_postgres else sa.text("0")
    json_empty_default = sa.text("'{}'::jsonb") if is_postgres else sa.text("'{}'")

    with op.batch_alter_table("document_versions") as batch_op:
        batch_op.add_column(
            sa.Column(
                "processing_status",
                sa.String(length=24),
                nullable=False,
                server_default="uploaded",
            )
        )
        batch_op.add_column(
            sa.Column(
                "processing_attempts",
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )
        batch_op.add_column(sa.Column("processing_run_id", GUID(), nullable=True))
        batch_op.add_column(
            sa.Column("processing_lease_owner", sa.String(length=128), nullable=True)
        )
        batch_op.add_column(
            sa.Column("processing_lease_expires_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(sa.Column("celery_task_id", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("page_count", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "ocr_used",
                sa.Boolean(),
                nullable=False,
                server_default=bool_false_default,
            )
        )
        batch_op.add_column(sa.Column("ocr_engine", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("parser_name", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("parser_version", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column(
                "parse_summary_json",
                JSONType(),
                nullable=False,
                server_default=json_empty_default,
            )
        )
        batch_op.add_column(sa.Column("parse_duration_ms", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("processing_started_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("processing_completed_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(sa.Column("error_code", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("error_detail_safe", sa.String(length=500), nullable=True))
        batch_op.create_check_constraint(
            "processing_status_valid",
            "processing_status IN ('uploaded', 'queued', 'processing', 'completed', 'failed')",
        )
        batch_op.create_check_constraint(
            "processing_attempts_non_negative",
            "processing_attempts >= 0",
        )
        batch_op.create_index(
            "ix_document_versions_workspace_proc_status",
            ["workspace_id", "processing_status", "updated_at"],
            unique=False,
        )

    op.create_table(
        "document_pages",
        sa.Column("id", GUID(), nullable=False),
        sa.Column("workspace_id", GUID(), nullable=False),
        sa.Column("document_version_id", GUID(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("width_pt", sa.Float(), nullable=True),
        sa.Column("height_pt", sa.Float(), nullable=True),
        sa.Column("text_content", sa.Text(), nullable=False, server_default=""),
        sa.Column("char_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ocr_used", sa.Boolean(), nullable=False, server_default=bool_false_default),
        sa.Column("ocr_engine", sa.String(length=32), nullable=True),
        sa.Column("ocr_confidence", sa.Float(), nullable=True),
        sa.Column("has_images", sa.Boolean(), nullable=False, server_default=bool_false_default),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "page_number >= 1", name=op.f("ck_document_pages_page_number_positive")
        ),
        sa.CheckConstraint(
            "char_count >= 0", name=op.f("ck_document_pages_char_count_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_document_pages_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["document_version_id"],
            ["document_versions.id"],
            name=op.f("fk_document_pages_document_version_id_document_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_pages")),
        sa.UniqueConstraint(
            "document_version_id", "page_number", name="uq_document_pages_version_page"
        ),
    )
    op.create_index(
        op.f("ix_document_pages_workspace_id"), "document_pages", ["workspace_id"], unique=False
    )
    op.create_index(
        op.f("ix_document_pages_document_version_id"),
        "document_pages",
        ["document_version_id"],
        unique=False,
    )
    op.create_index(
        "ix_document_pages_workspace_version_page",
        "document_pages",
        ["workspace_id", "document_version_id", "page_number"],
        unique=False,
    )

    op.create_table(
        "document_blocks",
        sa.Column("id", GUID(), nullable=False),
        sa.Column("workspace_id", GUID(), nullable=False),
        sa.Column("document_version_id", GUID(), nullable=False),
        sa.Column("page_id", GUID(), nullable=True),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("block_order", sa.Integer(), nullable=False),
        sa.Column("block_type", sa.String(length=32), nullable=False),
        sa.Column("heading_level", sa.Integer(), nullable=True),
        sa.Column("section_path", sa.Text(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("table_json", JSONType(), nullable=True),
        sa.Column("char_start", sa.Integer(), nullable=True),
        sa.Column("char_end", sa.Integer(), nullable=True),
        sa.Column("bbox_json", JSONType(), nullable=True),
        sa.Column("docling_ref", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "block_type IN ('heading', 'paragraph', 'list_item', 'table', 'header', 'footer', 'caption', 'other')",
            name=op.f("ck_document_blocks_block_type_valid"),
        ),
        sa.CheckConstraint(
            "block_order >= 0", name=op.f("ck_document_blocks_block_order_non_negative")
        ),
        sa.CheckConstraint(
            "page_number IS NULL OR page_number >= 1",
            name=op.f("ck_document_blocks_page_number_positive"),
        ),
        sa.CheckConstraint(
            "heading_level IS NULL OR (heading_level >= 1 AND heading_level <= 6)",
            name=op.f("ck_document_blocks_heading_level_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_document_blocks_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["document_version_id"],
            ["document_versions.id"],
            name=op.f("fk_document_blocks_document_version_id_document_versions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["page_id"],
            ["document_pages.id"],
            name=op.f("fk_document_blocks_page_id_document_pages"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_blocks")),
    )
    op.create_index(
        op.f("ix_document_blocks_workspace_id"), "document_blocks", ["workspace_id"], unique=False
    )
    op.create_index(
        op.f("ix_document_blocks_document_version_id"),
        "document_blocks",
        ["document_version_id"],
        unique=False,
    )
    op.create_index(
        "ix_document_blocks_workspace_version_order",
        "document_blocks",
        ["workspace_id", "document_version_id", "block_order"],
        unique=False,
    )
    op.create_index(
        "ix_document_blocks_workspace_version_page",
        "document_blocks",
        ["workspace_id", "document_version_id", "page_number"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_document_blocks_workspace_version_page", table_name="document_blocks")
    op.drop_index("ix_document_blocks_workspace_version_order", table_name="document_blocks")
    op.drop_index(op.f("ix_document_blocks_document_version_id"), table_name="document_blocks")
    op.drop_index(op.f("ix_document_blocks_workspace_id"), table_name="document_blocks")
    op.drop_table("document_blocks")

    op.drop_index("ix_document_pages_workspace_version_page", table_name="document_pages")
    op.drop_index(op.f("ix_document_pages_document_version_id"), table_name="document_pages")
    op.drop_index(op.f("ix_document_pages_workspace_id"), table_name="document_pages")
    op.drop_table("document_pages")

    with op.batch_alter_table("document_versions") as batch_op:
        batch_op.drop_index("ix_document_versions_workspace_proc_status")
        batch_op.drop_constraint("processing_attempts_non_negative", type_="check")
        batch_op.drop_constraint("processing_status_valid", type_="check")
        batch_op.drop_column("error_detail_safe")
        batch_op.drop_column("error_code")
        batch_op.drop_column("processing_completed_at")
        batch_op.drop_column("processing_started_at")
        batch_op.drop_column("parse_duration_ms")
        batch_op.drop_column("parse_summary_json")
        batch_op.drop_column("parser_version")
        batch_op.drop_column("parser_name")
        batch_op.drop_column("ocr_engine")
        batch_op.drop_column("ocr_used")
        batch_op.drop_column("page_count")
        batch_op.drop_column("celery_task_id")
        batch_op.drop_column("processing_lease_expires_at")
        batch_op.drop_column("processing_lease_owner")
        batch_op.drop_column("processing_run_id")
        batch_op.drop_column("processing_attempts")
        batch_op.drop_column("processing_status")
