import json
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import (
    get_embedding_provider,
    get_llm_provider,
    get_storage_service,
)
from app.core.config import Settings, clear_settings_cache
from app.core.database import Base, get_db, reset_db_engine_cache
from app.db.models import (
    AuditLog,
    Document,
    DocumentBlock,
    DocumentPage,
    DocumentVersion,
    ProcessingStatus,
    Workspace,
    install_sqlite_audit_immutability_triggers,
)
from app.main import create_app
from app.prompts.qa import INSUFFICIENT_EVIDENCE_MESSAGE
from app.schemas.qa import (
    EvidenceItem,
    LLMGeneratedCitation,
    LLMQuestionAnswerOutput,
)
from app.services.document_indexing import index_document_version
from app.services.embeddings import (
    EmbeddingProvider,
    EmbeddingResult,
    GeminiEmbeddingProvider,
    MockEmbeddingProvider,
    validate_and_normalize_vector,
)
from app.services.llm_service import (
    GeminiLLMProvider,
    LLMError,
    LLMProvider,
    MockLLMProvider,
)
from app.services.storage import InMemoryStorageService


class _SemanticBasisProvider(EmbeddingProvider):
    """Deterministic orthogonal vector provider for predictable retrieval ranking."""

    provider_name = "mock"

    def __init__(self, *, model_name: str = "test-emb-v1", dimension: int = 768) -> None:
        self.model_name = model_name
        self.dimension = dimension
        self.query_calls: list[str] = []

    def _encode(self, text: str) -> list[float]:
        lower = text.lower()
        vec = [0.0] * self.dimension
        if "termination" in lower or "notice" in lower:
            vec[0] = 1.0
        if "confidential" in lower or "nda" in lower:
            vec[1] = 1.0
        if "payment" in lower or "invoice" in lower:
            vec[2] = 1.0
        if "governing" in lower or "jurisdiction" in lower:
            vec[4] = 1.0
        if sum(vec) == 0.0:
            vec[3] = 1.0
        return validate_and_normalize_vector(vec, self.dimension)

    def embed_documents(self, texts):
        return EmbeddingResult(
            vectors=[self._encode(t) for t in texts],
            provider=self.provider_name,
            model=self.model_name,
            dimension=self.dimension,
        )

    def embed_query(self, text: str):
        self.query_calls.append(text)
        return EmbeddingResult(
            vectors=[self._encode(text)],
            provider=self.provider_name,
            model=self.model_name,
            dimension=self.dimension,
        )


class _RecordingLLMProvider(LLMProvider):
    """Configurable test double that records exact question and evidence passed."""

    provider_name = "mock"
    model_name = "recording-llm-v1"

    def __init__(self, handler=None) -> None:
        self.calls: list[tuple[str, list[EvidenceItem]]] = []
        self._handler = handler

    def extract(self, user_message: str):
        raise NotImplementedError

    def generate_grounded_answer(self, *, question: str, evidence):
        captured = list(evidence)
        self.calls.append((question, captured))
        if self._handler is not None:
            return self._handler(question, captured)
        return MockLLMProvider().generate_grounded_answer(question=question, evidence=captured)


class _StatusError(Exception):
    def __init__(self, code: int, message: str = "provider error") -> None:
        super().__init__(message)
        self.code = code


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


