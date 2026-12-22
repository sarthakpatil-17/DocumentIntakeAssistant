from datetime import timedelta
import io
from pathlib import Path
import threading
import time
from uuid import UUID, uuid4
import zipfile

from fastapi.testclient import TestClient
from pypdf import PdfWriter
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_parse_task_dispatcher, get_storage_service
from app.core.config import Settings, clear_settings_cache
from app.core.database import Base, get_db, reset_db_engine_cache
from app.db.models import (
    AuditLog,
    DocumentBlock,
    DocumentPage,
    DocumentVersion,
    ProcessingStatus,
    install_sqlite_audit_immutability_triggers,
)
from app.main import create_app
from app.services.document_processing import (
    claim_processing_lease,
    compute_backoff_seconds,
    process_document_version,
    utc_now,
)
from app.services.parsing import (
    DocumentParseError,
    FakeDocumentParser,
    NormalizedBBox,
    ParsedBlock,
    ParsedDocument,
    ParsedPage,
)
from app.services.storage import InMemoryStorageService
from app.worker.celery_app import celery_app, parse_document_version_task


TEST_JWT_SECRET = "m2-processing-test-secret-with-more-than-32-chars!!"
PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _make_pdf_bytes(page_count: int = 2) -> bytes:
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_docx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            b'<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        )
        zf.writestr(
            "word/document.xml",
            b'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Agreement</w:t></w:r></w:p></w:body></w:document>',
        )
    return buf.getvalue()


def _sample_parsed_pdf() -> ParsedDocument:
    return ParsedDocument(
        parser_name="docling",
        parser_version="2.159.1",
        page_count=2,
        pages=[
            ParsedPage(
                page_number=1,
                text_content="Master Services Agreement\nPayment due in 30 days.",
                char_count=51,
                width_pt=612.0,
                height_pt=792.0,
            ),
            ParsedPage(
                page_number=2,
                text_content="Fee Schedule\nPhase 1 | $10,000",
                char_count=30,
                width_pt=612.0,
                height_pt=792.0,
            ),
        ],
        blocks=[
            ParsedBlock(
                block_order=0,
                block_type="heading",
                text="Master Services Agreement",
                page_number=1,
                heading_level=1,
                section_path="Master Services Agreement",
                bbox=NormalizedBBox(0.1, 0.05, 0.9, 0.1),
            ),
            ParsedBlock(
                block_order=1,
                block_type="paragraph",
                text="Payment due in 30 days.",
                page_number=1,
                section_path="Master Services Agreement",
                bbox=NormalizedBBox(0.1, 0.12, 0.85, 0.18),
            ),
            ParsedBlock(
                block_order=2,
                block_type="table",
                text="Milestone | Amount\nPhase 1 | $10,000",
                page_number=2,
                section_path="Master Services Agreement",
                table_json={"headers": ["Milestone", "Amount"], "rows": [["Phase 1", "$10,000"]], "row_count": 2, "col_count": 2},
                bbox=NormalizedBBox(0.1, 0.2, 0.9, 0.4),
            ),
        ],
        ocr_used=False,
        ocr_engine=None,
        duration_ms=250,
        summary={"block_count": 3, "heading_count": 1, "paragraph_count": 1, "table_count": 1},
    )


def _sample_parsed_docx() -> ParsedDocument:
    return ParsedDocument(
        parser_name="docling",
        parser_version="2.159.1",
        page_count=None,
        pages=[],
        blocks=[
            ParsedBlock(block_order=0, block_type="heading", text="Mutual NDA", heading_level=1),
            ParsedBlock(block_order=1, block_type="paragraph", text="Confidential information clause."),
        ],
        ocr_used=False,
        duration_ms=110,
        summary={"block_count": 2, "heading_count": 1, "paragraph_count": 1, "table_count": 0},
    )


