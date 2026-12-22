import json
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_llm_provider, get_storage_service
from app.core.config import clear_settings_cache
from app.core.database import Base, get_db, reset_db_engine_cache
from app.db.models import (
    AuditLog,
    Document,
    DocumentBlock,
    DocumentChunk,
    DocumentPage,
    DocumentStatus,
    DocumentVersion,
    ProcessingStatus,
    Workspace,
    install_sqlite_audit_immutability_triggers,
)
from app.main import create_app
from app.schemas.extraction import (
    LLMEvidenceRef,
    LLMDocumentExtractionOutput,
    LLMExtractedDate,
    LLMExtractedEntity,
    LLMExtractedField,
    LLMExtractedMoney,
    LLMExtractedSectionSummary,
    LLMExtractedTopic,
)
from app.services.document_extraction import (
    MAX_BATCHES_PER_DOCUMENT,
    MAX_CHARS_PER_BATCH,
    _build_batches,
)
from app.schemas.extraction import ExtractionSourceUnit
from app.services.llm_service import GeminiLLMProvider, LLMProvider, MockLLMProvider
from app.services.storage import InMemoryStorageService


class _RecordingExtractionLLM(LLMProvider):
    provider_name = "mock"
    model_name = "recording-ext-v1"

    def __init__(self, handler=None) -> None:
        self.calls: list[tuple[list[ExtractionSourceUnit], str, str]] = []
        self._handler = handler

    def extract(self, user_message: str):
        raise NotImplementedError

    def generate_grounded_answer(self, *, question: str, evidence):
        raise NotImplementedError

    def extract_document_intelligence(
        self,
        *,
        evidence,
        document_title: str,
        document_type_hint: str = "unknown",
    ) -> LLMDocumentExtractionOutput:
        captured = list(evidence)
        self.calls.append((captured, document_title, document_type_hint))
        if self._handler is not None:
            return self._handler(captured, document_title, document_type_hint)
        return MockLLMProvider().extract_document_intelligence(
            evidence=captured,
            document_title=document_title,
            document_type_hint=document_type_hint,
        )


