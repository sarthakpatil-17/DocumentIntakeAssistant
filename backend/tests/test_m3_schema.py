from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import Column, MetaData, Table, create_engine, event, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateTable

from app.core.config import Settings
from app.core.database import VectorType
from app.db.models import EMBEDDING_VECTOR_DIM


def _alembic_config(db_url: str) -> Config:
    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def _attach_fk_pragma(engine) -> None:
    @event.listens_for(engine, "connect")
    def _set_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def test_embedding_dimension_matches_settings_and_pg_ddl():
    s = Settings(_env_file=None)
    assert s.embedding_dimension == EMBEDDING_VECTOR_DIM == 768

    metadata = MetaData()
    tbl = Table("tmp_vec", metadata, Column("embedding", VectorType(EMBEDDING_VECTOR_DIM)))
    ddl = str(CreateTable(tbl).compile(dialect=postgresql.dialect()))
    assert "VECTOR(768)" in ddl


def test_vector_type_rejects_wrong_dimension():
    vt = VectorType(768)
    with pytest.raises(ValueError, match="Expected vector of length 768"):
        vt.process_bind_param([0.1] * 10, dialect=postgresql.dialect())
    assert vt.process_bind_param(None, dialect=postgresql.dialect()) is None
    assert len(vt.process_bind_param([0.0] * 768, dialect=postgresql.dialect())) == 768