@pytest.fixture()
def m2_proc_env(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "m2_proc.db"
    db_url = f"sqlite:///{db_file}"

    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("JWT_SECRET_KEY", TEST_JWT_SECRET)
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    clear_settings_cache()
    reset_db_engine_cache()

    engine = create_engine(db_url, connect_args={"check_same_thread": False, "timeout": 10})

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()

    Base.metadata.create_all(engine)
    install_sqlite_audit_immutability_triggers(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    storage = InMemoryStorageService()
    dispatched: list[tuple[str, str, str]] = []

    def _dispatcher(wid: str, vid: str, rid: str) -> str:
        dispatched.append((wid, vid, rid))
        return f"celery-task-{len(dispatched)}"

    app = create_app()

    def _override_db():
        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_storage_service] = lambda: storage
    app.dependency_overrides[get_parse_task_dispatcher] = lambda: _dispatcher

    settings = Settings(_env_file=None, database_url=db_url, jwt_secret_key=TEST_JWT_SECRET)
    client = TestClient(app)
    yield {
        "client": client,
        "session_factory": SessionLocal,
        "storage": storage,
        "dispatched": dispatched,
        "settings": settings,
    }

    app.dependency_overrides.clear()
    engine.dispose()
    reset_db_engine_cache()
    clear_settings_cache()


def _register(client: TestClient, email: str, name: str):
    res = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "StrongPassword123!", "full_name": name},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _hdr(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _upload_pdf(client: TestClient, ws_id: str, token: str, *, title="MSA", doc_type="msa"):
    res = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/upload",
        headers=_hdr(token),
        data={"title": title, "document_type": doc_type},
        files={"file": ("msa.pdf", _make_pdf_bytes(2), PDF_MIME)},
    )
    assert res.status_code == 202, res.text
    return res.json()


# ---------------------------------------------------------------------------
# Celery Configuration Verification
# ---------------------------------------------------------------------------
def test_celery_worker_configuration_and_task_registration():
    assert "documind.documents.parse_version" in celery_app.tasks
    assert "documind.health.ping" in celery_app.tasks
    assert celery_app.conf.worker_prefetch_multiplier == 1
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.task_reject_on_worker_lost is True
    assert celery_app.conf.task_soft_time_limit == 180
    assert celery_app.conf.task_time_limit == 210
    assert parse_document_version_task.max_retries == 2
    assert parse_document_version_task.acks_late is True


