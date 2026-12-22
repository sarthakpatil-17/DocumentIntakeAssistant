import json
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_embedding_provider, get_llm_provider, get_storage_service
from app.core.config import Settings, clear_settings_cache
from app.core.database import Base, get_db, reset_db_engine_cache
from app.db.models import (
    Document,
    DocumentBlock,
    DocumentChunk,
    DocumentPage,
    DocumentVersion,
    ProcessingStatus,
    Workspace,
    install_sqlite_audit_immutability_triggers,
)
from app.main import create_app
from app.prompts.qa import INSUFFICIENT_EVIDENCE_MESSAGE
from app.services.chunking import DEFAULT_HARD_MAX_CHARS, build_chunks_from_blocks
from app.services.document_indexing import build_embedding_input, index_document_version
from app.services.embeddings import (
    EmbeddingProvider,
    EmbeddingResult,
    GeminiEmbeddingProvider,
    _extract_retry_delay_seconds,
    validate_and_normalize_vector,
)
from app.services.llm_service import GeminiLLMProvider, LLMError
from app.services.storage import InMemoryStorageService


class _LegalTopicBasisProvider(EmbeddingProvider):
    """Deterministic basis embedding provider that records exact texts embedded."""

    provider_name = "mock"

    def __init__(self, *, dimension: int = 768) -> None:
        self.model_name = "legal-basis-v1"
        self.dimension = dimension
        self.embedded_doc_texts: list[str] = []

    def _encode(self, text: str) -> list[float]:
        lower = text.lower()
        vec = [0.0] * self.dimension
        if "termination" in lower or "notice" in lower:
            vec[0] = 1.0
        if "payment" in lower or "invoice" in lower or "fees" in lower or "survive" in lower:
            vec[1] = 1.0
        if "liability" in lower or "indemnif" in lower or "cap" in lower:
            vec[2] = 1.0
        if "confidential" in lower or "nda" in lower or "trade secret" in lower:
            vec[3] = 1.0
        if "governing law" in lower or "delaware" in lower or "jurisdiction" in lower:
            vec[4] = 1.0
        if sum(vec) == 0.0:
            vec[5] = 1.0
        return validate_and_normalize_vector(vec, self.dimension)

    def embed_documents(self, texts):
        items = list(texts)
        self.embedded_doc_texts.extend(items)
        return EmbeddingResult(
            vectors=[self._encode(t) for t in items],
            provider=self.provider_name,
            model=self.model_name,
            dimension=self.dimension,
        )

    def embed_query(self, text: str):
        return EmbeddingResult(
            vectors=[self._encode(text)],
            provider=self.provider_name,
            model=self.model_name,
            dimension=self.dimension,
        )


class _StatusError(Exception):
    def __init__(self, code: int, message: str = "error") -> None:
        super().__init__(message)
        self.code = code


def _blk(order: int, text: str, *, block_type: str = "paragraph", heading_level=None, section_path=None, page_number=1):
    return SimpleNamespace(
        id=str(uuid4()),
        block_order=order,
        block_type=block_type,
        text=text,
        page_number=page_number,
        heading_level=heading_level,
        section_path=section_path,
        char_start=None,
        char_end=None,
        bbox_json=None,
    )