def _hdr(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _register(client: TestClient, email: str, name: str = "User") -> dict:
    res = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "StrongPassword!123",
            "full_name": name,
            "workspace_name": f"{name} WS {uuid4().hex[:5]}",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _seed_parsed_version(
    SessionLocal,
    ws_id: UUID,
    *,
    title: str,
    doc_type: str = "msa",
    mime_type: str = "application/pdf",
    status: str = DocumentStatus.ACTIVE.value,
    processing_status: str = ProcessingStatus.COMPLETED.value,
    chunks: list[tuple[str, int | None, str | None]] | None = None,
    blocks: list[tuple[str, int | None, str | None]] | None = None,
) -> tuple[UUID, UUID]:
    d_id = uuid4()
    v_id = uuid4()
    with SessionLocal() as db:
        db.add(
            Document(
                id=d_id,
                workspace_id=ws_id,
                title=title,
                document_type=doc_type,
                status=status,
                current_version_id=v_id,
            )
        )
        db.add(
            DocumentVersion(
                id=v_id,
                workspace_id=ws_id,
                document_id=d_id,
                version_number=1,
                original_filename="doc.pdf" if mime_type == "application/pdf" else "doc.bin",
                mime_type=mime_type,
                byte_size=2048,
                storage_key=f"workspaces/{ws_id}/documents/{d_id}/v1/doc",
                upload_status="uploaded",
                processing_status=processing_status,
                page_count=1,
            )
        )
        db.flush()

        for idx, (text, page_no, section_path) in enumerate(chunks or []):
            db.add(
                DocumentChunk(
                    id=uuid4(),
                    workspace_id=ws_id,
                    document_id=d_id,
                    document_version_id=v_id,
                    chunk_index=idx,
                    text=text,
                    token_estimate=max(1, len(text) // 4),
                    page_start=page_no,
                    page_end=page_no,
                    section_path=section_path,
                    source_block_ids_json=[str(uuid4())],
                    primary_bbox_json={"x0": 0.1, "y0": 0.2, "x1": 0.85, "y1": 0.4},
                )
            )

        for idx, (text, page_no, section_path) in enumerate(blocks or []):
            p_id = None
            if page_no is not None:
                p_id = uuid4()
                db.add(
                    DocumentPage(
                        id=p_id,
                        workspace_id=ws_id,
                        document_version_id=v_id,
                        page_number=page_no,
                        text_content=text,
                        char_count=len(text),
                    )
                )
                db.flush()
            db.add(
                DocumentBlock(
                    id=uuid4(),
                    workspace_id=ws_id,
                    document_version_id=v_id,
                    page_id=p_id,
                    page_number=page_no,
                    block_order=idx,
                    block_type="paragraph",
                    section_path=section_path,
                    text=text,
                    bbox_json={"x0": 0.05, "y0": 0.1, "x1": 0.9, "y1": 0.25},
                )
            )
        db.commit()
    return d_id, v_id


@pytest.fixture()
def m6_env(tmp_path, monkeypatch):
    db_url = f"sqlite:///{tmp_path / 'm6_ext.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-key-at-least-32-chars-long!!")
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    clear_settings_cache()
    reset_db_engine_cache()

    engine = create_engine(db_url, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _fk(conn, _rec):
        cur = conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    Base.metadata.create_all(engine)
    install_sqlite_audit_immutability_triggers(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    llm = _RecordingExtractionLLM()
    app = create_app()

    def _override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_storage_service] = lambda: InMemoryStorageService()
    app.dependency_overrides[get_llm_provider] = lambda: llm

    with TestClient(app) as client:
        yield {
            "app": app,
            "client": client,
            "session_factory": SessionLocal,
            "llm": llm,
        }

    app.dependency_overrides.clear()
    engine.dispose()
    clear_settings_cache()
    reset_db_engine_cache()


def test_successful_extraction_with_verified_evidence_and_audit_privacy(m6_env):
    client = m6_env["client"]
    SessionLocal = m6_env["session_factory"]

    admin = _register(client, "m6_admin@example.com", "Admin")
    ws_id = UUID(admin["workspaces"][0]["workspace_id"])

    sample_text = (
        "Master Services Agreement between Acme Corp and Beta LLC. "
        "Authorized signer: Jane Doe, VP Legal. "
        "Effective date is 2026-01-15 with annual retainer fee of $50,000 USD. "
        "Confidentiality obligations survive termination for five years."
    )
    doc_id, ver_id = _seed_parsed_version(
        SessionLocal,
        ws_id,
        title="Acme Beta MSA",
        doc_type="msa",
        chunks=[(sample_text, 2, "Section 1 > Overview")],
    )

    def _handler(units, _title, _hint):
        assert units[0].source_id == "C1"
        return LLMDocumentExtractionOutput(
            document_title=LLMExtractedField(
                value="Master Services Agreement",
                evidence=LLMEvidenceRef(source_id="C1", quote="Master Services Agreement"),
            ),
            document_type=LLMExtractedField(
                value="MSA",
                evidence=LLMEvidenceRef(source_id="C1", quote="Master Services Agreement"),
            ),
            organizations=[
                LLMExtractedEntity(
                    name="Acme Corp",
                    entity_type="organization",
                    role_or_context="Party",
                    evidence=LLMEvidenceRef(source_id="C1", quote="between Acme Corp and Beta LLC"),
                ),
                LLMExtractedEntity(
                    name="Ghost Org",  # fabricated quote -> must be dropped
                    entity_type="organization",
                    evidence=LLMEvidenceRef(source_id="C1", quote="completely fabricated quote"),
                ),
            ],
            people=[
                LLMExtractedEntity(
                    name="Jane Doe",
                    entity_type="person",
                    role_or_context="VP Legal",
                    evidence=LLMEvidenceRef(source_id="C1", quote="Jane Doe, VP Legal"),
                ),
                LLMExtractedEntity(
                    name="Wrong Source Person",  # hallucinated source_id -> must be dropped
                    entity_type="person",
                    evidence=LLMEvidenceRef(source_id="C99", quote="Jane Doe"),
                ),
            ],
            dates=[
                LLMExtractedDate(
                    date_text="2026-01-15",
                    normalized_date="2026-01-15",
                    label="Effective Date",
                    evidence=LLMEvidenceRef(source_id="C1", quote="Effective date is 2026-01-15"),
                )
            ],
            monetary_values=[
                LLMExtractedMoney(
                    amount_text="$50,000",
                    currency="USD",
                    context="Annual retainer fee",
                    evidence=LLMEvidenceRef(source_id="C1", quote="annual retainer fee of $50,000 USD"),
                )
            ],
            key_topics=[
                LLMExtractedTopic(
                    term="Confidentiality",
                    category="key_term",
                    evidence=LLMEvidenceRef(source_id="C1", quote="Confidentiality obligations survive"),
                )
            ],
            sections=[
                LLMExtractedSectionSummary(
                    section_title="Overview",
                    summary="Establishes the agreement between Acme Corp and Beta LLC.",
                    evidence=LLMEvidenceRef(source_id="C1", quote="between Acme Corp and Beta LLC"),
                )
            ],
        )

    m6_env["llm"]._handler = _handler
    res = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/extract",
        headers=_hdr(admin["access_token"]),
    )
    assert res.status_code == 200, res.text
    body = res.json()

    assert body["sufficient_content"] is True
    assert body["document_title"]["found"] is True
    assert body["document_title"]["value"] == "Master Services Agreement"
    assert body["document_title"]["evidence"]["page_start"] == 2
    assert body["document_title"]["evidence"]["section_path"] == "Section 1 > Overview"
    assert body["document_title"]["evidence"]["source_block_ids"]
    assert body["document_type"]["value"] == "MSA"

    assert [o["name"] for o in body["organizations"]] == ["Acme Corp"]
    assert [p["name"] for p in body["people"]] == ["Jane Doe"]
    assert body["dates"][0]["normalized_date"] == "2026-01-15"
    assert body["monetary_values"][0]["currency"] == "USD"
    assert body["key_topics"][0]["term"] == "Confidentiality"
    assert body["sections"][0]["section_title"] == "Overview"
    assert body["metadata"]["source_origin"] == "chunks"
    assert body["metadata"]["rejected_evidence_count"] == 2
    assert body["metadata"]["truncated"] is False

    # Audit log records only safe aggregate counts (no names, amounts, or quotes)
    with SessionLocal() as db:
        logs = (
            db.execute(
                select(AuditLog).where(
                    AuditLog.workspace_id == ws_id,
                    AuditLog.action == "document.extraction_executed",
                )
            )
            .scalars()
            .all()
        )
        assert len(logs) == 1
        meta_raw = str(logs[0].metadata_json).lower()
        assert "acme" not in meta_raw
        assert "jane" not in meta_raw
        assert "50,000" not in meta_raw
        assert logs[0].metadata_json["rejected_evidence_count"] == 2
        assert logs[0].metadata_json["entity_count"] == 2


def test_extraction_falls_back_to_blocks_and_handles_missing_and_insufficient_content(m6_env):
    client = m6_env["client"]
    SessionLocal = m6_env["session_factory"]

    user = _register(client, "m6_blocks@example.com", "Blocks")
    ws_id = UUID(user["workspaces"][0]["workspace_id"])

    # Parsed-but-unindexed doc (blocks only, no chunks) with no dates/money
    doc_id, ver_id = _seed_parsed_version(
        SessionLocal,
        ws_id,
        title="Plain Memo",
        doc_type="unknown",
        blocks=[("Internal architecture guidance covering API gateways and caching layers.", None, "Architecture")],
    )
    m6_env["llm"]._handler = lambda *_: LLMDocumentExtractionOutput()

    res = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/extract",
        headers=_hdr(user["access_token"]),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["sufficient_content"] is True
    assert body["metadata"]["source_origin"] == "blocks"
    assert body["document_title"]["found"] is False
    assert body["document_title"]["value"] is None
    assert body["document_type"]["found"] is False
    assert body["organizations"] == []
    assert body["people"] == []
    assert body["dates"] == []
    assert body["monetary_values"] == []

    # Insufficient content skips LLM call completely
    empty_doc, empty_ver = _seed_parsed_version(
        SessionLocal,
        ws_id,
        title="Blank Scan",
        blocks=[("   too short   ", 1, None)],
    )
    calls_before = len(m6_env["llm"].calls)
    res_empty = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{empty_doc}/versions/{empty_ver}/extract",
        headers=_hdr(user["access_token"]),
    )
    assert res_empty.status_code == 200
    assert res_empty.json()["sufficient_content"] is False
    assert len(m6_env["llm"].calls) == calls_before