# ---------------------------------------------------------------------------
# Lifecycle, Parsed Content API, Filters, RBAC & Workspace Isolation
# ---------------------------------------------------------------------------
def test_pdf_and_docx_full_lifecycle_and_parsed_api(m2_proc_env):
    client = m2_proc_env["client"]
    storage = m2_proc_env["storage"]
    SessionLocal = m2_proc_env["session_factory"]
    dispatched = m2_proc_env["dispatched"]
    settings = m2_proc_env["settings"]

    admin = _register(client, "padmin@example.com", "Proc Admin")
    viewer = _register(client, "pviewer@example.com", "Proc Viewer")
    outsider = _register(client, "pout@example.com", "Outsider")
    ws_id = admin["workspaces"][0]["workspace_id"]

    client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        headers=_hdr(admin["access_token"]),
        json={"email": "pviewer@example.com", "role": "viewer"},
    )

    # Upload PDF -> queued
    up = _upload_pdf(client, ws_id, admin["access_token"])
    doc_id = up["document"]["id"]
    ver_id = up["version"]["id"]
    assert up["version"]["processing_status"] == "queued"
    assert len(dispatched) == 1
    wid_s, vid_s, run_id_s = dispatched[0]

    # /parsed returns 409 Conflict while queued
    not_ready = client.get(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/parsed",
        headers=_hdr(admin["access_token"]),
    )
    assert not_ready.status_code == 409
    assert not_ready.json()["detail"]["code"] == "DOCUMENT_NOT_READY"

    # Worker processes PDF -> completed
    outcome = process_document_version(
        SessionLocal,
        workspace_id=UUID(wid_s),
        document_version_id=UUID(vid_s),
        run_id=UUID(run_id_s),
        worker_owner="worker-1:task-1",
        storage=storage,
        parser=FakeDocumentParser(result=_sample_parsed_pdf()),
        settings=settings,
    )
    assert outcome.status == "completed"
    assert outcome.page_count == 2
    assert outcome.block_count == 3

    # Duplicate redelivery after completion is skipped safely
    dup_outcome = process_document_version(
        SessionLocal,
        workspace_id=UUID(wid_s),
        document_version_id=UUID(vid_s),
        run_id=UUID(run_id_s),
        worker_owner="worker-2:task-dup",
        storage=storage,
        parser=FakeDocumentParser(result=_sample_parsed_pdf()),
        settings=settings,
    )
    assert dup_outcome.status == "skipped"

    # /status returns completed metadata
    st = client.get(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/status",
        headers=_hdr(viewer["access_token"]),
    )
    assert st.status_code == 200
    assert st.json()["processing_status"] == "completed"
    assert st.json()["processing_attempts"] == 1
    assert st.json()["parser_name"] == "docling"
    assert st.json()["parse_duration_ms"] == 250

    # /parsed supports pagination & filtering
    parsed_all = client.get(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/parsed?limit=2&offset=0",
        headers=_hdr(viewer["access_token"]),
    )
    assert parsed_all.status_code == 200
    assert len(parsed_all.json()["pages"]) == 2
    assert parsed_all.json()["total_blocks"] == 3
    assert len(parsed_all.json()["blocks"]) == 2

    parsed_tables = client.get(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/parsed?page=2&block_type=table",
        headers=_hdr(viewer["access_token"]),
    )
    assert parsed_tables.status_code == 200
    assert parsed_tables.json()["total_blocks"] == 1
    assert parsed_tables.json()["blocks"][0]["table_json"]["headers"] == ["Milestone", "Amount"]

    # Document list filter by processing_status & document_type
    lst = client.get(
        f"/api/v1/workspaces/{ws_id}/documents?processing_status=completed&document_type=msa",
        headers=_hdr(viewer["access_token"]),
    )
    assert lst.status_code == 200
    assert lst.json()["total"] == 1

    # Retry on completed returns 409; viewer gets 403; outsider gets 404
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/retry",
            headers=_hdr(admin["access_token"]),
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/retry",
            headers=_hdr(viewer["access_token"]),
        ).status_code
        == 403
    )
    for path in ("status", "parsed"):
        assert (
            client.get(
                f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/{path}",
                headers=_hdr(outsider["access_token"]),
            ).status_code
            == 404
        )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/retry",
            headers=_hdr(outsider["access_token"]),
        ).status_code
        == 404
    )

    # DOCX upload & completion
    up_docx = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/upload",
        headers=_hdr(admin["access_token"]),
        data={"title": "NDA", "document_type": "nda"},
        files={"file": ("nda.docx", _make_docx_bytes(), DOCX_MIME)},
    )
    assert up_docx.status_code == 202
    wid_d, vid_d, rid_d = dispatched[-1]
    docx_outcome = process_document_version(
        SessionLocal,
        workspace_id=UUID(wid_d),
        document_version_id=UUID(vid_d),
        run_id=UUID(rid_d),
        worker_owner="worker-1:docx",
        storage=storage,
        parser=FakeDocumentParser(result=_sample_parsed_docx()),
        settings=settings,
    )
    assert docx_outcome.status == "completed"
    assert docx_outcome.page_count is None
    assert docx_outcome.block_count == 2

    with SessionLocal() as db:
        actions = {row.action for row in db.execute(select(AuditLog)).scalars().all()}
    assert {
        "document.uploaded",
        "document.processing_queued",
        "document.processing_started",
        "document.processing_completed",
    }.issubset(actions)


# ---------------------------------------------------------------------------
# Concurrent Delivery Race Test (Real Threads + Barrier)
# ---------------------------------------------------------------------------
def test_concurrent_duplicate_delivery_allows_only_one_worker(m2_proc_env):
    client = m2_proc_env["client"]
    storage = m2_proc_env["storage"]
    SessionLocal = m2_proc_env["session_factory"]
    dispatched = m2_proc_env["dispatched"]
    settings = m2_proc_env["settings"]

    admin = _register(client, "race@example.com", "Race Admin")
    ws_id = admin["workspaces"][0]["workspace_id"]
    up = _upload_pdf(client, ws_id, admin["access_token"])
    wid_s, vid_s, run_id_s = dispatched[-1]

    class _SlowFakeParser(FakeDocumentParser):
        def parse_path(self, path: Path, *, extension: str) -> ParsedDocument:
            time.sleep(0.15)
            return _sample_parsed_pdf()

    barrier = threading.Barrier(2)
    results: list[str] = []
    lock = threading.Lock()

    def _worker(owner: str):
        barrier.wait(timeout=5)
        outcome = process_document_version(
            SessionLocal,
            workspace_id=UUID(wid_s),
            document_version_id=UUID(vid_s),
            run_id=UUID(run_id_s),
            worker_owner=owner,
            storage=storage,
            parser=_SlowFakeParser(),
            settings=settings,
        )
        with lock:
            results.append(outcome.status)

    t1 = threading.Thread(target=_worker, args=("worker-A:1",))
    t2 = threading.Thread(target=_worker, args=("worker-B:2",))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    # Exactly ONE worker executed; duplicate delivery was safely skipped!
    assert sorted(results) == ["completed", "skipped"]

    with SessionLocal() as db:
        ver = db.get(DocumentVersion, UUID(vid_s))
        assert ver.processing_status == ProcessingStatus.COMPLETED.value
        assert ver.processing_attempts == 1
        assert len(db.execute(select(DocumentPage).where(DocumentPage.document_version_id == UUID(vid_s))).scalars().all()) == 2
        assert len(db.execute(select(DocumentBlock).where(DocumentBlock.document_version_id == UUID(vid_s))).scalars().all()) == 3