def _seed_and_index_doc(
    SessionLocal,
    emb_provider: EmbeddingProvider,
    ws_id: UUID,
    *,
    title: str,
    doc_type: str,
    text: str,
    doc_id: UUID | None = None,
    version_number: int = 1,
    make_current: bool = True,
    status: str = "active",
    page_number: int = 1,
    section_path: str = "Section 1",
) -> tuple[UUID, UUID, str]:
    d_id = doc_id or uuid4()
    v_id = uuid4()
    p_id = uuid4()
    b_id = uuid4()
    run_id = uuid4()

    with SessionLocal() as db:
        doc = db.get(Document, d_id)
        if doc is None:
            doc = Document(
                id=d_id,
                workspace_id=ws_id,
                title=title,
                document_type=doc_type,
                status=status,
                current_version_id=v_id if make_current else None,
            )
            db.add(doc)
        elif make_current:
            doc.current_version_id = v_id

        db.add(
            DocumentVersion(
                id=v_id,
                workspace_id=ws_id,
                document_id=d_id,
                version_number=version_number,
                original_filename=f"{doc_type}_v{version_number}.pdf",
                mime_type="application/pdf",
                byte_size=1024,
                storage_key=f"workspaces/{ws_id}/documents/{d_id}/v{version_number}/doc.pdf",
                upload_status="uploaded",
                processing_status=ProcessingStatus.COMPLETED.value,
                indexing_status="queued",
                indexing_run_id=run_id,
                page_count=page_number,
            )
        )
        db.add(
            DocumentPage(
                id=p_id,
                workspace_id=ws_id,
                document_version_id=v_id,
                page_number=page_number,
                text_content=text,
                char_count=len(text),
            )
        )
        db.flush()
        db.add(
            DocumentBlock(
                id=b_id,
                workspace_id=ws_id,
                document_version_id=v_id,
                page_id=p_id,
                page_number=page_number,
                block_order=0,
                block_type="paragraph",
                section_path=section_path,
                text=text,
                char_start=0,
                char_end=len(text),
                bbox_json={"x0": 0.1, "y0": 0.2, "x1": 0.85, "y1": 0.35},
            )
        )
        db.commit()

    outcome = index_document_version(
        SessionLocal,
        workspace_id=ws_id,
        document_version_id=v_id,
        run_id=run_id,
        worker_owner="w-qa-test",
        embedding_provider=emb_provider,
        settings=Settings(_env_file=None, embedding_provider="mock"),
    )
    assert outcome.status == "indexed"
    return d_id, v_id, str(b_id)