def test_m3_migration_upgrade_downgrade_upgrade_on_disposable_db(tmp_path: Path):
    """Test 0002 -> 0003 -> 0002 -> 0003 strictly against a disposable temp SQLite DB."""
    db_file = tmp_path / "m3_migration_test.db"
    db_url = f"sqlite:///{db_file}"
    cfg = _alembic_config(db_url)

    command.upgrade(cfg, "0002_m2_ingestion_parsing")
    engine = create_engine(db_url)
    _attach_fk_pragma(engine)

    ws_id, doc_id, ver_id, page_id, block_id = (str(uuid4()) for _ in range(5))
    now_iso = datetime.now(timezone.utc).isoformat()
    with engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO workspaces (id, name, slug, data_residency_policy, default_llm_provider, created_at, updated_at)
                VALUES (:id, 'M2 Existing WS', 'm2-existing-ws', 'cloud_allowed', 'mock', :now, :now)
            """),
            {"id": ws_id, "now": now_iso},
        )
        conn.execute(
            text("""
                INSERT INTO documents (id, workspace_id, title, document_type, status, current_version_id, created_at, updated_at)
                VALUES (:id, :ws, 'Pre-M3 MSA', 'msa', 'active', :ver, :now, :now)
            """),
            {"id": doc_id, "ws": ws_id, "ver": ver_id, "now": now_iso},
        )
        conn.execute(
            text("""
                INSERT INTO document_versions (
                    id, workspace_id, document_id, version_number, original_filename,
                    mime_type, byte_size, storage_key, upload_status, processing_status,
                    page_count, created_at, updated_at
                )
                VALUES (
                    :id, :ws, :doc, 1, 'msa.pdf', 'application/pdf', 2048,
                    :key, 'uploaded', 'completed', 1, :now, :now
                )
            """),
            {
                "id": ver_id,
                "ws": ws_id,
                "doc": doc_id,
                "key": f"workspaces/{ws_id}/documents/{doc_id}/v1/msa.pdf",
                "now": now_iso,
            },
        )
        conn.execute(
            text("""
                INSERT INTO document_pages (id, workspace_id, document_version_id, page_number, text_content, char_count, ocr_used, has_images, created_at)
                VALUES (:id, :ws, :ver, 1, 'Master Services Agreement', 25, 0, 0, :now)
            """),
            {"id": page_id, "ws": ws_id, "ver": ver_id, "now": now_iso},
        )
        conn.execute(
            text("""
                INSERT INTO document_blocks (id, workspace_id, document_version_id, page_id, page_number, block_order, block_type, text, created_at)
                VALUES (:id, :ws, :ver, :pid, 1, 0, 'paragraph', 'Master Services Agreement', :now)
            """),
            {"id": block_id, "ws": ws_id, "ver": ver_id, "pid": page_id, "now": now_iso},
        )

    # Upgrade to M3 head
    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        tables = {
            row[0]
            for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
        }
        assert "document_chunks" in tables

        # Existing M2 rows survived upgrade intact with safe defaults
        row = conn.execute(
            text("""
                SELECT processing_status, indexing_status, chunk_count, embedding_model, embedding_dim
                FROM document_versions WHERE id = :id
            """),
            {"id": ver_id},
        ).mappings().one()
        assert row["processing_status"] == "completed"
        assert row["indexing_status"] == "not_indexed"
        assert row["chunk_count"] == 0
        assert row["embedding_model"] is None
        assert row["embedding_dim"] is None

        # Insert chunk with nullable embedding (local_only case)
        conn.execute(
            text("""
                INSERT INTO document_chunks (
                    id, workspace_id, document_id, document_version_id, chunk_index,
                    text, token_estimate, page_start, page_end, source_block_ids_json, created_at
                )
                VALUES (:id, :ws, :doc, :ver, 0, 'Master Services Agreement', 6, 1, 1, :blocks, :now)
            """),
            {
                "id": str(uuid4()),
                "ws": ws_id,
                "doc": doc_id,
                "ver": ver_id,
                "blocks": json.dumps([block_id]),
                "now": now_iso,
            },
        )
        conn.commit()

    # Downgrade cleanly back to M2 (preserves M2 rows)
    command.downgrade(cfg, "0002_m2_ingestion_parsing")
    with engine.connect() as conn:
        tables_after_down = {
            row[0]
            for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
        }
        assert "document_chunks" not in tables_after_down
        assert (
            conn.execute(
                text("SELECT COUNT(*) FROM document_blocks WHERE id = :id"), {"id": block_id}
            ).scalar_one()
            == 1
        )

    # Re-upgrade cleanly back to M3 head
    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        tables_after_reup = {
            row[0]
            for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
        }
        assert "document_chunks" in tables_after_reup
    engine.dispose()


def test_m3_schema_constraints_enforced(tmp_path: Path):
    db_file = tmp_path / "m3_constraints_test.db"
    db_url = f"sqlite:///{db_file}"
    cfg = _alembic_config(db_url)
    command.upgrade(cfg, "head")

    engine = create_engine(db_url)
    _attach_fk_pragma(engine)

    ws_id, doc_id, ver_id = str(uuid4()), str(uuid4()), str(uuid4())
    now_iso = datetime.now(timezone.utc).isoformat()
    with engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO workspaces (id, name, slug, data_residency_policy, default_llm_provider, created_at, updated_at)
                VALUES (:id, 'M3 WS', 'm3-ws', 'cloud_allowed', 'mock', :now, :now)
            """),
            {"id": ws_id, "now": now_iso},
        )
        conn.execute(
            text("""
                INSERT INTO documents (id, workspace_id, title, document_type, status, current_version_id, created_at, updated_at)
                VALUES (:id, :ws, 'NDA', 'nda', 'active', :ver, :now, :now)
            """),
            {"id": doc_id, "ws": ws_id, "ver": ver_id, "now": now_iso},
        )
        conn.execute(
            text("""
                INSERT INTO document_versions (
                    id, workspace_id, document_id, version_number, original_filename,
                    mime_type, byte_size, storage_key, upload_status, created_at, updated_at
                )
                VALUES (:id, :ws, :doc, 1, 'nda.pdf', 'application/pdf', 1024, :key, 'uploaded', :now, :now)
            """),
            {
                "id": ver_id,
                "ws": ws_id,
                "doc": doc_id,
                "key": f"workspaces/{ws_id}/documents/{doc_id}/v1/nda.pdf",
                "now": now_iso,
            },
        )
        conn.execute(
            text("""
                INSERT INTO document_chunks (
                    id, workspace_id, document_id, document_version_id, chunk_index,
                    text, token_estimate, page_start, page_end, source_block_ids_json, created_at
                )
                VALUES (:id, :ws, :doc, :ver, 0, 'Initial chunk', 3, 1, 2, '[]', :now)
            """),
            {"id": str(uuid4()), "ws": ws_id, "doc": doc_id, "ver": ver_id, "now": now_iso},
        )

    def _expect_integrity_error(sql: str, params: dict):
        with engine.connect() as conn:
            with pytest.raises(IntegrityError):
                conn.execute(text(sql), params)
                conn.commit()

    # Invalid indexing_status
    _expect_integrity_error(
        "UPDATE document_versions SET indexing_status = 'bogus' WHERE id = :id",
        {"id": ver_id},
    )
    # Negative chunk_count
    _expect_integrity_error(
        "UPDATE document_versions SET chunk_count = -1 WHERE id = :id",
        {"id": ver_id},
    )
    # Non-positive embedding_dim on document_versions
    _expect_integrity_error(
        "UPDATE document_versions SET embedding_dim = 0 WHERE id = :id",
        {"id": ver_id},
    )
    # Duplicate (document_version_id, chunk_index)
    _expect_integrity_error(
        """
        INSERT INTO document_chunks (
            id, workspace_id, document_id, document_version_id, chunk_index,
            text, token_estimate, source_block_ids_json, created_at
        )
        VALUES (:id, :ws, :doc, :ver, 0, 'dup', 1, '[]', :now)
        """,
        {"id": str(uuid4()), "ws": ws_id, "doc": doc_id, "ver": ver_id, "now": now_iso},
    )
    # Negative chunk_index
    _expect_integrity_error(
        """
        INSERT INTO document_chunks (
            id, workspace_id, document_id, document_version_id, chunk_index,
            text, token_estimate, source_block_ids_json, created_at
        )
        VALUES (:id, :ws, :doc, :ver, -1, 'neg', 1, '[]', :now)
        """,
        {"id": str(uuid4()), "ws": ws_id, "doc": doc_id, "ver": ver_id, "now": now_iso},
    )
    # page_end < page_start
    _expect_integrity_error(
        """
        INSERT INTO document_chunks (
            id, workspace_id, document_id, document_version_id, chunk_index,
            text, token_estimate, page_start, page_end, source_block_ids_json, created_at
        )
        VALUES (:id, :ws, :doc, :ver, 1, 'bad range', 2, 5, 2, '[]', :now)
        """,
        {"id": str(uuid4()), "ws": ws_id, "doc": doc_id, "ver": ver_id, "now": now_iso},
    )
    # Non-positive embedding_dim on document_chunks
    _expect_integrity_error(
        """
        INSERT INTO document_chunks (
            id, workspace_id, document_id, document_version_id, chunk_index,
            text, token_estimate, embedding_dim, source_block_ids_json, created_at
        )
        VALUES (:id, :ws, :doc, :ver, 2, 'bad dim', 2, 0, '[]', :now)
        """,
        {"id": str(uuid4()), "ws": ws_id, "doc": doc_id, "ver": ver_id, "now": now_iso},
    )
    # Orphan workspace FK on document_chunks
    _expect_integrity_error(
        """
        INSERT INTO document_chunks (
            id, workspace_id, document_id, document_version_id, chunk_index,
            text, token_estimate, source_block_ids_json, created_at
        )
        VALUES (:id, :ws, :doc, :ver, 3, 'orphan', 1, '[]', :now)
        """,
        {"id": str(uuid4()), "ws": str(uuid4()), "doc": doc_id, "ver": ver_id, "now": now_iso},
    )

    engine.dispose()