# ---------------------------------------------------------------------------
# Permanent vs Transient Failures, Exponential Backoff & Manual Retry
# ---------------------------------------------------------------------------
def test_permanent_vs_transient_failures_retry_limits_and_manual_retry(m2_proc_env):
    assert compute_backoff_seconds(0) == 5
    assert compute_backoff_seconds(1) == 10
    assert compute_backoff_seconds(2) == 20
    assert compute_backoff_seconds(10) == 60

    client = m2_proc_env["client"]
    storage = m2_proc_env["storage"]
    SessionLocal = m2_proc_env["session_factory"]
    dispatched = m2_proc_env["dispatched"]
    settings = m2_proc_env["settings"]

    admin = _register(client, "retry@example.com", "Retry Admin")
    ws_id = admin["workspaces"][0]["workspace_id"]

    # 1. Permanent error -> fails immediately, no auto-retry
    up_perm = _upload_pdf(client, ws_id, admin["access_token"], title="Bad PDF")
    wid_p, vid_p, rid_p = dispatched[-1]
    perm_out = process_document_version(
        SessionLocal,
        workspace_id=UUID(wid_p),
        document_version_id=UUID(vid_p),
        run_id=UUID(rid_p),
        worker_owner="worker-1:p",
        storage=storage,
        parser=FakeDocumentParser(error=DocumentParseError("PASSWORD_PROTECTED_PDF", "Encrypted PDF.", retryable=False)),
        settings=settings,
    )
    assert perm_out.status == "failed"
    assert perm_out.error_code == "PASSWORD_PROTECTED_PDF"

    # Manual retry transitions failed -> queued -> completed
    retry_res = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{up_perm['document']['id']}/versions/{vid_p}/retry",
        headers=_hdr(admin["access_token"]),
    )
    assert retry_res.status_code == 202
    assert retry_res.json()["version"]["processing_status"] == "queued"
    wid_r, vid_r, rid_r = dispatched[-1]
    assert rid_r != rid_p

    recovered = process_document_version(
        SessionLocal,
        workspace_id=UUID(wid_r),
        document_version_id=UUID(vid_r),
        run_id=UUID(rid_r),
        worker_owner="worker-1:r",
        storage=storage,
        parser=FakeDocumentParser(result=_sample_parsed_pdf()),
        settings=settings,
    )
    assert recovered.status == "completed"

    # 2. Transient error -> auto-retries with exponential backoff up to max=2, then fails
    up_tr = _upload_pdf(client, ws_id, admin["access_token"], title="Slow PDF")
    wid_t, vid_t, rid_t = dispatched[-1]
    timeout_parser = FakeDocumentParser(
        error=DocumentParseError("PARSER_TIMEOUT", "Timed out.", retryable=True)
    )

    out0 = process_document_version(
        SessionLocal, workspace_id=UUID(wid_t), document_version_id=UUID(vid_t), run_id=UUID(rid_t),
        worker_owner="worker-1:t0", storage=storage, parser=timeout_parser, settings=settings, auto_retry_index=0,
    )
    assert out0.status == "retry_scheduled"
    assert out0.retry_countdown == 5

    out1 = process_document_version(
        SessionLocal, workspace_id=UUID(wid_t), document_version_id=UUID(vid_t), run_id=UUID(rid_t),
        worker_owner="worker-1:t1", storage=storage, parser=timeout_parser, settings=settings, auto_retry_index=1,
    )
    assert out1.status == "retry_scheduled"
    assert out1.retry_countdown == 10

    out2 = process_document_version(
        SessionLocal, workspace_id=UUID(wid_t), document_version_id=UUID(vid_t), run_id=UUID(rid_t),
        worker_owner="worker-1:t2", storage=storage, parser=timeout_parser, settings=settings, auto_retry_index=2,
    )
    assert out2.status == "failed"
    assert out2.error_code == "PARSER_TIMEOUT"