@pytest.fixture()
def m4_qa_env(tmp_path, monkeypatch):
    db_file = tmp_path / "m4_qa.db"
    db_url = f"sqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-key-at-least-32-chars-long!!")
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    clear_settings_cache()
    reset_db_engine_cache()

    engine = create_engine(db_url, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _set_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    install_sqlite_audit_immutability_triggers(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    storage = InMemoryStorageService()
    emb_provider = _SemanticBasisProvider()
    llm_provider = _RecordingLLMProvider()

    app = create_app()

    def _override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_storage_service] = lambda: storage
    app.dependency_overrides[get_embedding_provider] = lambda: emb_provider
    app.dependency_overrides[get_llm_provider] = lambda: llm_provider

    with TestClient(app) as client:
        yield {
            "app": app,
            "client": client,
            "session_factory": SessionLocal,
            "emb_provider": emb_provider,
            "llm_provider": llm_provider,
        }

    app.dependency_overrides.clear()
    engine.dispose()
    clear_settings_cache()
    reset_db_engine_cache()


def test_qa_grounded_answer_citations_and_audit(m4_qa_env):
    client = m4_qa_env["client"]
    SessionLocal = m4_qa_env["session_factory"]
    emb_provider = m4_qa_env["emb_provider"]
    llm_provider = m4_qa_env["llm_provider"]

    admin = _register(client, "qa_admin@example.com", "Admin")
    outsider = _register(client, "qa_outsider@example.com", "Outsider")
    ws_id = UUID(admin["workspaces"][0]["workspace_id"])
    other_ws_id = UUID(outsider["workspaces"][0]["workspace_id"])

    # Seed v1 (non-current), v2 (current), deleted doc, unrelated NDA, and other workspace doc
    msa_id, _msa_v1, _ = _seed_and_index_doc(
        SessionLocal,
        emb_provider,
        ws_id,
        title="Acme MSA",
        doc_type="msa",
        text="Legacy termination requires thirty days written notice.",
        version_number=1,
        make_current=False,
        page_number=2,
        section_path="Section 8 > Old Termination",
    )
    _, msa_v2, msa_v2_blk = _seed_and_index_doc(
        SessionLocal,
        emb_provider,
        ws_id,
        doc_id=msa_id,
        title="Acme MSA",
        doc_type="msa",
        text="Either party may terminate upon sixty days written notice.",
        version_number=2,
        make_current=True,
        page_number=5,
        section_path="Section 8 > Termination",
    )
    _seed_and_index_doc(
        SessionLocal,
        emb_provider,
        ws_id,
        title="Deleted MSA",
        doc_type="msa",
        text="Deleted termination notice clause with ten days.",
        status="deleted",
        page_number=1,
        section_path="Section 1",
    )
    _seed_and_index_doc(
        SessionLocal,
        emb_provider,
        ws_id,
        title="Beta NDA",
        doc_type="nda",
        text="Receiving Party shall protect confidential information for five years.",
        page_number=2,
        section_path="Section 2 > Confidentiality",
    )
    _seed_and_index_doc(
        SessionLocal,
        emb_provider,
        other_ws_id,
        title="Other Tenant MSA",
        doc_type="msa",
        text="Secret termination notice clause belonging to another tenant.",
        page_number=1,
        section_path="Section 1",
    )

    res = client.post(
        f"/api/v1/workspaces/{ws_id}/qa",
        headers=_hdr(admin["access_token"]),
        json={"question": "What is the termination notice period?", "top_k": 5, "min_score": 0.5},
    )
    assert res.status_code == 200, res.text
    body = res.json()

    assert body["sufficient_evidence"] is True
    assert "[S1]" in body["answer"]
    assert "sixty days" in body["answer"].lower()
    assert body["llm_provider"] == "mock"
    assert body["embedding_model"] == "test-emb-v1"
    assert body["embedding_dim"] == 768
    assert "does not constitute legal advice" in body["disclaimer"].lower()

    # Verify only the current, non-deleted, in-workspace chunk was sent to the LLM
    assert len(llm_provider.calls) == 1
    sent_question, sent_evidence = llm_provider.calls[0]
    assert sent_question == "What is the termination notice period?"
    assert len(sent_evidence) == 1
    assert sent_evidence[0].document_version_id == msa_v2
    assert "legacy" not in sent_evidence[0].text.lower()
    assert "deleted" not in sent_evidence[0].text.lower()
    assert "another tenant" not in sent_evidence[0].text.lower()

    # Verify citation/source mapping
    assert len(body["sources"]) == 1
    assert len(body["citations"]) == 1
    cit = body["citations"][0]
    src = body["sources"][0]
    assert cit["citation_id"] == "S1"
    assert cit["chunk_id"] == src["chunk_id"]
    assert cit["document_id"] == str(msa_id)
    assert cit["document_title"] == "Acme MSA"
    assert cit["document_type"] == "msa"
    assert cit["document_version_id"] == str(msa_v2)
    assert cit["version_number"] == 2
    assert cit["page_start"] == 5 and cit["page_end"] == 5
    assert cit["section_path"] == "Section 8 > Termination"
    assert cit["source_block_ids"] == [msa_v2_blk]
    assert cit["bbox_json"] == {"x0": 0.1, "y0": 0.2, "x1": 0.85, "y1": 0.35}
    assert cit["quote"] is not None

    # Audit trail must never store question, answer, or document contents
    with SessionLocal() as db:
        qa_logs = (
            db.execute(
                select(AuditLog).where(
                    AuditLog.workspace_id == ws_id,
                    AuditLog.action == "document.qa_answered",
                )
            )
            .scalars()
            .all()
        )
        assert len(qa_logs) == 1
        meta = qa_logs[0].metadata_json
        assert meta["sufficient_evidence"] is True
        assert meta["citation_count"] == 1
        assert meta["result_count"] == 1
        assert meta["llm_provider"] == "mock"
        serialized = json.dumps(meta).lower()
        assert "termination" not in serialized
        assert "sixty days" not in serialized


def test_qa_insufficient_evidence_and_citation_validation(m4_qa_env):
    client = m4_qa_env["client"]
    SessionLocal = m4_qa_env["session_factory"]
    emb_provider = m4_qa_env["emb_provider"]
    llm_provider = m4_qa_env["llm_provider"]

    user = _register(client, "qa_insuff@example.com", "Insuff")
    ws_id = UUID(user["workspaces"][0]["workspace_id"])

    # 1. No indexed chunks match -> insufficient evidence WITHOUT calling LLM
    res_empty = client.post(
        f"/api/v1/workspaces/{ws_id}/qa",
        headers=_hdr(user["access_token"]),
        json={"question": "What is the governing law?"},
    )
    assert res_empty.status_code == 200
    body_empty = res_empty.json()
    assert body_empty["sufficient_evidence"] is False
    assert body_empty["citations"] == []
    assert body_empty["sources"] == []
    assert body_empty["answer"] == INSUFFICIENT_EVIDENCE_MESSAGE
    assert len(llm_provider.calls) == 0

    # Seed one chunk about payment terms
    _seed_and_index_doc(
        SessionLocal,
        emb_provider,
        ws_id,
        title="Supply Agreement",
        doc_type="generic_contract",
        text="Payment of each invoice is due within thirty days of receipt.",
        page_number=3,
        section_path="Section 4 > Payment",
    )

    # 2. Chunks retrieved, but MockLLMProvider finds no matching terms -> abstains
    res_abstain = client.post(
        f"/api/v1/workspaces/{ws_id}/qa",
        headers=_hdr(user["access_token"]),
        json={"question": "Is arbitration mandatory in Singapore?"},
    )
    assert res_abstain.status_code == 200
    assert res_abstain.json()["sufficient_evidence"] is False
    assert res_abstain.json()["citations"] == []
    assert res_abstain.json()["answer"] == INSUFFICIENT_EVIDENCE_MESSAGE

    # 3. LLM claims sufficient_evidence=True but cites only nonexistent S99 -> fail closed
    m4_qa_env["app"].dependency_overrides[get_llm_provider] = lambda: _RecordingLLMProvider(
        handler=lambda _q, _ev: LLMQuestionAnswerOutput(
            answer="Payment is due in 90 days [S99].",
            sufficient_evidence=True,
            citations=[LLMGeneratedCitation(source_id="S99", claim="90 days", quote="90 days")],
        )
    )
    res_hallucinated = client.post(
        f"/api/v1/workspaces/{ws_id}/qa",
        headers=_hdr(user["access_token"]),
        json={"question": "What are the payment terms?"},
    )
    assert res_hallucinated.status_code == 200
    body_hal = res_hallucinated.json()
    assert body_hal["sufficient_evidence"] is False
    assert body_hal["citations"] == []
    assert body_hal["answer"] == INSUFFICIENT_EVIDENCE_MESSAGE

    # 4. Mixed citations (valid S1 duplicate + invalid S99) + fabricated quote:
    #    drops S99, deduplicates S1, strips fabricated quote
    m4_qa_env["app"].dependency_overrides[get_llm_provider] = lambda: _RecordingLLMProvider(
        handler=lambda _q, _ev: LLMQuestionAnswerOutput(
            answer="Invoices are due within thirty days [S1].",
            sufficient_evidence=True,
            citations=[
                LLMGeneratedCitation(
                    source_id="s1",
                    claim="Invoices are due within 30 days.",
                    quote="completely fabricated quote not in text",
                ),
                LLMGeneratedCitation(
                    source_id="S1",
                    claim="Duplicate citation.",
                    quote="due within thirty days of receipt",
                ),
                LLMGeneratedCitation(
                    source_id="S99",
                    claim="Hallucinated source.",
                    quote="nonexistent",
                ),
            ],
        )
    )
    res_filtered = client.post(
        f"/api/v1/workspaces/{ws_id}/qa",
        headers=_hdr(user["access_token"]),
        json={"question": "What are the payment terms?"},
    )
    assert res_filtered.status_code == 200
    body_filt = res_filtered.json()
    assert body_filt["sufficient_evidence"] is True
    assert len(body_filt["citations"]) == 1
    assert body_filt["citations"][0]["citation_id"] == "S1"
    assert body_filt["citations"][0]["quote"] is None


def test_qa_rbac_and_workspace_isolation(m4_qa_env):
    client = m4_qa_env["client"]
    SessionLocal = m4_qa_env["session_factory"]
    emb_provider = m4_qa_env["emb_provider"]

    admin = _register(client, "rbac_admin@example.com", "Admin")
    reviewer = _register(client, "rbac_reviewer@example.com", "Reviewer")
    analyst = _register(client, "rbac_analyst@example.com", "Analyst")
    viewer = _register(client, "rbac_viewer@example.com", "Viewer")
    outsider = _register(client, "rbac_outsider@example.com", "Outsider")
    ws_id = UUID(admin["workspaces"][0]["workspace_id"])

    for member, role in [(reviewer, "reviewer"), (analyst, "analyst"), (viewer, "viewer")]:
        r = client.post(
            f"/api/v1/workspaces/{ws_id}/members",
            headers=_hdr(admin["access_token"]),
            json={"email": member["user"]["email"], "role": role},
        )
        assert r.status_code == 201

    _seed_and_index_doc(
        SessionLocal,
        emb_provider,
        ws_id,
        title="NDA Agreement",
        doc_type="nda",
        text="Confidential information must not be disclosed to third parties.",
    )

    # All 4 authorized roles can query QA
    for member in (admin, reviewer, analyst, viewer):
        r = client.post(
            f"/api/v1/workspaces/{ws_id}/qa",
            headers=_hdr(member["access_token"]),
            json={"question": "How must confidential information be handled?"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["sufficient_evidence"] is True

    # Unauthenticated -> 401
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/qa",
            json={"question": "confidential information?"},
        ).status_code
        == 401
    )

    # Outsider (other workspace) -> 404
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/qa",
            headers=_hdr(outsider["access_token"]),
            json={"question": "confidential information?"},
        ).status_code
        == 404
    )

    # Removed member -> 404
    rm = client.delete(
        f"/api/v1/workspaces/{ws_id}/members/{viewer['user']['id']}",
        headers=_hdr(admin["access_token"]),
    )
    assert rm.status_code == 204
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/qa",
            headers=_hdr(viewer["access_token"]),
            json={"question": "confidential information?"},
        ).status_code
        == 404
    )