def test_invalid_gemini_response_returns_502_and_unsupported_or_unready_handled(m6_env):
    client = m6_env["client"]
    SessionLocal = m6_env["session_factory"]

    user = _register(client, "m6_errors@example.com", "Errors")
    ws_id = UUID(user["workspaces"][0]["workspace_id"])
    with SessionLocal() as db:
        ws = db.get(Workspace, ws_id)
        ws.data_residency_policy = "cloud_allowed"
        db.commit()

    # Unsupported format -> 422
    bad_fmt_doc, bad_fmt_ver = _seed_parsed_version(
        SessionLocal,
        ws_id,
        title="Legacy Bin",
        mime_type="application/octet-stream",
        chunks=[("Some binary content description longer than twenty characters.", 1, None)],
    )
    r_fmt = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{bad_fmt_doc}/versions/{bad_fmt_ver}/extract",
        headers=_hdr(user["access_token"]),
    )
    assert r_fmt.status_code == 422
    assert r_fmt.json()["detail"]["code"] == "EXTRACTION_UNSUPPORTED_FORMAT"

    # Unparsed version -> 409
    unready_doc, unready_ver = _seed_parsed_version(
        SessionLocal,
        ws_id,
        title="Queued Doc",
        processing_status=ProcessingStatus.QUEUED.value,
    )
    r_unready = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{unready_doc}/versions/{unready_ver}/extract",
        headers=_hdr(user["access_token"]),
    )
    assert r_unready.status_code == 409
    assert r_unready.json()["detail"]["code"] == "DOCUMENT_NOT_READY"

    # Invalid Gemini JSON response -> 502 LLM_INVALID_RESPONSE
    doc_id, ver_id = _seed_parsed_version(
        SessionLocal,
        ws_id,
        title="Valid PDF",
        chunks=[("This valid contract specifies payment obligations due on 2026-06-30.", 1, "Payment")],
    )

    class _BadJsonModels:
        def generate_content(self, **kwargs):
            return SimpleNamespace(text="{not valid json")

    m6_env["app"].dependency_overrides[get_llm_provider] = lambda: GeminiLLMProvider(
        model="gemini-3.5-flash-lite",
        client=SimpleNamespace(models=_BadJsonModels()),
        sleep_fn=lambda _: None,
    )
    r_bad = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/extract",
        headers=_hdr(user["access_token"]),
    )
    assert r_bad.status_code == 502
    assert r_bad.json()["detail"]["code"] == "LLM_INVALID_RESPONSE"