# ---------------------------------------------------------------------------
# Lease Expiration, Stale Recovery & Zombie Worker Protection
# ---------------------------------------------------------------------------
def test_stale_processing_recovery_and_zombie_worker_blocked(m2_proc_env):
    client = m2_proc_env["client"]
    storage = m2_proc_env["storage"]
    SessionLocal = m2_proc_env["session_factory"]
    dispatched = m2_proc_env["dispatched"]
    settings = m2_proc_env["settings"]

    admin = _register(client, "stale@example.com", "Stale Admin")
    ws_id = admin["workspaces"][0]["workspace_id"]
    up = _upload_pdf(client, ws_id, admin["access_token"])
    doc_id = up["document"]["id"]
    wid_s, vid_s, old_run_s = dispatched[-1]

    # Claim active lease
    with SessionLocal() as db:
        claimed = claim_processing_lease(
            db,
            workspace_id=UUID(wid_s),
            document_version_id=UUID(vid_s),
            run_id=UUID(old_run_s),
            worker_owner="zombie-worker",
            lease_seconds=600,
        )
        assert claimed is not None

    # Fresh processing cannot be retried
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{vid_s}/retry",
            headers=_hdr(admin["access_token"]),
        ).status_code
        == 409
    )

    # Simulate stale processing (> 10 minutes old and expired lease)
    with SessionLocal() as db:
        ver = db.get(DocumentVersion, UUID(vid_s))
        ver.processing_started_at = utc_now() - timedelta(minutes=15)
        ver.processing_lease_expires_at = utc_now() - timedelta(minutes=5)
        db.commit()

    # Manual retry reclaims stale job with a NEW run_id
    retry_res = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{vid_s}/retry",
        headers=_hdr(admin["access_token"]),
    )
    assert retry_res.status_code == 202
    _, _, new_run_s = dispatched[-1]
    assert new_run_s != old_run_s

    # Old zombie worker trying to persist under old_run_s is rejected!
    from app.services.document_processing import _persist_parsed_result_atomically

    with SessionLocal() as db:
        zombie_ok = _persist_parsed_result_atomically(
            db,
            workspace_id=UUID(wid_s),
            document_version_id=UUID(vid_s),
            run_id=UUID(old_run_s),
            worker_owner="zombie-worker",
            parsed=_sample_parsed_pdf(),
        )
    assert zombie_ok is False


# ---------------------------------------------------------------------------
# Transactional Replacement Integrity
# ---------------------------------------------------------------------------
def test_transactional_replace_rolls_back_on_error(m2_proc_env, monkeypatch):
    client = m2_proc_env["client"]
    storage = m2_proc_env["storage"]
    SessionLocal = m2_proc_env["session_factory"]
    dispatched = m2_proc_env["dispatched"]
    settings = m2_proc_env["settings"]

    admin = _register(client, "txrep@example.com", "Tx Admin")
    ws_id = admin["workspaces"][0]["workspace_id"]
    up = _upload_pdf(client, ws_id, admin["access_token"])
    wid_s, vid_s, rid_s = dispatched[-1]

    # Initial successful parse persists 2 pages, 3 blocks
    out1 = process_document_version(
        SessionLocal,
        workspace_id=UUID(wid_s),
        document_version_id=UUID(vid_s),
        run_id=UUID(rid_s),
        worker_owner="worker-1",
        storage=storage,
        parser=FakeDocumentParser(result=_sample_parsed_pdf()),
        settings=settings,
    )
    assert out1.status == "completed"

    # Re-queue manually for re-parse (simulate failed row then retry)
    with SessionLocal() as db:
        ver = db.get(DocumentVersion, UUID(vid_s))
        ver.processing_status = ProcessingStatus.PROCESSING.value
        ver.processing_run_id = UUID(rid_s)
        ver.processing_lease_owner = "worker-2"
        ver.processing_lease_expires_at = utc_now() + timedelta(minutes=10)
        db.commit()

    from app.services.document_processing import _persist_parsed_result_atomically
    from sqlalchemy.orm import Session as SASession

    original_flush = SASession.flush
    boom = {"once": True}

    def _failing_flush(self, *args, **kwargs):
        if boom["once"] and any(isinstance(o, DocumentPage) for o in self.new):
            boom["once"] = False
            raise RuntimeError("Simulated mid-transaction insert error")
        return original_flush(self, *args, **kwargs)

    monkeypatch.setattr(SASession, "flush", _failing_flush)
    with SessionLocal() as db:
        with pytest.raises(RuntimeError, match="mid-transaction"):
            _persist_parsed_result_atomically(
                db,
                workspace_id=UUID(wid_s),
                document_version_id=UUID(vid_s),
                run_id=UUID(rid_s),
                worker_owner="worker-2",
                parsed=_sample_parsed_pdf(),
            )
        db.rollback()

    # Previous 2 pages and 3 blocks remain completely intact (zero partial delete!)
    with SessionLocal() as db:
        assert len(db.execute(select(DocumentPage).where(DocumentPage.document_version_id == UUID(vid_s))).scalars().all()) == 2
        assert len(db.execute(select(DocumentBlock).where(DocumentBlock.document_version_id == UUID(vid_s))).scalars().all()) == 3


