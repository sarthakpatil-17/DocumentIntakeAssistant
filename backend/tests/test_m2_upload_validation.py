import asyncio
import hashlib
import io
from pathlib import Path
from uuid import UUID, uuid4
import zipfile

from fastapi.testclient import TestClient
from pypdf import PdfWriter
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_parse_task_dispatcher, get_storage_service
from app.core.config import clear_settings_cache
from app.core.database import Base, get_db, reset_db_engine_cache
from app.db.models import AuditLog, Document, install_sqlite_audit_immutability_triggers
from app.main import create_app
from app.services.storage import InMemoryStorageService
from app.services.upload_validation import (
    UploadValidationError,
    read_upload_to_spooled_file,
    sanitize_filename,
    validate_extension_and_mime,
    validate_file_signature_and_structure,
)


TEST_JWT_SECRET = "m2-upload-test-secret-with-more-than-32-characters!!"
PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _make_pdf_bytes(*, page_count: int = 1, password: str | None = None) -> bytes:
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=612, height=792)
    if password:
        writer.encrypt(password)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_docx_bytes(
    *,
    extra_entries: dict[str, bytes] | None = None,
    include_document_xml: bool = True,
    compress_type: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compress_type) as zf:
        zf.writestr(
            "[Content_Types].xml",
            b'<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        )
        if include_document_xml:
            zf.writestr(
                "word/document.xml",
                b'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Agreement</w:t></w:r></w:p></w:body></w:document>',
            )
        if extra_entries:
            for name, content in extra_entries.items():
                zf.writestr(name, content)
    return buf.getvalue()


class _FakeChunkedUpload:
    """Simulates a chunked HTTP upload with NO reliable Content-Length header."""

    def __init__(self, chunks: list[bytes], filename: str = "big.pdf", content_type: str = PDF_MIME):
        self._chunks = list(chunks)
        self.filename = filename
        self.content_type = content_type
        self.reads = 0

    async def read(self, size: int = -1) -> bytes:
        self.reads += 1
        if not self._chunks:
            return b""
        return self._chunks.pop(0)


@pytest.fixture()
def m2_env(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "m2_upload_test.db"
    db_url = f"sqlite:///{db_file}"

    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("JWT_SECRET_KEY", TEST_JWT_SECRET)
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    clear_settings_cache()
    reset_db_engine_cache()

    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    install_sqlite_audit_immutability_triggers(engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    storage = InMemoryStorageService()

    app = create_app()

    def _override_db():
        session = TestingSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_storage_service] = lambda: storage
    app.dependency_overrides[get_parse_task_dispatcher] = lambda: (
        lambda wid, vid, rid: f"task-{rid[:8]}"
    )

    client = TestClient(app)
    yield {
        "client": client,
        "app": app,
        "session_factory": TestingSession,
        "storage": storage,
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


# ---------------------------------------------------------------------------
# Unit Tests: Validation & Chunked Streaming Limit
# ---------------------------------------------------------------------------
def test_sanitize_extension_and_mime_validation():
    assert sanitize_filename("../../etc/contract.pdf") == "contract.pdf"
    assert sanitize_filename("bad\x00name.pdf") == "badname.pdf"
    with pytest.raises(UploadValidationError) as exc:
        sanitize_filename("")
    assert exc.value.status_code == 400

    assert validate_extension_and_mime("a.pdf", PDF_MIME) == (".pdf", PDF_MIME)
    assert validate_extension_and_mime("a.docx", DOCX_MIME) == (".docx", DOCX_MIME)

    with pytest.raises(UploadValidationError) as exc:
        validate_extension_and_mime("macro.docm", "application/vnd.ms-word.document.macroEnabled.12")
    assert exc.value.status_code == 415

    with pytest.raises(UploadValidationError) as exc:
        validate_extension_and_mime("a.pdf", "text/plain")
    assert exc.value.error_code == "MIME_TYPE_MISMATCH"


def test_chunked_upload_enforces_limit_without_content_length():
    # 5 chunks of 400 KB = 2 MB total; cap at 1 MB -> must abort cleanly on chunk 3
    fake = _FakeChunkedUpload([b"A" * 400_000 for _ in range(5)])
    with pytest.raises(UploadValidationError) as exc:
        asyncio.run(read_upload_to_spooled_file(fake, max_bytes=1_000_000, chunk_size=400_000))
    assert exc.value.status_code == 413
    assert exc.value.error_code == "FILE_TOO_LARGE"
    # Stopped reading immediately after exceeding max_bytes (never read chunks 4 or 5!)
    assert fake.reads == 3

    empty = _FakeChunkedUpload([])
    with pytest.raises(UploadValidationError) as exc:
        asyncio.run(read_upload_to_spooled_file(empty, max_bytes=1_000_000))
    assert exc.value.status_code == 400
    assert exc.value.error_code == "EMPTY_FILE"


def test_pdf_signature_encrypted_page_limit_and_corrupt_guards():
    # Spoofed PDF signature
    with pytest.raises(UploadValidationError) as exc:
        validate_file_signature_and_structure(io.BytesIO(b"not a pdf"), extension=".pdf", max_page_count=200)
    assert exc.value.status_code == 415
    assert exc.value.error_code == "INVALID_FILE_SIGNATURE"

    # Corrupt PDF
    with pytest.raises(UploadValidationError) as exc:
        validate_file_signature_and_structure(io.BytesIO(b"%PDF-1.4\ngarbage"), extension=".pdf", max_page_count=200)
    assert exc.value.error_code == "CORRUPT_PDF"

    # Encrypted PDF
    enc = _make_pdf_bytes(page_count=1, password="secret")
    with pytest.raises(UploadValidationError) as exc:
        validate_file_signature_and_structure(io.BytesIO(enc), extension=".pdf", max_page_count=200)
    assert exc.value.error_code == "PASSWORD_PROTECTED_PDF"

    # Over 200 pages
    big_pdf = _make_pdf_bytes(page_count=201)
    with pytest.raises(UploadValidationError) as exc:
        validate_file_signature_and_structure(io.BytesIO(big_pdf), extension=".pdf", max_page_count=200)
    assert exc.value.error_code == "PAGE_LIMIT_EXCEEDED"

    # Valid 2-page PDF
    ok_pdf = _make_pdf_bytes(page_count=2)
    assert validate_file_signature_and_structure(io.BytesIO(ok_pdf), extension=".pdf", max_page_count=200) == 2


def test_docx_macro_zip_bomb_traversal_and_structure_guards():
    # Spoofed DOCX
    with pytest.raises(UploadValidationError) as exc:
        validate_file_signature_and_structure(io.BytesIO(b"plain text"), extension=".docx", max_page_count=200)
    assert exc.value.error_code == "INVALID_FILE_SIGNATURE"

    # Valid ZIP missing word/document.xml
    no_doc = _make_docx_bytes(include_document_xml=False)
    with pytest.raises(UploadValidationError) as exc:
        validate_file_signature_and_structure(io.BytesIO(no_doc), extension=".docx", max_page_count=200)
    assert exc.value.error_code == "INVALID_FILE_SIGNATURE"

    # Macro-enabled part
    macro_docx = _make_docx_bytes(extra_entries={"word/vbaProject.bin": b"macro"})
    with pytest.raises(UploadValidationError) as exc:
        validate_file_signature_and_structure(io.BytesIO(macro_docx), extension=".docx", max_page_count=200)
    assert exc.value.error_code == "DOCX_MACROS_FORBIDDEN"

    # Path traversal entry
    traversal_docx = _make_docx_bytes(extra_entries={"../evil.xml": b"<x/>"})
    with pytest.raises(UploadValidationError) as exc:
        validate_file_signature_and_structure(io.BytesIO(traversal_docx), extension=".docx", max_page_count=200)
    assert exc.value.error_code == "DOCX_SECURITY_VIOLATION"

    # Dangerous external relationship target
    rels_xml = (
        b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        b'<Relationship Id="rId1" Type="x" Target="file:///etc/passwd" TargetMode="External"/>'
        b"</Relationships>"
    )
    bad_rel_docx = _make_docx_bytes(extra_entries={"word/_rels/document.xml.rels": rels_xml})
    with pytest.raises(UploadValidationError) as exc:
        validate_file_signature_and_structure(io.BytesIO(bad_rel_docx), extension=".docx", max_page_count=200)
    assert exc.value.error_code == "DOCX_SECURITY_VIOLATION"

    # High compression-ratio ZIP bomb (>100x for entry >= 1 MB)
    bomb_docx = _make_docx_bytes(extra_entries={"word/media/bomb.xml": b"0" * 2_000_000})
    with pytest.raises(UploadValidationError) as exc:
        validate_file_signature_and_structure(io.BytesIO(bomb_docx), extension=".docx", max_page_count=200)
    assert exc.value.error_code == "DOCX_ZIP_BOMB"


# ---------------------------------------------------------------------------
# API Integration Tests: Upload, Streaming Proxy, Cleanup, RBAC & Isolation
# ---------------------------------------------------------------------------
def test_api_upload_and_streaming_download_pdf_and_docx(m2_env):
    client = m2_env["client"]
    storage = m2_env["storage"]
    SessionLocal = m2_env["session_factory"]

    admin = _register(client, "upadmin@example.com", "Upload Admin")
    viewer = _register(client, "upviewer@example.com", "Upload Viewer")
    outsider = _register(client, "upoutsider@example.com", "Outsider")
    ws_id = admin["workspaces"][0]["workspace_id"]
    other_ws_id = outsider["workspaces"][0]["workspace_id"]

    add = client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        headers=_hdr(admin["access_token"]),
        json={"email": "upviewer@example.com", "role": "viewer"},
    )
    assert add.status_code == 201

    pdf_bytes = _make_pdf_bytes(page_count=3)
    up_pdf = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/upload",
        headers=_hdr(admin["access_token"]),
        data={"title": "Mutual NDA", "document_type": "nda"},
        files={"file": ("mutual_nda.pdf", pdf_bytes, PDF_MIME)},
    )
    assert up_pdf.status_code == 202, up_pdf.text
    body = up_pdf.json()
    assert "upload_url" not in body
    assert "seaweedfs" not in up_pdf.text.lower()
    assert body["version"]["upload_status"] == "uploaded"
    assert body["version"]["processing_status"] == "queued"
    assert body["version"]["page_count"] == 3
    assert body["version"]["sha256_hash"] == hashlib.sha256(pdf_bytes).hexdigest()

    doc_id = body["document"]["id"]
    ver_id = body["version"]["id"]
    key = body["version"]["storage_key"]
    assert key.startswith(f"workspaces/{ws_id}/documents/{doc_id}/")
    assert storage.get_object_metadata(workspace_id=UUID(ws_id), object_key=key)["content_length"] == len(pdf_bytes)

    # Valid DOCX upload
    docx_bytes = _make_docx_bytes()
    up_docx = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/upload",
        headers=_hdr(admin["access_token"]),
        data={"title": "Employment Agreement", "document_type": "employment"},
        files={"file": ("employment.docx", docx_bytes, DOCX_MIME)},
    )
    assert up_docx.status_code == 202, up_docx.text
    assert up_docx.json()["version"]["page_count"] is None

    # Viewer cannot upload (403) but CAN download via authorized streaming proxy (200)
    denied_up = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/upload",
        headers=_hdr(viewer["access_token"]),
        files={"file": ("blocked.pdf", pdf_bytes, PDF_MIME)},
    )
    assert denied_up.status_code == 403

    dl = client.get(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/file",
        headers=_hdr(viewer["access_token"]),
    )
    assert dl.status_code == 200
    assert dl.content == pdf_bytes
    assert dl.headers["content-type"] == PDF_MIME
    assert "attachment" in dl.headers["content-disposition"]
    assert dl.headers["x-content-type-options"] == "nosniff"
    assert dl.headers["cache-control"] == "no-store"

    # Cross-workspace isolation (404)
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/upload",
            headers=_hdr(outsider["access_token"]),
            files={"file": ("sneak.pdf", pdf_bytes, PDF_MIME)},
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/file",
            headers=_hdr(outsider["access_token"]),
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/workspaces/{other_ws_id}/documents/{doc_id}/versions/{ver_id}/file",
            headers=_hdr(outsider["access_token"]),
        ).status_code
        == 404
    )

    # Audit events recorded
    with SessionLocal() as db:
        actions = {
            row.action
            for row in db.execute(select(AuditLog)).scalars().all()
        }
    assert {"document.uploaded", "document.file_downloaded"}.issubset(actions)