def _hdr(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _register(client: TestClient, email: str, name: str) -> dict:
    r = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "StrongPassword!123",
            "full_name": name,
            "workspace_name": f"{name} WS {uuid4().hex[:5]}",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def _seed_and_index_sections(
    SessionLocal,
    emb_provider: EmbeddingProvider,
    ws_id: UUID,
    *,
    title: str,
    doc_type: str,
    sections: list[tuple[int, str, str]],
) -> tuple[UUID, UUID]:
    d_id = uuid4()
    v_id = uuid4()
    run_id = uuid4()
    with SessionLocal() as db:
        db.add(
            Document(
                id=d_id,
                workspace_id=ws_id,
                title=title,
                document_type=doc_type,
                status="active",
                current_version_id=v_id,
            )
        )
        db.add(
            DocumentVersion(
                id=v_id,
                workspace_id=ws_id,
                document_id=d_id,
                version_number=1,
                original_filename=f"{doc_type}.pdf",
                mime_type="application/pdf",
                byte_size=2048,
                storage_key=f"workspaces/{ws_id}/documents/{d_id}/v1/{doc_type}.pdf",
                upload_status="uploaded",
                processing_status=ProcessingStatus.COMPLETED.value,
                indexing_status="queued",
                indexing_run_id=run_id,
                page_count=max(p for p, _, _ in sections),
            )
        )
        db.flush()
        pages_added: dict[int, UUID] = {}
        order = 0
        for page_no, sec_path, body in sections:
            if page_no not in pages_added:
                p_id = uuid4()
                pages_added[page_no] = p_id
                db.add(
                    DocumentPage(
                        id=p_id,
                        workspace_id=ws_id,
                        document_version_id=v_id,
                        page_number=page_no,
                        text_content=body,
                        char_count=len(body),
                    )
                )
                db.flush()
            # Emit a short heading block (so body stays in its own section) + paragraph block
            db.add(
                DocumentBlock(
                    id=uuid4(),
                    workspace_id=ws_id,
                    document_version_id=v_id,
                    page_id=pages_added[page_no],
                    page_number=page_no,
                    block_order=order,
                    block_type="heading",
                    heading_level=1,
                    section_path=sec_path,
                    text=sec_path,
                )
            )
            order += 1
            # Pad to exceed heading_split_min_chars so sections remain separate chunks
            padded = body + (" " + ("Additional standard contractual boilerplate text." * 10))
            db.add(
                DocumentBlock(
                    id=uuid4(),
                    workspace_id=ws_id,
                    document_version_id=v_id,
                    page_id=pages_added[page_no],
                    page_number=page_no,
                    block_order=order,
                    block_type="paragraph",
                    section_path=sec_path,
                    text=padded,
                )
            )
            order += 1
        db.commit()

    out = index_document_version(
        SessionLocal,
        workspace_id=ws_id,
        document_version_id=v_id,
        run_id=run_id,
        worker_owner="w-rag-acc",
        embedding_provider=emb_provider,
        settings=Settings(_env_file=None, embedding_provider="mock"),
    )
    assert out.status == "indexed"
    return d_id, v_id


@pytest.fixture()
def rag_env(tmp_path, monkeypatch):
    db_url = f"sqlite:///{tmp_path / 'rag_acc.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-key-at-least-32-chars-long!!")
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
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

    emb = _LegalTopicBasisProvider()
    app = create_app()

    def _override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_storage_service] = lambda: InMemoryStorageService()
    app.dependency_overrides[get_embedding_provider] = lambda: emb

    with TestClient(app) as client:
        yield {"app": app, "client": client, "session_factory": SessionLocal, "emb": emb}

    app.dependency_overrides.clear()
    engine.dispose()
    clear_settings_cache()
    reset_db_engine_cache()


def test_contextual_embedding_input_preserves_clean_chunk_text(rag_env):
    SessionLocal = rag_env["session_factory"]
    emb = rag_env["emb"]
    client = rag_env["client"]

    user = _register(client, "ctx_emb@example.com", "Ctx")
    ws_id = UUID(user["workspaces"][0]["workspace_id"])

    _doc_id, ver_id = _seed_and_index_sections(
        SessionLocal,
        emb,
        ws_id,
        title="Acme Master Services Agreement",
        doc_type="msa",
        sections=[
            (4, "Section 8.1 > Local Deployment", "Run uvicorn api.main:app on port 8000."),
        ],
    )

    assert len(emb.embedded_doc_texts) == 1
    sent_to_embedder = emb.embedded_doc_texts[0]
    assert sent_to_embedder.startswith(
        "Document: Acme Master Services Agreement\nSection: Section 8.1 > Local Deployment\n\n"
    )
    assert "Run uvicorn api.main:app on port 8000." in sent_to_embedder

    # Stored chunk.text remains pure extracted content (no synthetic prefix)
    with SessionLocal() as db:
        ch = db.execute(select(DocumentChunk).where(DocumentChunk.document_version_id == ver_id)).scalar_one()
        assert not ch.text.startswith("Document:")
        assert "Run uvicorn api.main:app on port 8000." in ch.text