def test_workspace_isolation_rbac_and_local_only_residency(m6_env, monkeypatch):
    client = m6_env["client"]
    SessionLocal = m6_env["session_factory"]

    admin = _register(client, "m6_iso_admin@example.com", "Admin")
    viewer = _register(client, "m6_iso_viewer@example.com", "Viewer")
    outsider = _register(client, "m6_iso_outsider@example.com", "Outsider")
    ws_id = UUID(admin["workspaces"][0]["workspace_id"])

    add_res = client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        headers=_hdr(admin["access_token"]),
        json={"email": viewer["user"]["email"], "role": "viewer"},
    )
    assert add_res.status_code == 201

    doc_id, ver_id = _seed_parsed_version(
        SessionLocal,
        ws_id,
        title="Tenant A Contract",
        chunks=[("Confidential contract between Tenant A Corp and Vendor X for $10,000 USD.", 1, "Terms")],
    )
    del_doc, del_ver = _seed_parsed_version(
        SessionLocal,
        ws_id,
        title="Deleted Doc",
        status=DocumentStatus.DELETED.value,
        chunks=[("Deleted content that must never be extracted or leaked.", 1, None)],
    )

    # Viewer can extract inside workspace
    r_viewer = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/extract",
        headers=_hdr(viewer["access_token"]),
    )
    assert r_viewer.status_code == 200

    # Outsider gets 404; deleted doc gets 404
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/extract",
            headers=_hdr(outsider["access_token"]),
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/{del_doc}/versions/{del_ver}/extract",
            headers=_hdr(admin["access_token"]),
        ).status_code
        == 404
    )

    # Local-only hard-blocks injected Gemini AND env-driven Gemini without calling API
    with SessionLocal() as db:
        ws = db.get(Workspace, ws_id)
        ws.data_residency_policy = "local_only"
        db.commit()

    called = {"flag": False}

    class _BoomModels:
        def generate_content(self, **kwargs):
            called["flag"] = True
            raise AssertionError("Gemini must never be called on local_only workspace!")

    m6_env["app"].dependency_overrides[get_llm_provider] = lambda: GeminiLLMProvider(
        model="gemini-3.5-flash-lite",
        client=SimpleNamespace(models=_BoomModels()),
    )
    r_blocked = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/extract",
        headers=_hdr(admin["access_token"]),
    )
    assert r_blocked.status_code == 409
    assert r_blocked.json()["detail"]["code"] == "LLM_BLOCKED_LOCAL_ONLY"
    assert called["flag"] is False

    m6_env["app"].dependency_overrides.pop(get_llm_provider, None)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    clear_settings_cache()
    r_env_blocked = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/extract",
        headers=_hdr(admin["access_token"]),
    )
    assert r_env_blocked.status_code == 409
    assert r_env_blocked.json()["detail"]["code"] == "LLM_BLOCKED_LOCAL_ONLY"


