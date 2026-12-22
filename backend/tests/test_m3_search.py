from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import (
    get_embedding_provider,
    get_index_task_dispatcher,
    get_storage_service,
)
from app.core.config import Settings, clear_settings_cache
from app.core.database import Base, get_db, reset_db_engine_cache
from app.db.models import (
    AuditLog,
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
from app.services.document_indexing import index_document_version
from app.services.embeddings import (
    EmbeddingProvider,
    EmbeddingResult,
    GeminiEmbeddingProvider,
    MockEmbeddingProvider,
    validate_and_normalize_vector,
)
from app.services.storage import InMemoryStorageService


class _SemanticBasisProvider(EmbeddingProvider):
    """
    Controlled embedding double assigning orthogonal unit vectors by keyword so
    semantic ranking tests verify exact cosine ordering deterministically.
    """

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


@pytest.fixture()
def m3_search_env(tmp_path, monkeypatch):
    db_file = tmp_path / "m3_search.db"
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
    dispatched: list[tuple[str, str, str]] = []

    app = create_app()

    def _override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def _override_dispatch():
        def _dispatch(w: str, v: str, r: str) -> str:
            dispatched.append((w, v, r))
            return f"idx-{len(dispatched)}"

        return _dispatch

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_storage_service] = lambda: storage
    app.dependency_overrides[get_index_task_dispatcher] = _override_dispatch
    app.dependency_overrides[get_embedding_provider] = lambda: emb_provider

    with TestClient(app) as client:
        yield {
            "app": app,
            "client": client,
            "session_factory": SessionLocal,
            "storage": storage,
            "emb_provider": emb_provider,
            "dispatched": dispatched,
        }

    app.dependency_overrides.clear()
    engine.dispose()
    clear_settings_cache()
    reset_db_engine_cache()


def _seed_doc_version(
    SessionLocal,
    ws_id: UUID,
    *,
    title: str,
    doc_type: str,
    text: str,
    doc_id: UUID | None = None,
    version_number: int = 1,
    make_current: bool = True,
    status: str = "active",
    processing_status: str = ProcessingStatus.COMPLETED.value,
    page_number: int = 2,
    section_path: str = "Section 3",
) -> tuple[UUID, UUID, str]:
    d_id = doc_id or uuid4()
    v_id = uuid4()
    p_id = uuid4()
    b_id = uuid4()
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
                processing_status=processing_status,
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
                bbox_json={"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.35},
            )
        )
        db.commit()
    return d_id, v_id, str(b_id)