def test_markdown_oversized_table_repeats_headers_and_absorbs_orphan_heading():
    heading = _blk(0, "2.1 Feature Inventory", block_type="heading", heading_level=2, section_path="2.1 Feature Inventory", page_number=None)
    header = "| Module | Purpose | Status |"
    sep = "| --- | --- | --- |"
    rows = [f"| Feature {i:03d} | Handles enterprise automated workflow task number {i:03d} cleanly | Active |" for i in range(90)]
    big_table = _blk(1, "\n".join([header, sep] + rows), block_type="table", page_number=None)
    assert len(big_table.text) > DEFAULT_HARD_MAX_CHARS

    chunks = build_chunks_from_blocks([heading, big_table])
    assert len(chunks) >= 2
    # Heading was attached to chunk 0 instead of emitted as a tiny 21-char orphan chunk
    assert chunks[0].text.startswith("2.1 Feature Inventory\n")
    assert header in chunks[0].text
    assert sep in chunks[0].text
    # Every continuation table chunk retains the markdown header + separator row
    for ch in chunks[1:]:
        assert ch.text.startswith(f"{header}\n{sep}\n")
        assert len(ch.text) <= DEFAULT_HARD_MAX_CHARS


def test_multi_section_qa_explicit_abstention_no_cross_doc_mixing_and_isolation(rag_env):
    client = rag_env["client"]
    SessionLocal = rag_env["session_factory"]
    emb = rag_env["emb"]

    admin = _register(client, "legal_a@example.com", "TenantA")
    tenant_b = _register(client, "legal_b@example.com", "TenantB")
    ws_a = UUID(admin["workspaces"][0]["workspace_id"])
    ws_b = UUID(tenant_b["workspaces"][0]["workspace_id"])
    with SessionLocal() as db:
        ws = db.get(Workspace, ws_a)
        ws.data_residency_policy = "cloud_allowed"
        ws.default_llm_provider = "gemini"
        db.commit()

    msa_id, msa_ver = _seed_and_index_sections(
        SessionLocal,
        emb,
        ws_a,
        title="Acme MSA",
        doc_type="msa",
        sections=[
            (2, "Section 4 > Termination", "Either party may terminate upon sixty (60) days written notice."),
            (6, "Section 9 > Payment Survival", "All undisputed invoice payment obligations survive termination for thirty (30) days."),
            (9, "Section 14 > Governing Law", "This Agreement is governed by the laws of Delaware."),
        ],
    )
    _seed_and_index_sections(
        SessionLocal,
        emb,
        ws_a,
        title="Unrelated Beta NDA",
        doc_type="nda",
        sections=[
            (1, "Section 1 > Confidentiality", "Trade secrets must remain confidential for ten (10) years."),
        ],
    )
    _seed_and_index_sections(
        SessionLocal,
        emb,
        ws_b,
        title="Tenant B Secret MSA",
        doc_type="msa",
        sections=[
            (1, "Section 1 > Termination", "TENANT_B_SECRET: immediate termination with zero notice."),
        ],
    )

    # 1. Multi-passage question: termination notice + payment survival (different pages, same MSA)
    captured_prompt = {"text": ""}

    class _MultiSectionGemini:
        def generate_content(self, *, model, contents, config):
            captured_prompt["text"] = contents
            assert "TENANT_B_SECRET" not in contents
            payload = {
                "answer": (
                    "Either party may terminate upon sixty (60) days written notice [S1]. "
                    "Undisputed invoice payment obligations survive termination for thirty (30) days [S2]."
                ),
                "sufficient_evidence": True,
                "citations": [
                    {
                        "source_id": "S1",
                        "claim": "Sixty days written notice for termination",
                        "quote": "sixty (60) days written notice",
                    },
                    {
                        "source_id": "S2",
                        "claim": "Undisputed payment obligations survive for 30 days",
                        "quote": "undisputed invoice payment obligations survive termination for thirty (30) days",
                    },
                ],
            }
            return SimpleNamespace(text=json.dumps(payload))

    rag_env["app"].dependency_overrides[get_llm_provider] = lambda: GeminiLLMProvider(
        model="gemini-3.5-flash-lite",
        client=SimpleNamespace(models=_MultiSectionGemini()),
        sleep_fn=lambda _: None,
    )
    r_multi = client.post(
        f"/api/v1/workspaces/{ws_a}/qa",
        headers=_hdr(admin["access_token"]),
        json={
            "question": "What is the termination notice period and do payment obligations survive?",
            "top_k": 4,
            "min_score": 0.4,
        },
    )
    assert r_multi.status_code == 200, r_multi.text
    bm = r_multi.json()
    assert bm["sufficient_evidence"] is True
    assert len(bm["citations"]) == 2
    pages = sorted(c["page_start"] for c in bm["citations"])
    assert pages == [2, 6]
    assert all(c["document_id"] == str(msa_id) and c["document_version_id"] == str(msa_ver) for c in bm["citations"])
    assert "Unrelated Beta NDA" not in captured_prompt["text"]
    assert "TENANT_B_SECRET" not in captured_prompt["text"]

    # 2. Explicit single-fact question with document_types filter prevents cross-doc mixing
    class _SingleFactGemini:
        def generate_content(self, *, model, contents, config):
            assert "Unrelated Beta NDA" not in contents
            payload = {
                "answer": "The agreement is governed by the laws of Delaware [S1].",
                "sufficient_evidence": True,
                "citations": [
                    {
                        "source_id": "S1",
                        "claim": "Governing law is Delaware",
                        "quote": "governed by the laws of Delaware",
                    }
                ],
            }
            return SimpleNamespace(text=json.dumps(payload))

    rag_env["app"].dependency_overrides[get_llm_provider] = lambda: GeminiLLMProvider(
        model="gemini-3.5-flash-lite",
        client=SimpleNamespace(models=_SingleFactGemini()),
        sleep_fn=lambda _: None,
    )
    r_single = client.post(
        f"/api/v1/workspaces/{ws_a}/qa",
        headers=_hdr(admin["access_token"]),
        json={"question": "What is the governing law?", "document_types": ["msa"], "min_score": 0.5},
    )
    assert r_single.status_code == 200
    assert r_single.json()["citations"][0]["page_start"] == 9
    assert r_single.json()["citations"][0]["document_title"] == "Acme MSA"

    # 3. Absent question + fabricated citation fails closed to abstention
    class _HallucinatingGemini:
        def generate_content(self, *, model, contents, config):
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "answer": "Arbitration is in Singapore [S99].",
                        "sufficient_evidence": True,
                        "citations": [{"source_id": "S99", "claim": "Singapore", "quote": "Singapore"}],
                    }
                )
            )

    rag_env["app"].dependency_overrides[get_llm_provider] = lambda: GeminiLLMProvider(
        model="gemini-3.5-flash-lite",
        client=SimpleNamespace(models=_HallucinatingGemini()),
        sleep_fn=lambda _: None,
    )
    r_abs = client.post(
        f"/api/v1/workspaces/{ws_a}/qa",
        headers=_hdr(admin["access_token"]),
        json={"question": "Where is the mandatory arbitration seat?"},
    )
    assert r_abs.status_code == 200
    assert r_abs.json()["sufficient_evidence"] is False
    assert r_abs.json()["citations"] == []
    assert r_abs.json()["answer"] == INSUFFICIENT_EVIDENCE_MESSAGE