def test_long_document_batching_and_deduplication(m6_env):
    # Unit check: > MAX_BATCHES_PER_DOCUMENT keeps opening, closing, and high-signal interior batches
    long_units = [
        ExtractionSourceUnit(
            source_id=f"C{i + 1}",
            text=(
                ("Total contract budget is $250,000 USD due 2026-12-31. " if i in (5, 9) else "Standard background text. ")
                * 120
            ),
            page_start=i + 1,
            page_end=i + 1,
        )
        for i in range(40)
    ]
    batches, truncated = _build_batches(long_units)
    assert truncated is True
    assert len(batches) == MAX_BATCHES_PER_DOCUMENT
    assert all(sum(len(u.text) for u in b) <= MAX_CHARS_PER_BATCH for b in batches)
    # Opening and closing units must be preserved
    assert batches[0][0].source_id == "C1"
    assert batches[-1][-1].source_id == "C40"

    # End-to-end deduplication across multiple batches
    client = m6_env["client"]
    SessionLocal = m6_env["session_factory"]
    user = _register(client, "m6_long@example.com", "Long")
    ws_id = UUID(user["workspaces"][0]["workspace_id"])

    chunks = [
        (f"Acme Corp appears in section {i}. " + ("Details about obligations and terms. " * 250), i + 1, f"Section {i}")
        for i in range(3)
    ]
    doc_id, ver_id = _seed_parsed_version(SessionLocal, ws_id, title="Long Contract", chunks=chunks)

    def _dedup_handler(units, _title, _hint):
        u = units[0]
        return LLMDocumentExtractionOutput(
            organizations=[
                LLMExtractedEntity(
                    name="Acme Corp",
                    entity_type="organization",
                    evidence=LLMEvidenceRef(source_id=u.source_id, quote="Acme Corp appears"),
                )
            ]
        )

    m6_env["llm"]._handler = _dedup_handler
    res = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/extract",
        headers=_hdr(user["access_token"]),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["metadata"]["batches_processed"] >= 2
    assert len(body["organizations"]) == 1  # deduplicated across batches
    assert body["organizations"][0]["name"] == "Acme Corp"