def test_api_upload_size_limit_enforcement(m2_env, monkeypatch):
    monkeypatch.setenv("STORAGE_MAX_UPLOAD_BYTES", "200")
    clear_settings_cache()

    client = m2_env["client"]
    admin = _register(client, "limit@example.com", "Limit Admin")
    ws_id = admin["workspaces"][0]["workspace_id"]
    big_pdf = _make_pdf_bytes(page_count=3)
    assert len(big_pdf) > 200

    res = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/upload",
        headers=_hdr(admin["access_token"]),
        files={"file": ("too_big.pdf", big_pdf, PDF_MIME)},
    )
    assert res.status_code == 413
    assert res.json()["detail"]["code"] == "FILE_TOO_LARGE"
    assert len(m2_env["storage"]._objects) == 0


def test_api_storage_failure_and_db_failure_cleanup(m2_env, monkeypatch):
    client = m2_env["client"]
    app = m2_env["app"]
    storage = m2_env["storage"]
    SessionLocal = m2_env["session_factory"]

    admin = _register(client, "failtest@example.com", "Fail Admin")
    ws_id = admin["workspaces"][0]["workspace_id"]
    pdf_bytes = _make_pdf_bytes(page_count=1)

    # 1. Storage failure -> 502 and zero DB Document rows
    class _FailingStorage(InMemoryStorageService):
        def put_object_stream(self, **kwargs):
            raise RuntimeError("SeaweedFS unreachable")

    app.dependency_overrides[get_storage_service] = lambda: _FailingStorage()
    res = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/upload",
        headers=_hdr(admin["access_token"]),
        files={"file": ("doc.pdf", pdf_bytes, PDF_MIME)},
    )
    assert res.status_code == 502
    assert "seaweedfs" not in res.text.lower()
    with SessionLocal() as db:
        assert db.execute(select(Document)).scalars().all() == []

    # 2. DB commit failure after storage upload -> cleanup delete_object leaves 0 orphan blobs
    app.dependency_overrides[get_storage_service] = lambda: storage
    from sqlalchemy.orm import Session as SASession

    original_commit = SASession.commit
    fail_once = {"triggered": False}

    def _flaky_commit(self):
        if not fail_once["triggered"] and any(
            isinstance(obj, Document) for obj in list(self.new) + list(self.identity_map.values())
        ):
            fail_once["triggered"] = True
            raise RuntimeError("Simulated DB commit failure")
        return original_commit(self)

    monkeypatch.setattr(SASession, "commit", _flaky_commit)
    res2 = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/upload",
        headers=_hdr(admin["access_token"]),
        files={"file": ("cleanup.pdf", pdf_bytes, PDF_MIME)},
    )
    assert res2.status_code == 500
    assert fail_once["triggered"] is True
    assert len(storage._objects) == 0
    with SessionLocal() as db:
        assert db.execute(select(Document)).scalars().all() == []
