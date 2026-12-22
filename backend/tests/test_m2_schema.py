from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.services.audit import sanitize_audit_metadata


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


def test_m2_settings_defaults():
    s = Settings(_env_file=None)
    assert s.storage_max_upload_bytes == 26_214_400
    assert s.max_page_count == 200
    assert s.ocr_enabled is True
    assert s.ocr_primary_engine == "rapidocr"
    assert s.ocr_fallback_engine == "tesseract"
    assert s.docling_soft_timeout_seconds == 180
    assert s.docling_hard_timeout_seconds == 210
    assert s.parse_max_auto_retries == 2


def test_m2_audit_metadata_allowlist():
    sanitized = sanitize_audit_metadata(
        {
            "processing_status": "completed",
            "page_count": 12,
            "ocr_used": True,
            "ocr_engine": "rapidocr",
            "error_code": "OCR_EMPTY_OUTPUT",
            "attempt_number": 2,
            "parse_duration_ms": 1450,
            "document_text": "SECRET CONTRACT BODY",
            "block_text": "CONFIDENTIAL",
            "password": "nope",
            "storage_secret_key": "nope",
        }
    )
    assert sanitized == {
        "processing_status": "completed",
        "page_count": 12,
        "ocr_used": True,
        "ocr_engine": "rapidocr",
        "error_code": "OCR_EMPTY_OUTPUT",
        "attempt_number": 2,
        "parse_duration_ms": 1450,
    }