def test_qa_local_only_blocks_cloud_llm_and_embeddings_without_fallback(m4_qa_env, monkeypatch):
    client = m4_qa_env["client"]
    SessionLocal = m4_qa_env["session_factory"]
    emb_provider = m4_qa_env["emb_provider"]

    user = _register(client, "qa_local@example.com", "Local")
    ws_id = UUID(user["workspaces"][0]["workspace_id"])
    with SessionLocal() as db:
        ws = db.get(Workspace, ws_id)
        ws.data_residency_policy = "local_only"
        db.commit()

    _seed_and_index_doc(
        SessionLocal,
        emb_provider,
        ws_id,
        title="Local Only NDA",
        doc_type="nda",
        text="Confidential data must remain strictly on premises.",
    )

    llm_called = {"flag": False}

    class _BoomLLMModels:
        def generate_content(self, **kwargs):
            llm_called["flag"] = True
            raise AssertionError("Gemini LLM must never be called on local_only workspace!")

    # 1. Injected GeminiLLMProvider is hard-blocked BEFORE embedding or LLM calls
    m4_qa_env["app"].dependency_overrides[get_llm_provider] = lambda: GeminiLLMProvider(
        model="gemini-2.5-flash",
        client=SimpleNamespace(models=_BoomLLMModels()),
    )
    res_llm = client.post(
        f"/api/v1/workspaces/{ws_id}/qa",
        headers=_hdr(user["access_token"]),
        json={"question": "Where must confidential data remain?"},
    )
    assert res_llm.status_code == 409
    assert res_llm.json()["detail"]["code"] == "LLM_BLOCKED_LOCAL_ONLY"
    assert llm_called["flag"] is False
    assert emb_provider.query_calls == []

    # 2. Config-driven LLM_PROVIDER=gemini (even without GEMINI_API_KEY) returns 409 on local_only
    m4_qa_env["app"].dependency_overrides.pop(get_llm_provider, None)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    clear_settings_cache()
    res_env_local = client.post(
        f"/api/v1/workspaces/{ws_id}/qa",
        headers=_hdr(user["access_token"]),
        json={"question": "Where must confidential data remain?"},
    )
    assert res_env_local.status_code == 409
    assert res_env_local.json()["detail"]["code"] == "LLM_BLOCKED_LOCAL_ONLY"

    # 3. Cloud-allowed workspace with LLM_PROVIDER=gemini and missing key returns 503 (no silent fallback)
    with SessionLocal() as db:
        ws = db.get(Workspace, ws_id)
        ws.data_residency_policy = "cloud_allowed"
        db.commit()
    res_missing_key = client.post(
        f"/api/v1/workspaces/{ws_id}/qa",
        headers=_hdr(user["access_token"]),
        json={"question": "Where must confidential data remain?"},
    )
    assert res_missing_key.status_code == 503
    assert res_missing_key.json()["detail"]["code"] == "LLM_NOT_CONFIGURED"

    # 4. Restore local_only + mock LLM + Gemini embedding -> 409 EMBEDDING_BLOCKED_LOCAL_ONLY
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    clear_settings_cache()
    with SessionLocal() as db:
        ws = db.get(Workspace, ws_id)
        ws.data_residency_policy = "local_only"
        db.commit()
    m4_qa_env["app"].dependency_overrides[get_llm_provider] = lambda: MockLLMProvider()

    emb_called = {"flag": False}

    class _BoomEmbModels:
        def embed_content(self, **kwargs):
            emb_called["flag"] = True
            raise AssertionError("Gemini embedding must never be called on local_only workspace!")

    m4_qa_env["app"].dependency_overrides[get_embedding_provider] = lambda: GeminiEmbeddingProvider(
        Settings(_env_file=None, embedding_provider="gemini", gemini_api_key="dummy"),
        client=SimpleNamespace(models=_BoomEmbModels()),
    )
    res_emb = client.post(
        f"/api/v1/workspaces/{ws_id}/qa",
        headers=_hdr(user["access_token"]),
        json={"question": "Where must confidential data remain?"},
    )
    assert res_emb.status_code == 409
    assert res_emb.json()["detail"]["code"] == "EMBEDDING_BLOCKED_LOCAL_ONLY"
    assert emb_called["flag"] is False