def test_soft_time_limit_exceeded_propagates_to_celery_handler(m2_proc_env, tmp_path):
    """Celery SoftTimeLimitExceeded must propagate instead of being swallowed by parser/worker handlers."""
    from celery.exceptions import SoftTimeLimitExceeded
    from app.services.parsing.docling_parser import DoclingDocumentParser

    pdf_path = tmp_path / "sample.pdf"
    pdf_path.write_bytes(_make_pdf_bytes(1))

    # 1. Digital pass timeout must propagate (not become PARSER_INTERNAL_ERROR).
    class _DigitalTimeoutRunner:
        def convert(self, path, *, extension, do_ocr, ocr_engine):
            raise SoftTimeLimitExceeded()

    parser = DoclingDocumentParser(
        settings=Settings(_env_file=None, ocr_enabled=True),
        runner=_DigitalTimeoutRunner(),
    )
    with pytest.raises(SoftTimeLimitExceeded):
        parser.parse_path(pdf_path, extension=".pdf")

    # 2. OCR pass timeout must propagate immediately without triggering secondary fallback.
    calls: list[tuple[bool, str | None]] = []

    class _EmptyDoc:
        pages = {1: type("P", (), {"size": type("S", (), {"width": 612.0, "height": 792.0})()})()}

        def iterate_items(self):
            return []

    class _OcrTimeoutRunner:
        def convert(self, path, *, extension, do_ocr, ocr_engine):
            calls.append((do_ocr, ocr_engine))
            if do_ocr:
                raise SoftTimeLimitExceeded()
            return _EmptyDoc(), "2.159.1"

    parser_ocr = DoclingDocumentParser(
        settings=Settings(
            _env_file=None,
            ocr_enabled=True,
            ocr_primary_engine="rapidocr",
            ocr_fallback_engine="tesseract",
        ),
        runner=_OcrTimeoutRunner(),
    )
    with pytest.raises(SoftTimeLimitExceeded):
        parser_ocr.parse_path(pdf_path, extension=".pdf")
    assert calls == [(False, None), (True, "rapidocr")]

    # 3. process_document_version must let SoftTimeLimitExceeded reach Celery's task handler.
    client = m2_proc_env["client"]
    storage = m2_proc_env["storage"]
    SessionLocal = m2_proc_env["session_factory"]
    dispatched = m2_proc_env["dispatched"]
    settings = m2_proc_env["settings"]

    admin = _register(client, "timeout_admin@example.com", "Timeout Admin")
    ws_id = admin["workspaces"][0]["workspace_id"]
    _upload_pdf(client, ws_id, admin["access_token"])
    wid_s, vid_s, rid_s = dispatched[-1]

    with pytest.raises(SoftTimeLimitExceeded):
        process_document_version(
            SessionLocal,
            workspace_id=UUID(wid_s),
            document_version_id=UUID(vid_s),
            run_id=UUID(rid_s),
            worker_owner="worker-timeout",
            storage=storage,
            parser=FakeDocumentParser(error=SoftTimeLimitExceeded()),
            settings=settings,
        )