def test_m2_migration_upgrade_downgrade_upgrade_on_disposable_db(tmp_path: Path):
    """Test 0001 -> 0002 -> 0001 -> 0002 strictly against a disposable temp SQLite DB."""
    db_file = tmp_path / "m2_migration_test.db"
    db_url = f"sqlite:///{db_file}"
    cfg = _alembic_config(db_url)

    # Start at M1 baseline and insert an existing M1 document/version row
    command.upgrade(cfg, "0001_m1_foundation")
    engine = create_engine(db_url)
    _attach_fk_pragma(engine)

    ws_id, doc_id, ver_id = str(uuid4()), str(uuid4()), str(uuid4())
    now_iso = datetime.now(timezone.utc).isoformat()
    with engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO workspaces (id, name, slug, data_residency_policy, default_llm_provider, created_at, updated_at)
                VALUES (:id, 'M1 Existing WS', 'm1-existing-ws', 'local_only', 'mock', :now, :now)
            """),
            {"id": ws_id, "now": now_iso},
        )
        conn.execute(
            text("""
                INSERT INTO documents (id, workspace_id, title, document_type, status, current_version_id, created_at, updated_at)
                VALUES (:id, :ws, 'Pre-M2 NDA', 'nda', 'active', :ver, :now, :now)
            """),
            {"id": doc_id, "ws": ws_id, "ver": ver_id, "now": now_iso},
        )
        conn.execute(
            text("""
                INSERT INTO document_versions (
                    id, workspace_id, document_id, version_number, original_filename,
                    mime_type, byte_size, storage_key, upload_status, created_at, updated_at
                )
                VALUES (
                    :id, :ws, :doc, 1, 'nda.pdf', 'application/pdf', 1024,
                    :key, 'uploaded', :now, :now
                )
            """),
            {
                "id": ver_id,
                "ws": ws_id,
                "doc": doc_id,
                "key": f"workspaces/{ws_id}/documents/{doc_id}/v1/nda.pdf",
                "now": now_iso,
            },
        )

    # Upgrade to M2 revision specifically (verifies M2 itself excluded document_chunks)
    command.upgrade(cfg, "0002_m2_ingestion_parsing")
    with engine.connect() as conn:
        tables = {
            row[0]
            for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
        }
        assert {"document_pages", "document_blocks"}.issubset(tables)
        assert "document_chunks" not in tables

        # Existing M1 version row survived upgrade with safe defaults
        row = conn.execute(
            text("""
                SELECT processing_status, processing_attempts, ocr_used, parse_summary_json
                FROM document_versions WHERE id = :id
            """),
            {"id": ver_id},
        ).mappings().one()
        assert row["processing_status"] == "uploaded"
        assert row["processing_attempts"] == 0
        assert bool(row["ocr_used"]) is False
        assert row["parse_summary_json"] in ("{}", {})

    # Downgrade cleanly back to M1 (preserves existing M1 row)
    command.downgrade(cfg, "0001_m1_foundation")
    with engine.connect() as conn:
        tables_after_down = {
            row[0]
            for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
        }
        assert "document_pages" not in tables_after_down
        assert "document_blocks" not in tables_after_down
        assert (
            conn.execute(
                text("SELECT COUNT(*) FROM document_versions WHERE id = :id"), {"id": ver_id}
            ).scalar_one()
            == 1
        )

    # Re-upgrade back to M2 revision
    command.upgrade(cfg, "0002_m2_ingestion_parsing")
    engine.dispose()


def test_m2_schema_constraints_enforced(tmp_path: Path):
    db_file = tmp_path / "m2_constraints_test.db"
    db_url = f"sqlite:///{db_file}"
    cfg = _alembic_config(db_url)
    command.upgrade(cfg, "head")

    engine = create_engine(db_url)
    _attach_fk_pragma(engine)

    ws_id, doc_id, ver_id, page_id = str(uuid4()), str(uuid4()), str(uuid4()), str(uuid4())
    now_iso = datetime.now(timezone.utc).isoformat()

    with engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO workspaces (id, name, slug, data_residency_policy, default_llm_provider, created_at, updated_at)
                VALUES (:id, 'Constraint WS', 'constraint-ws', 'local_only', 'mock', :now, :now)
            """),
            {"id": ws_id, "now": now_iso},
        )
        conn.execute(
            text("""
                INSERT INTO documents (id, workspace_id, title, document_type, status, current_version_id, created_at, updated_at)
                VALUES (:id, :ws, 'MSA', 'msa', 'active', :ver, :now, :now)
            """),
            {"id": doc_id, "ws": ws_id, "ver": ver_id, "now": now_iso},
        )
        conn.execute(
            text("""
                INSERT INTO document_versions (
                    id, workspace_id, document_id, version_number, original_filename,
                    mime_type, byte_size, storage_key, upload_status, created_at, updated_at
                )
                VALUES (:id, :ws, :doc, 1, 'msa.pdf', 'application/pdf', 2048, :key, 'uploaded', :now, :now)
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
                VALUES (:id, :ws, :ver, 1, 'Section 1', 9, 0, 0, :now)
            """),
            {"id": page_id, "ws": ws_id, "ver": ver_id, "now": now_iso},
        )

    def _expect_integrity_error(sql: str, params: dict):
        with engine.connect() as conn:
            with pytest.raises(IntegrityError):
                conn.execute(text(sql), params)
                conn.commit()

    # Invalid processing_status
    _expect_integrity_error(
        "UPDATE document_versions SET processing_status = 'bogus' WHERE id = :id",
        {"id": ver_id},
    )
    # Negative processing_attempts
    _expect_integrity_error(
        "UPDATE document_versions SET processing_attempts = -1 WHERE id = :id",
        {"id": ver_id},
    )
    # Duplicate (document_version_id, page_number)
    _expect_integrity_error(
        """
        INSERT INTO document_pages (id, workspace_id, document_version_id, page_number, text_content, char_count, ocr_used, has_images, created_at)
        VALUES (:id, :ws, :ver, 1, 'dup', 3, 0, 0, :now)
        """,
        {"id": str(uuid4()), "ws": ws_id, "ver": ver_id, "now": now_iso},
    )
    # page_number < 1
    _expect_integrity_error(
        """
        INSERT INTO document_pages (id, workspace_id, document_version_id, page_number, text_content, char_count, ocr_used, has_images, created_at)
        VALUES (:id, :ws, :ver, 0, 'bad', 3, 0, 0, :now)
        """,
        {"id": str(uuid4()), "ws": ws_id, "ver": ver_id, "now": now_iso},
    )
    # Invalid block_type
    _expect_integrity_error(
        """
        INSERT INTO document_blocks (id, workspace_id, document_version_id, page_id, page_number, block_order, block_type, text, created_at)
        VALUES (:id, :ws, :ver, :pid, 1, 0, 'invalid_type', 'x', :now)
        """,
        {"id": str(uuid4()), "ws": ws_id, "ver": ver_id, "pid": page_id, "now": now_iso},
    )
    # heading_level outside 1..6
    _expect_integrity_error(
        """
        INSERT INTO document_blocks (id, workspace_id, document_version_id, page_id, page_number, block_order, block_type, heading_level, text, created_at)
        VALUES (:id, :ws, :ver, :pid, 1, 0, 'heading', 7, 'bad level', :now)
        """,
        {"id": str(uuid4()), "ws": ws_id, "ver": ver_id, "pid": page_id, "now": now_iso},
    )
    # Orphan workspace FK on document_blocks
    _expect_integrity_error(
        """
        INSERT INTO document_blocks (id, workspace_id, document_version_id, page_id, page_number, block_order, block_type, text, created_at)
        VALUES (:id, :ws, :ver, :pid, 1, 0, 'paragraph', 'orphan', :now)
        """,
        {"id": str(uuid4()), "ws": str(uuid4()), "ver": ver_id, "pid": page_id, "now": now_iso},
    )

    engine.dispose()
