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
    DocumentChunk,
    DocumentStatus,
    DocumentVersion,
    ProcessingStatus,
    Workspace,
    install_sqlite_audit_immutability_triggers,
)
from app.main import create_app
from app.schemas.contract import (
    LLMContractAnalysisOutput,
    LLMContractClause,
    LLMContractDateField,
    LLMContractDeadline,
    LLMContractObligation,
    LLMContractParty,
    LLMContractRisk,
    LLMContractTextField,
)
from app.schemas.extraction import ExtractionSourceUnit, LLMEvidenceRef
from app.services.llm_service import GeminiLLMProvider, LLMProvider, MockLLMProvider
from app.services.storage import InMemoryStorageService


class _RecordingContractLLM(LLMProvider):
    provider_name = "mock"
    model_name = "recording-contract-v1"

    def __init__(self, handler=None) -> None:
        self.calls: list[tuple[list[ExtractionSourceUnit], str, str]] = []
        self._handler = handler

    def extract(self, user_message: str):
        raise NotImplementedError

    def generate_grounded_answer(self, *, question: str, evidence):
        raise NotImplementedError

    def analyze_contract(
        self,
        *,
        evidence,
        document_title: str,
        document_type_hint: str = "unknown",
    ) -> LLMContractAnalysisOutput:
        captured = list(evidence)
        self.calls.append((captured, document_title, document_type_hint))
        if self._handler is not None:
            return self._handler(captured, document_title, document_type_hint)
        return MockLLMProvider().analyze_contract(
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


def _seed_contract(
    SessionLocal,
    ws_id: UUID,
    *,
    title: str,
    doc_type: str = "msa",
    mime_type: str = "application/pdf",
    status: str = DocumentStatus.ACTIVE.value,
    processing_status: str = ProcessingStatus.COMPLETED.value,
    chunks: list[tuple[str, int | None, str | None]] | None = None,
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
                original_filename="contract.pdf",
                mime_type=mime_type,
                byte_size=4096,
                storage_key=f"workspaces/{ws_id}/documents/{d_id}/v1/contract.pdf",
                upload_status="uploaded",
                processing_status=processing_status,
                page_count=max(1, len(chunks or [])),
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
        db.commit()
    return d_id, v_id


@pytest.fixture()
def m62_env(tmp_path, monkeypatch):
    db_url = f"sqlite:///{tmp_path / 'm62_contract.db'}"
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

    llm = _RecordingContractLLM()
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


def test_successful_contract_analysis_risks_evidence_and_audit(m62_env):
    client = m62_env["client"]
    SessionLocal = m62_env["session_factory"]

    admin = _register(client, "m62_admin@example.com", "Admin")
    ws_id = UUID(admin["workspaces"][0]["workspace_id"])

    text = (
        "Master Services Agreement between Acme Corp (Client) and Beta LLC (Vendor). "
        "Effective Date: 2026-01-01. Term expires 2027-01-01 unless automatically renewed. "
        "Client shall pay invoices within 30 days. "
        "Vendor accepts unlimited liability for all claims. "
        "Vendor may terminate for convenience on 60 days written notice."
    )
    doc_id, ver_id = _seed_contract(
        SessionLocal,
        ws_id,
        title="Acme Beta MSA",
        chunks=[(text, 3, "Section 4 > Terms")],
    )

    def _handler(units, _title, _hint):
        assert units[0].source_id == "C1"
        return LLMContractAnalysisOutput(
            contract_type=LLMContractTextField(
                value="Master Services Agreement",
                evidence=LLMEvidenceRef(source_id="C1", quote="Master Services Agreement"),
            ),
            parties=[
                LLMContractParty(
                    name="Acme Corp",
                    role="Client",
                    evidence=LLMEvidenceRef(source_id="C1", quote="Acme Corp (Client)"),
                ),
                LLMContractParty(
                    name="Beta LLC",
                    role="Vendor",
                    evidence=LLMEvidenceRef(source_id="C1", quote="Beta LLC (Vendor)"),
                ),
                LLMContractParty(
                    name="Fabricated Party",
                    role="Guarantor",
                    evidence=LLMEvidenceRef(source_id="C1", quote="does not exist in text"),
                ),
            ],
            effective_date=LLMContractDateField(
                date_text="2026-01-01",
                normalized_date="2026-01-01",
                evidence=LLMEvidenceRef(source_id="C1", quote="Effective Date: 2026-01-01"),
            ),
            expiry_date=LLMContractDateField(
                date_text="2027-01-01",
                normalized_date="2027-01-01",
                evidence=LLMEvidenceRef(source_id="C1", quote="Term expires 2027-01-01"),
            ),
            obligations=[
                LLMContractObligation(
                    party="Acme Corp",
                    obligation="Pay invoices within 30 days",
                    deadline_or_timing="Net 30",
                    evidence=LLMEvidenceRef(source_id="C1", quote="Client shall pay invoices within 30 days"),
                )
            ],
            deadlines=[
                LLMContractDeadline(
                    title="Termination notice period",
                    date_or_timing="60 days written notice",
                    party="Beta LLC",
                    evidence=LLMEvidenceRef(source_id="C1", quote="60 days written notice"),
                )
            ],
            clauses=[
                LLMContractClause(
                    clause_type="payment",
                    title="Payment Terms",
                    summary="Invoices due within 30 days.",
                    evidence=LLMEvidenceRef(source_id="C1", quote="pay invoices within 30 days"),
                ),
                LLMContractClause(
                    clause_type="termination",
                    title="Termination for Convenience",
                    summary="Vendor may terminate with 60 days notice.",
                    notice_period="60 days",
                    evidence=LLMEvidenceRef(source_id="C1", quote="terminate for convenience on 60 days written notice"),
                ),
                LLMContractClause(
                    clause_type="renewal",
                    title="Automatic Renewal",
                    summary="Contract renews automatically unless cancelled.",
                    auto_renewal=True,
                    evidence=LLMEvidenceRef(source_id="C1", quote="automatically renewed"),
                ),
                LLMContractClause(
                    clause_type="liability",
                    title="Unlimited Liability",
                    summary="Vendor carries unlimited liability for all claims.",
                    evidence=LLMEvidenceRef(source_id="C1", quote="unlimited liability for all claims"),
                ),
            ],
            risks=[
                LLMContractRisk(
                    title="Automatic renewal condition",
                    category="automatic_renewal",
                    severity="medium",
                    explanation="Renews automatically unless opted out before expiry.",
                    relevant_clause="Renewal",
                    clause_present=True,
                    evidence=LLMEvidenceRef(source_id="C1", quote="automatically renewed"),
                ),
                LLMContractRisk(
                    title="Unlimited liability exposure",
                    category="unlimited_liability",
                    severity="high",
                    explanation="No cap on Vendor liability for claims.",
                    relevant_clause="Liability",
                    clause_present=True,
                    evidence=LLMEvidenceRef(source_id="C1", quote="unlimited liability for all claims"),
                ),
                LLMContractRisk(
                    title="Hallucinated Risk",
                    category="fake",
                    severity="high",
                    explanation="Bad quote must be rejected.",
                    clause_present=True,
                    evidence=LLMEvidenceRef(source_id="C99", quote="missing"),
                ),
            ],
        )

    m62_env["llm"]._handler = _handler
    res = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/contract-analysis",
        headers=_hdr(admin["access_token"]),
    )
    assert res.status_code == 200, res.text
    body = res.json()

    assert body["sufficient_content"] is True
    assert "does not constitute legal advice" in body["disclaimer"].lower()
    assert body["contract_type"]["status"] == "found"
    assert body["contract_type"]["evidence"]["page_start"] == 3
    assert body["contract_type"]["evidence"]["section_path"] == "Section 4 > Terms"
    assert [p["name"] for p in body["parties"]] == ["Acme Corp", "Beta LLC"]
    assert body["effective_date"]["normalized_date"] == "2026-01-01"
    assert body["expiry_date"]["normalized_date"] == "2027-01-01"
    assert len(body["obligations"]) == 1
    assert len(body["deadlines"]) == 1
    assert body["metadata"]["rejected_evidence_count"] == 2

    # Risks sorted high -> medium -> low; full document analyzed -> missing clauses flagged cleanly
    assert body["risks"][0]["severity"] == "high"
    assert body["risks"][0]["title"] == "Unlimited liability exposure"
    assert body["risks"][0]["clause_present"] is True
    risk_categories = {r["category"] for r in body["risks"]}
    assert "missing_confidentiality" in risk_categories
    assert "missing_dispute_resolution" in risk_categories
    assert "missing_governing_law" in risk_categories

    coverage_map = {c["clause_type"]: c["status"] for c in body["clause_coverage"]}
    assert coverage_map["payment"] == "found"
    assert coverage_map["confidentiality"] == "not_found_in_document"
    assert coverage_map["governing_law"] == "not_found_in_document"

    # Audit log privacy check
    with SessionLocal() as db:
        logs = (
            db.execute(
                select(AuditLog).where(
                    AuditLog.workspace_id == ws_id,
                    AuditLog.action == "document.contract_analyzed",
                )
            )
            .scalars()
            .all()
        )
        assert len(logs) == 1
        meta_raw = str(logs[0].metadata_json).lower()
        assert "acme" not in meta_raw
        assert "unlimited liability" not in meta_raw
        assert logs[0].metadata_json["high_risk_count"] == 1


def test_long_truncated_document_marks_unlocated_instead_of_missing(m62_env):
    client = m62_env["client"]
    SessionLocal = m62_env["session_factory"]

    user = _register(client, "m62_long@example.com", "Long")
    ws_id = UUID(user["workspaces"][0]["workspace_id"])

    # Create > MAX_BATCHES_PER_DOCUMENT batches worth of content
    chunks = [
        (f"Section {i}: Standard commercial terms and operational clauses. " * 260, i + 1, f"Section {i}")
        for i in range(9)
    ]
    doc_id, ver_id = _seed_contract(SessionLocal, ws_id, title="Long MSA", chunks=chunks)

    # Even if LLM attempts to emit a missing-clause risk on a truncated doc, backend must suppress it
    m62_env["llm"]._handler = lambda *_: LLMContractAnalysisOutput(
        risks=[
            LLMContractRisk(
                title="Missing confidentiality",
                category="missing_confidentiality",
                severity="medium",
                explanation="Should be ignored because document is truncated.",
                clause_present=False,
                evidence=None,
            )
        ]
    )

    res = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/contract-analysis",
        headers=_hdr(user["access_token"]),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["metadata"]["truncated"] is True
    assert body["contract_type"]["status"] == "not_located_in_sample"
    assert all(c["status"] == "not_located_in_sample" for c in body["clause_coverage"])
    # Must NOT emit missing-clause risks when document was truncated!
    assert body["risks"] == []


def test_invalid_gemini_unsupported_format_unready_isolation_rbac_and_local_only(m62_env, monkeypatch):
    client = m62_env["client"]
    SessionLocal = m62_env["session_factory"]

    admin = _register(client, "m62_sec_admin@example.com", "Admin")
    viewer = _register(client, "m62_sec_viewer@example.com", "Viewer")
    outsider = _register(client, "m62_sec_outsider@example.com", "Outsider")
    ws_id = UUID(admin["workspaces"][0]["workspace_id"])

    client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        headers=_hdr(admin["access_token"]),
        json={"email": viewer["user"]["email"], "role": "viewer"},
    )
    with SessionLocal() as db:
        ws = db.get(Workspace, ws_id)
        ws.data_residency_policy = "cloud_allowed"
        db.commit()

    doc_id, ver_id = _seed_contract(
        SessionLocal,
        ws_id,
        title="Service Agreement",
        chunks=[("This agreement includes unlimited liability and will automatically renew annually.", 1, "Liability")],
    )
    bad_fmt_doc, bad_fmt_ver = _seed_contract(
        SessionLocal,
        ws_id,
        title="Unsupported",
        mime_type="text/plain",
        chunks=[("Unsupported plain text file longer than twenty characters.", 1, None)],
    )
    unready_doc, unready_ver = _seed_contract(
        SessionLocal,
        ws_id,
        title="Unready",
        processing_status=ProcessingStatus.PROCESSING.value,
    )
    del_doc, del_ver = _seed_contract(
        SessionLocal,
        ws_id,
        title="Deleted",
        status=DocumentStatus.DELETED.value,
        chunks=[("Deleted contract content longer than twenty characters.", 1, None)],
    )

    # Unsupported format -> 422, unready -> 409, outsider -> 404, deleted -> 404
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/{bad_fmt_doc}/versions/{bad_fmt_ver}/contract-analysis",
            headers=_hdr(admin["access_token"]),
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/{unready_doc}/versions/{unready_ver}/contract-analysis",
            headers=_hdr(admin["access_token"]),
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/contract-analysis",
            headers=_hdr(outsider["access_token"]),
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/{del_doc}/versions/{del_ver}/contract-analysis",
            headers=_hdr(admin["access_token"]),
        ).status_code
        == 404
    )

    # Viewer can run contract analysis using mock provider (finds unlimited liability + auto-renew)
    m62_env["app"].dependency_overrides[get_llm_provider] = lambda: MockLLMProvider()
    r_mock = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/contract-analysis",
        headers=_hdr(viewer["access_token"]),
    )
    assert r_mock.status_code == 200
    categories = {r["category"] for r in r_mock.json()["risks"]}
    assert "unlimited_liability" in categories
    assert "automatic_renewal" in categories

    # Invalid Gemini JSON -> 502 LLM_INVALID_RESPONSE
    class _BadJsonModels:
        def generate_content(self, **kwargs):
            return SimpleNamespace(text="not-json")

    m62_env["app"].dependency_overrides[get_llm_provider] = lambda: GeminiLLMProvider(
        model="gemini-3.5-flash-lite",
        client=SimpleNamespace(models=_BadJsonModels()),
        sleep_fn=lambda _: None,
    )
    r_bad = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/contract-analysis",
        headers=_hdr(admin["access_token"]),
    )
    assert r_bad.status_code == 502
    assert r_bad.json()["detail"]["code"] == "LLM_INVALID_RESPONSE"

    # local_only hard-blocks Gemini without calling API
    with SessionLocal() as db:
        ws = db.get(Workspace, ws_id)
        ws.data_residency_policy = "local_only"
        db.commit()

    called = {"flag": False}

    class _BoomModels:
        def generate_content(self, **kwargs):
            called["flag"] = True
            raise AssertionError("Gemini must not be called on local_only workspace!")

    m62_env["app"].dependency_overrides[get_llm_provider] = lambda: GeminiLLMProvider(
        model="gemini-3.5-flash-lite",
        client=SimpleNamespace(models=_BoomModels()),
    )
    r_block = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/contract-analysis",
        headers=_hdr(admin["access_token"]),
    )
    assert r_block.status_code == 409
    assert r_block.json()["detail"]["code"] == "LLM_BLOCKED_LOCAL_ONLY"
    assert called["flag"] is False

    m62_env["app"].dependency_overrides.pop(get_llm_provider, None)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    clear_settings_cache()
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/contract-analysis",
            headers=_hdr(admin["access_token"]),
        ).status_code
        == 409
    )