def test_qa_gemini_provider_prompt_and_failure_handling(m4_qa_env):
    client = m4_qa_env["client"]
    SessionLocal = m4_qa_env["session_factory"]
    emb_provider = m4_qa_env["emb_provider"]

    user = _register(client, "qa_gemini@example.com", "GeminiUser")
    ws_id = UUID(user["workspaces"][0]["workspace_id"])
    with SessionLocal() as db:
        ws = db.get(Workspace, ws_id)
        ws.data_residency_policy = "cloud_allowed"
        ws.default_llm_provider = "gemini"
        db.commit()

    doc_id, ver_id, _ = _seed_and_index_doc(
        SessionLocal,
        emb_provider,
        ws_id,
        title="Master Services Agreement",
        doc_type="msa",
        text="Either party may terminate for convenience upon forty-five days written notice.",
        page_number=7,
        section_path="Section 12 > Termination",
    )

    # 1. Successful Gemini structured JSON response + prompt verification
    captured_kwargs = {}

    class _OkModels:
        def generate_content(self, **kwargs):
            captured_kwargs.update(kwargs)
            payload = {
                "answer": "Either party may terminate for convenience upon forty-five days written notice [S1].",
                "sufficient_evidence": True,
                "citations": [
                    {
                        "source_id": "S1",
                        "claim": "45 days notice for termination for convenience",
                        "quote": "forty-five days written notice",
                    }
                ],
            }
            return SimpleNamespace(text=json.dumps(payload))

    m4_qa_env["app"].dependency_overrides[get_llm_provider] = lambda: GeminiLLMProvider(
        model="gemini-2.5-flash",
        client=SimpleNamespace(models=_OkModels()),
    )
    res_ok = client.post(
        f"/api/v1/workspaces/{ws_id}/qa",
        headers=_hdr(user["access_token"]),
        json={"question": "What is the termination notice for convenience?"},
    )
    assert res_ok.status_code == 200, res_ok.text
    body_ok = res_ok.json()
    assert body_ok["sufficient_evidence"] is True
    assert body_ok["llm_provider"] == "gemini"
    assert body_ok["llm_model"] == "gemini-2.5-flash"
    assert body_ok["citations"][0]["document_id"] == str(doc_id)
    assert body_ok["citations"][0]["document_version_id"] == str(ver_id)
    assert body_ok["citations"][0]["page_start"] == 7
    assert body_ok["citations"][0]["quote"] == "forty-five days written notice"
    assert captured_kwargs["config"].temperature == 0
    assert "Master Services Agreement (v1)" in captured_kwargs["contents"]
    assert "Section 12 > Termination" in captured_kwargs["contents"]

    # 2. Failure cases: auth 401 -> 503, transient 503/Timeout -> 503, invalid 400 -> 502,
    #    empty text -> 502, malformed JSON -> 502, unexpected RuntimeError -> 502
    failure_cases = [
        (_StatusError(401, "bad key secret-xyz"), 503, "LLM_AUTH_ERROR"),
        (_StatusError(503, "overloaded"), 503, "LLM_TRANSIENT_FAILURE"),
        (TimeoutError("timed out"), 503, "LLM_TRANSIENT_FAILURE"),
        (_StatusError(400, "invalid prompt"), 502, "LLM_REQUEST_INVALID"),
        (RuntimeError("internal secret-leak"), 502, "LLM_API_ERROR"),
    ]
    for exc, expected_status, expected_code in failure_cases:

        class _ErrModels:
            def __init__(self, e):
                self._e = e

            def generate_content(self, **kwargs):
                raise self._e

        m4_qa_env["app"].dependency_overrides[get_llm_provider] = lambda e=exc: GeminiLLMProvider(
            model="gemini-2.5-flash",
            client=SimpleNamespace(models=_ErrModels(e)),
            sleep_fn=lambda _: None,
        )
        r = client.post(
            f"/api/v1/workspaces/{ws_id}/qa",
            headers=_hdr(user["access_token"]),
            json={"question": "What is the termination notice?"},
        )
        assert r.status_code == expected_status, (exc, r.text)
        assert r.json()["detail"]["code"] == expected_code
        assert "secret-xyz" not in r.text
        assert "secret-leak" not in r.text

    for bad_text in ("", "{not-json"):

        class _BadResponseModels:
            def __init__(self, txt):
                self._txt = txt

            def generate_content(self, **kwargs):
                return SimpleNamespace(text=self._txt)

        m4_qa_env["app"].dependency_overrides[get_llm_provider] = lambda t=bad_text: GeminiLLMProvider(
            model="gemini-2.5-flash",
            client=SimpleNamespace(models=_BadResponseModels(t)),
        )
        r = client.post(
            f"/api/v1/workspaces/{ws_id}/qa",
            headers=_hdr(user["access_token"]),
            json={"question": "What is the termination notice?"},
        )
        assert r.status_code == 502
        assert r.json()["detail"]["code"] == "LLM_INVALID_RESPONSE"

    # 3. Input validation: blank question -> 400; invalid top_k/min_score -> 422
    m4_qa_env["app"].dependency_overrides[get_llm_provider] = lambda: MockLLMProvider()
    m4_qa_env["app"].dependency_overrides[get_embedding_provider] = lambda: MockEmbeddingProvider()
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/qa",
            headers=_hdr(user["access_token"]),
            json={"question": "   "},
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/qa",
            headers=_hdr(user["access_token"]),
            json={"question": "valid?", "top_k": 50},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/qa",
            headers=_hdr(user["access_token"]),
            json={"question": "valid?", "min_score": 1.2},
        ).status_code
        == 422
    )