def test_index_chunks_and_semantic_search_end_to_end(m3_search_env):
    client = m3_search_env["client"]
    SessionLocal = m3_search_env["session_factory"]
    emb_provider = m3_search_env["emb_provider"]
    dispatched = m3_search_env["dispatched"]

    admin = _register(client, "search_admin@example.com", "Admin")
    outsider = _register(client, "outsider@example.com", "Outsider")
    ws_id = UUID(admin["workspaces"][0]["workspace_id"])
    other_ws_id = UUID(outsider["workspaces"][0]["workspace_id"])

    # Set workspace cloud_allowed & add viewer/analyst/reviewer members
    viewer = _register(client, "viewer@example.com", "Viewer")
    analyst = _register(client, "analyst@example.com", "Analyst")
    reviewer = _register(client, "reviewer@example.com", "Reviewer")
    for member, role in [(viewer, "viewer"), (analyst, "analyst"), (reviewer, "reviewer")]:
        res = client.post(
            f"/api/v1/workspaces/{ws_id}/members",
            headers=_hdr(admin["access_token"]),
            json={"email": member["user"]["email"], "role": role},
        )
        assert res.status_code == 201

    # Seed documents: termination (MSA), confidential (NDA), soft-deleted, non-current v1, other workspace
    msa_id, msa_v1, msa_blk = _seed_doc_version(
        SessionLocal, ws_id, title="Acme MSA", doc_type="msa",
        text="Either party may exercise termination upon thirty days written notice.",
        version_number=1, make_current=False,
    )
    _, msa_v2, msa_v2_blk = _seed_doc_version(
        SessionLocal, ws_id, doc_id=msa_id, title="Acme MSA", doc_type="msa",
        text="Updated termination clause requires sixty days written notice.",
        version_number=2, make_current=True, page_number=4, section_path="Section 8 > Termination",
    )
    nda_id, nda_v1, nda_blk = _seed_doc_version(
        SessionLocal, ws_id, title="Beta NDA", doc_type="nda",
        text="Receiving Party shall protect confidential information.",
        page_number=2, section_path="Section 2 > Confidentiality",
    )
    del_id, del_v1, _ = _seed_doc_version(
        SessionLocal, ws_id, title="Deleted Contract", doc_type="msa",
        text="Legacy termination notice terms in deleted document.",
        status="deleted",
    )
    other_doc_id, other_v1, _ = _seed_doc_version(
        SessionLocal, other_ws_id, title="Secret Other WS", doc_type="msa",
        text="Confidential termination notice in another tenant workspace.",
    )

    # RBAC on POST /index: viewer -> 403; analyst/reviewer/admin -> 202; outsider -> 404
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/{msa_id}/versions/{msa_v2}/index",
            headers=_hdr(viewer["access_token"]),
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/{msa_id}/versions/{msa_v2}/index",
            headers=_hdr(outsider["access_token"]),
        ).status_code
        == 404
    )
    for tok, doc_id, ver_id in [
        (analyst["access_token"], msa_id, msa_v1),
        (reviewer["access_token"], msa_id, msa_v2),
        (admin["access_token"], nda_id, nda_v1),
    ]:
        r = client.post(
            f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/index",
            headers=_hdr(tok),
        )
        assert r.status_code == 202, r.text
        assert r.json()["version"]["indexing_status"] == "queued"

    # Also index deleted doc and other workspace doc directly to verify search filters
    with SessionLocal() as db:
        for wid, vid in [(ws_id, del_v1), (other_ws_id, other_v1)]:
            v = db.get(DocumentVersion, vid)
            v.indexing_status = "queued"
            v.indexing_run_id = uuid4()
            run_id = v.indexing_run_id
            db.commit()
            index_document_version(
                SessionLocal, workspace_id=wid, document_version_id=vid,
                run_id=run_id, worker_owner="w-seed", embedding_provider=emb_provider,
                settings=Settings(_env_file=None, embedding_provider="mock"),
            )

    for w_s, v_s, r_s in dispatched:
        out = index_document_version(
            SessionLocal, workspace_id=UUID(w_s), document_version_id=UUID(v_s),
            run_id=UUID(r_s), worker_owner="w-test", embedding_provider=emb_provider,
            settings=Settings(_env_file=None, embedding_provider="mock"),
        )
        assert out.status == "indexed"

    # Viewer can GET /chunks with page filter & evidence metadata
    chunks_res = client.get(
        f"/api/v1/workspaces/{ws_id}/documents/{msa_id}/versions/{msa_v2}/chunks?page=4",
        headers=_hdr(viewer["access_token"]),
    )
    assert chunks_res.status_code == 200
    assert chunks_res.json()["total"] == 1
    assert chunks_res.json()["items"][0]["source_block_ids"] == [msa_v2_blk]
    assert chunks_res.json()["items"][0]["has_embedding"] is True

    # Semantic search: termination notice ranks Acme MSA v2 first, excludes v1, deleted, and other WS
    search_res = client.post(
        f"/api/v1/workspaces/{ws_id}/search",
        headers=_hdr(viewer["access_token"]),
        json={"query": "termination notice period", "top_k": 5, "min_score": 0.5},
    )
    assert search_res.status_code == 200, search_res.text
    body = search_res.json()
    assert body["embedding_model"] == "test-emb-v1"
    assert body["embedding_dim"] == 768
    assert "not legal" in body["score_note"].lower()
    assert body["total"] == 1
    hit = body["results"][0]
    assert hit["document_id"] == str(msa_id)
    assert hit["document_version_id"] == str(msa_v2)
    assert hit["version_number"] == 2
    assert hit["page_start"] == 4 and hit["page_end"] == 4
    assert hit["section_path"] == "Section 8 > Termination"
    assert hit["source_block_ids"] == [msa_v2_blk]
    assert hit["bbox_json"] == {"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.35}
    assert hit["score"] == pytest.approx(1.0, abs=1e-5)
    assert emb_provider.query_calls[-1] == "termination notice period"

    # Filter by document_types excludes MSA when searching NDA only
    nda_only = client.post(
        f"/api/v1/workspaces/{ws_id}/search",
        headers=_hdr(viewer["access_token"]),
        json={"query": "termination notice confidential", "document_types": ["nda"]},
    )
    assert nda_only.status_code == 200
    assert [r["document_id"] for r in nda_only.json()["results"]] == [str(nda_id)]

    # Mismatched embedding_model / dim excludes stale chunks from semantic retrieval;
    # hybrid mode can still surface them via keyword full-text search.
    other_model_provider = _SemanticBasisProvider(model_name="other-model-v2", dimension=768)
    m3_search_env["app"].dependency_overrides[get_embedding_provider] = lambda: other_model_provider
    mismatch_sem = client.post(
        f"/api/v1/workspaces/{ws_id}/search",
        headers=_hdr(viewer["access_token"]),
        json={"query": "termination notice", "search_mode": "semantic"},
    )
    assert mismatch_sem.status_code == 200
    assert mismatch_sem.json()["total"] == 0

    mismatch_hybrid = client.post(
        f"/api/v1/workspaces/{ws_id}/search",
        headers=_hdr(viewer["access_token"]),
        json={"query": "termination notice"},
    )
    assert mismatch_hybrid.status_code == 200
    mh_body = mismatch_hybrid.json()
    assert mh_body["semantic_result_count"] == 0
    assert mh_body["keyword_result_count"] == 1
    assert mh_body["results"][0]["match_type"] == "keyword"

    # Cross-workspace outsider search returns 404
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/search",
            headers=_hdr(outsider["access_token"]),
            json={"query": "termination notice"},
        ).status_code
        == 404
    )

    # Audit log never stores query text or chunk text
    with SessionLocal() as db:
        search_logs = db.execute(
            select(AuditLog).where(
                AuditLog.workspace_id == ws_id,
                AuditLog.action == "document.search_executed",
            )
        ).scalars().all()
        assert len(search_logs) >= 1
        for log in search_logs:
            assert "termination" not in str(log.metadata_json).lower()
            assert "confidential" not in str(log.metadata_json).lower()
            assert "top_k" in log.metadata_json
            assert "result_count" in log.metadata_json