def test_gemini_llm_retries_transient_503_and_embedding_parses_429_retry_delay():
    # 1. LLM retries once on transient 503 then succeeds
    attempts = {"count": 0}
    sleeps: list[float] = []

    class _FlakyModels:
        def generate_content(self, **kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise _StatusError(503, "high demand")
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "answer": "Supported answer [S1].",
                        "sufficient_evidence": True,
                        "citations": [{"source_id": "S1", "claim": "claim", "quote": "exact text"}],
                    }
                )
            )

    provider = GeminiLLMProvider(
        model="gemini-3.5-flash-lite",
        client=SimpleNamespace(models=_FlakyModels()),
        max_retries=2,
        base_backoff_seconds=1.0,
        sleep_fn=sleeps.append,
    )
    from app.schemas.qa import EvidenceItem

    out = provider.generate_grounded_answer(
        question="Test?",
        evidence=[
            EvidenceItem(
                source_id="S1",
                chunk_id=uuid4(),
                document_id=uuid4(),
                document_title="Doc",
                document_type="msa",
                document_version_id=uuid4(),
                version_number=1,
                text="exact text",
            )
        ],
    )
    assert out.sufficient_evidence is True
    assert attempts["count"] == 2
    assert sleeps == [1.0]

    # 2. Permanent 404 does NOT retry
    calls_404 = {"count": 0}

    class _NotFoundModels:
        def generate_content(self, **kwargs):
            calls_404["count"] += 1
            raise _StatusError(404, "model deprecated")

    bad_provider = GeminiLLMProvider(
        model="gemini-2.5-flash",
        client=SimpleNamespace(models=_NotFoundModels()),
        max_retries=2,
        sleep_fn=lambda _: (_ for _ in ()).throw(AssertionError("Must not sleep on 404")),
    )
    with pytest.raises(LLMError) as exc_info:
        bad_provider.generate_grounded_answer(
            question="Test?",
            evidence=[
                EvidenceItem(
                    source_id="S1",
                    chunk_id=uuid4(),
                    document_id=uuid4(),
                    document_title="Doc",
                    document_type="msa",
                    document_version_id=uuid4(),
                    version_number=1,
                    text="exact text",
                )
            ],
        )
    assert exc_info.value.error_code == "LLM_REQUEST_INVALID"
    assert calls_404["count"] == 1

    # 3. Embedding 429 retryDelay parsing
    assert _extract_retry_delay_seconds(Exception("Please retry in 52.718s.")) == pytest.approx(52.718)
    assert _extract_retry_delay_seconds(Exception("{'retryDelay': '45s'}")) == pytest.approx(45.0)
    assert _extract_retry_delay_seconds(Exception("retry in 999s")) == pytest.approx(65.0)
    assert _extract_retry_delay_seconds(Exception("no delay here")) is None

    emb_sleeps: list[float] = []
    emb_calls = {"count": 0}

    class _RateLimitedEmbModels:
        def embed_content(self, **kwargs):
            emb_calls["count"] += 1
            if emb_calls["count"] == 1:
                raise _StatusError(429, "Please retry in 12.5s.")
            return SimpleNamespace(embeddings=[SimpleNamespace(values=[1.0] * 768)])

    emb_provider = GeminiEmbeddingProvider(
        Settings(_env_file=None, embedding_provider="gemini", gemini_api_key="dummy"),
        client=SimpleNamespace(models=_RateLimitedEmbModels()),
        max_retries=1,
        base_backoff_seconds=1.0,
        sleep_fn=emb_sleeps.append,
    )
    res = emb_provider.embed_query("termination notice")
    assert len(res.vectors) == 1
    assert emb_calls["count"] == 2
    assert emb_sleeps == [12.5]