def test_qa_service_direct_unexpected_provider_error(m4_qa_env):
    """Ensure non-LLMError exceptions from custom providers are sanitized into LLMError."""
    client = m4_qa_env["client"]
    SessionLocal = m4_qa_env["session_factory"]
    emb_provider = m4_qa_env["emb_provider"]

    user = _register(client, "qa_custom_err@example.com", "CustomErr")
    ws_id = UUID(user["workspaces"][0]["workspace_id"])
    _seed_and_index_doc(
        SessionLocal,
        emb_provider,
        ws_id,
        title="NDA",
        doc_type="nda",
        text="Confidential terms apply for three years.",
    )

    class _ExplodingProvider(LLMProvider):
        provider_name = "mock"
        model_name = "boom-v1"

        def extract(self, user_message: str):
            raise NotImplementedError

        def generate_grounded_answer(self, *, question: str, evidence):
            raise RuntimeError("sensitive internal stack details")

    m4_qa_env["app"].dependency_overrides[get_llm_provider] = lambda: _ExplodingProvider()
    r = client.post(
        f"/api/v1/workspaces/{ws_id}/qa",
        headers=_hdr(user["access_token"]),
        json={"question": "How long do confidential terms apply?"},
    )
    assert r.status_code == 502
    assert r.json()["detail"]["code"] == "LLM_API_ERROR"
    assert "sensitive internal" not in r.text


def test_gemini_llm_provider_unit_returns_insufficient_without_calling_client():
    called = {"flag": False}

    class _NeverModels:
        def generate_content(self, **kwargs):
            called["flag"] = True
            raise AssertionError("Should not call Gemini with empty evidence.")

    provider = GeminiLLMProvider(
        model="gemini-2.5-flash",
        client=SimpleNamespace(models=_NeverModels()),
    )
    out = provider.generate_grounded_answer(question="Anything?", evidence=[])
    assert out.sufficient_evidence is False
    assert out.citations == []
    assert out.answer == INSUFFICIENT_EVIDENCE_MESSAGE
    assert called["flag"] is False