def test_search_local_only_blocks_gemini_with_409_and_validates_inputs(m3_search_env):
    client = m3_search_env["client"]
    SessionLocal = m3_search_env["session_factory"]

    user = _register(client, "local_search@example.com", "Local")
    ws_id = UUID(user["workspaces"][0]["workspace_id"])
    with SessionLocal() as db:
        ws = db.get(Workspace, ws_id)
        ws.data_residency_policy = "local_only"
        db.commit()

    cloud_called = {"flag": False}

    class _BoomModels:
        def embed_content(self, **kwargs):
            cloud_called["flag"] = True
            raise AssertionError("Gemini must not be called on local_only workspace!")

    gemini_settings = Settings(_env_file=None, embedding_provider="gemini", gemini_api_key="dummy")
    m3_search_env["app"].dependency_overrides[get_embedding_provider] = lambda: GeminiEmbeddingProvider(
        gemini_settings, client=SimpleNamespace(models=_BoomModels())
    )

    res = client.post(
        f"/api/v1/workspaces/{ws_id}/search",
        headers=_hdr(user["access_token"]),
        json={"query": "effective date"},
    )
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "EMBEDDING_BLOCKED_LOCAL_ONLY"
    assert cloud_called["flag"] is False

    # Invalid inputs -> 422 / 400
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/search",
            headers=_hdr(user["access_token"]),
            json={"query": "ok", "top_k": 50},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/search",
            headers=_hdr(user["access_token"]),
            json={"query": "ok", "min_score": 1.5},
        ).status_code
        == 422
    )
    m3_search_env["app"].dependency_overrides[get_embedding_provider] = lambda: MockEmbeddingProvider()
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/search",
            headers=_hdr(user["access_token"]),
            json={"query": "   "},
        ).status_code
        == 400
    )


def test_pgvector_cosine_distance_expression_compiles_for_postgres():
    """Regression guard: VectorType wraps PG_VECTOR, so pgvector search must compile <=> cleanly."""
    from pgvector.sqlalchemy import Vector as PG_VECTOR
    from sqlalchemy import Float, bindparam
    from sqlalchemy.dialects import postgresql

    q_param = bindparam("query_embedding", value=[0.0] * 768, type_=PG_VECTOR(768))
    expr = DocumentChunk.embedding.op("<=>", return_type=Float)(q_param)
    compiled = str(expr.compile(dialect=postgresql.dialect()))
    assert "document_chunks.embedding <=>" in compiled
    assert "query_embedding" in compiled
