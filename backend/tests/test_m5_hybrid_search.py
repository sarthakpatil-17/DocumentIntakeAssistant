from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker

from app.api.deps import (
    get_embedding_provider,
    get_index_task_dispatcher,
    get_storage_service,
)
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
from app.services.embeddings import (
    EmbeddingProvider,
    EmbeddingResult,
    GeminiEmbeddingProvider,
    validate_and_normalize_vector,
)
from app.services.semantic_search import (
    DEFAULT_RRF_K,
    _RankedChunkHit,
    _build_pg_or_fts_stmt,
    _build_pg_strict_fts_stmt,
    _fuse_rrf,
    _should_allow_or_fallback,
)
from app.services.storage import InMemoryStorageService


class _ControllableSemanticProvider(EmbeddingProvider):
    """
    Embedding test double mapping explicit keywords/phrases to basis axes so
    hybrid tests can deterministically separate semantic vs keyword hits.
    """

    provider_name = "mock"

    def __init__(self, *, model_name: str = "hybrid-test-emb-v1", dimension: int = 768) -> None:
        self.model_name = model_name
        self.dimension = dimension
        self.query_calls: list[str] = []

    def _encode(self, text: str) -> list[float]:
        lower = text.lower()
        vec = [0.0] * self.dimension
        # Semantic axis 0 links conceptual phrase "exit clause" with "termination"
        if "exit clause" in lower or "severance terms" in lower:
            vec[0] = 1.0
        # Axis 1 for payments / invoicing
        if "invoice" in lower or "billing" in lower:
            vec[1] = 1.0
        # Axis 2 for data residency / architecture
        if "pgvector" in lower or "architecture" in lower:
            vec[2] = 1.0
        # Fallback axis unique to queries that should NOT accidentally match axis 0/1/2
        if sum(vec) == 0.0:
            vec[10] = 1.0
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


def _seed_chunk(
    SessionLocal,
    ws_id: UUID,
    *,
    title: str,
    text: str,
    doc_type: str = "unknown",
    section_path: str | None = "Section 1",
    page_start: int | None = 1,
    page_end: int | None = 1,
    embedding: list[float] | None = None,
    embedding_model: str | None = "hybrid-test-emb-v1",
    embedding_dim: int | None = 768,
    status: str = DocumentStatus.ACTIVE.value,
    doc_id: UUID | None = None,
    version_number: int = 1,
    make_current: bool = True,
    chunk_index: int = 0,
) -> tuple[UUID, UUID, UUID]:
    d_id = doc_id or uuid4()
    v_id = uuid4()
    c_id = uuid4()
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

        ver = DocumentVersion(
            id=v_id,
            workspace_id=ws_id,
            document_id=d_id,
            version_number=version_number,
            original_filename=f"{title.lower().replace(' ', '_')}_v{version_number}.pdf",
            mime_type="application/pdf",
            byte_size=1024,
            storage_key=f"workspaces/{ws_id}/documents/{d_id}/v{version_number}/file.pdf",
            upload_status="uploaded",
            processing_status=ProcessingStatus.COMPLETED.value,
            indexing_status="indexed" if embedding is not None else "blocked_local_only",
            chunk_count=1,
            embedding_model=embedding_model if embedding is not None else None,
            embedding_dim=embedding_dim if embedding is not None else None,
            page_count=page_end or 1,
        )
        db.add(ver)
        db.flush()
        db.add(
            DocumentChunk(
                id=c_id,
                workspace_id=ws_id,
                document_id=d_id,
                document_version_id=v_id,
                chunk_index=chunk_index,
                text=text,
                token_estimate=max(1, len(text) // 4),
                page_start=page_start,
                page_end=page_end,
                section_path=section_path,
                source_block_ids_json=[str(uuid4())],
                primary_bbox_json={"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.4},
                embedding=embedding,
                embedding_model=embedding_model if embedding is not None else None,
                embedding_dim=embedding_dim if embedding is not None else None,
            )
        )
        db.commit()
    return d_id, v_id, c_id


@pytest.fixture()
def hybrid_env(tmp_path, monkeypatch):
    db_file = tmp_path / "m5_hybrid.db"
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
    emb_provider = _ControllableSemanticProvider()
    app = create_app()

    def _override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_storage_service] = lambda: storage
    app.dependency_overrides[get_index_task_dispatcher] = lambda: (lambda *_: "noop")
    app.dependency_overrides[get_embedding_provider] = lambda: emb_provider

    with TestClient(app) as client:
        yield {
            "app": app,
            "client": client,
            "session_factory": SessionLocal,
            "emb_provider": emb_provider,
        }

    app.dependency_overrides.clear()
    engine.dispose()
    clear_settings_cache()
    reset_db_engine_cache()


def _unit_vec(axis: int, dim: int = 768) -> list[float]:
    v = [0.0] * dim
    v[axis] = 1.0
    return v


def test_semantic_only_exact_keyword_and_hybrid_rrf_ranking(hybrid_env):
    client = hybrid_env["client"]
    SessionLocal = hybrid_env["session_factory"]

    admin = _register(client, "m5_admin@example.com", "Admin")
    ws_id = UUID(admin["workspaces"][0]["workspace_id"])

    # Chunk A: semantic match on axis 0 (no literal phrase "exit clause" / "Acme")
    _, _, sem_only_id = _seed_chunk(
        SessionLocal,
        ws_id,
        title="Severance Guide",
        text="Employee severance terms apply after formal review.",
        embedding=_unit_vec(0),
        section_path="HR > Severance",
    )
    # Chunk B: exact keyword match on "INV-2026-441" and "sarthakpatil-17" (unrelated axis 5)
    _, _, kw_only_id = _seed_chunk(
        SessionLocal,
        ws_id,
        title="Engineering Resume",
        text="GitHub: sarthakpatil-17 | Stack: FastAPI, Node.js, PostgreSQL | Ref INV-2026-441.",
        embedding=_unit_vec(5),
        section_path="Contact & Skills",
    )
    # Chunk C: BOTH semantic (axis 0) AND keyword ("exit clause") -> must rank #1 in hybrid
    _, _, hybrid_both_id = _seed_chunk(
        SessionLocal,
        ws_id,
        title="Master Agreement",
        text="The exit clause requires sixty days written notice prior to departure.",
        embedding=_unit_vec(0),
        section_path="Section 9 > Exit",
    )

    # 1. Semantic-only match (concept query with zero keyword overlap with Severance Guide)
    sem_res = client.post(
        f"/api/v1/workspaces/{ws_id}/search",
        headers=_hdr(admin["access_token"]),
        json={"query": "exit clause", "top_k": 5},
    )
    assert sem_res.status_code == 200, sem_res.text
    sem_body = sem_res.json()
    assert sem_body["search_mode"] == "hybrid"
    assert sem_body["rrf_k"] == DEFAULT_RRF_K
    results = sem_body["results"]
    assert len(results) == 2
    # Chunk C matches both semantic & keyword -> ranked #1 strictly above semantic-only Chunk A
    assert results[0]["chunk_id"] == str(hybrid_both_id)
    assert results[0]["match_type"] == "hybrid"
    assert results[0]["semantic_rank"] is not None
    assert results[0]["keyword_rank"] == 1
    assert results[0]["semantic_score"] == pytest.approx(1.0, abs=1e-5)
    assert results[0]["keyword_score"] > 0.0
    assert results[0]["rrf_score"] > results[1]["rrf_score"]
    assert results[0]["score"] > results[1]["score"]

    assert results[1]["chunk_id"] == str(sem_only_id)
    assert results[1]["match_type"] == "semantic"
    assert results[1]["semantic_score"] == pytest.approx(1.0, abs=1e-5)
    assert results[1]["keyword_score"] is None
    assert results[1]["keyword_rank"] is None
    # No duplicates
    assert len({r["chunk_id"] for r in results}) == len(results)

    # 2. Exact identifier keyword match (unrelated embedding axis -> matched by keyword leg)
    id_res = client.post(
        f"/api/v1/workspaces/{ws_id}/search",
        headers=_hdr(admin["access_token"]),
        json={"query": "sarthakpatil-17", "top_k": 5, "min_score": 0.5},
    )
    assert id_res.status_code == 200, id_res.text
    id_body = id_res.json()
    assert [r["chunk_id"] for r in id_body["results"]] == [str(kw_only_id)]
    hit = id_body["results"][0]
    assert hit["match_type"] == "keyword"
    assert hit["semantic_score"] is None
    assert hit["keyword_score"] > 0.0
    assert hit["keyword_rank"] == 1
    assert hit["rrf_score"] == pytest.approx(1.0 / (DEFAULT_RRF_K + 1), abs=1e-6)

    # 3. Exact quoted phrase match
    phrase_res = client.post(
        f"/api/v1/workspaces/{ws_id}/search",
        headers=_hdr(admin["access_token"]),
        json={"query": '"FastAPI, Node.js, PostgreSQL"', "search_mode": "keyword"},
    )
    assert phrase_res.status_code == 200, phrase_res.text
    phrase_body = phrase_res.json()
    assert phrase_body["search_mode"] == "keyword"
    assert phrase_body["embedding_provider"] == "none"
    assert [r["chunk_id"] for r in phrase_body["results"]] == [str(kw_only_id)]

    # 4. Audit log records hybrid metadata without leaking query or document content
    with SessionLocal() as db:
        logs = (
            db.execute(
                select(AuditLog).where(
                    AuditLog.workspace_id == ws_id,
                    AuditLog.action == "document.search_executed",
                )
            )
            .scalars()
            .all()
        )
        assert len(logs) == 3
        for log in logs:
            raw = str(log.metadata_json).lower()
            assert "sarthakpatil" not in raw
            assert "exit clause" not in raw
            assert "search_mode" in log.metadata_json
            assert "semantic_result_count" in log.metadata_json
            assert "keyword_result_count" in log.metadata_json


def test_duplicate_chunks_are_removed_in_rrf_fusion():
    c_id = uuid4()
    doc_id = uuid4()
    ver_id = uuid4()
    hit_sem = _RankedChunkHit(
        chunk_id=c_id,
        chunk_index=0,
        score=0.92,
        text="FastAPI pgvector hybrid search",
        document_id=doc_id,
        document_title="Doc",
        document_type="unknown",
        document_version_id=ver_id,
        version_number=1,
        page_start=1,
        page_end=1,
        section_path="Arch",
        source_block_ids=["b1"],
        bbox_json=None,
    )
    hit_kw = _RankedChunkHit(**{**hit_sem.__dict__, "score": 0.75})

    fused = _fuse_rrf(
        [hit_sem, hit_sem],
        [hit_kw],
        search_mode="hybrid",
        rrf_k=60,
        top_k=10,
    )
    assert len(fused) == 1
    assert fused[0].chunk_id == c_id
    assert fused[0].match_type == "hybrid"
    assert fused[0].semantic_score == 0.92
    assert fused[0].keyword_score == 0.75


def test_missing_embeddings_still_found_via_keyword_and_hybrid_search(hybrid_env):
    client = hybrid_env["client"]
    SessionLocal = hybrid_env["session_factory"]

    user = _register(client, "m5_missing_emb@example.com", "NoEmb")
    ws_id = UUID(user["workspaces"][0]["workspace_id"])

    _, _, no_emb_chunk_id = _seed_chunk(
        SessionLocal,
        ws_id,
        title="Prism Handover Local",
        text="Kubernetes deployment manifest uses helm chart prism-api-v2.",
        embedding=None,
        embedding_model=None,
        embedding_dim=None,
        section_path="Deployment",
    )

    # Hybrid search still finds it via keyword leg
    hybrid_res = client.post(
        f"/api/v1/workspaces/{ws_id}/search",
        headers=_hdr(user["access_token"]),
        json={"query": "prism-api-v2"},
    )
    assert hybrid_res.status_code == 200, hybrid_res.text
    h_body = hybrid_res.json()
    assert h_body["semantic_result_count"] == 0
    assert h_body["keyword_result_count"] == 1
    assert [r["chunk_id"] for r in h_body["results"]] == [str(no_emb_chunk_id)]
    assert h_body["results"][0]["match_type"] == "keyword"
    assert h_body["results"][0]["semantic_score"] is None
    assert h_body["results"][0]["keyword_score"] > 0.0

    # Pure semantic mode skips missing embeddings
    sem_res = client.post(
        f"/api/v1/workspaces/{ws_id}/search",
        headers=_hdr(user["access_token"]),
        json={"query": "prism-api-v2", "search_mode": "semantic"},
    )
    assert sem_res.status_code == 200
    assert sem_res.json()["total"] == 0


def test_workspace_isolation_soft_delete_version_filter_and_rbac(hybrid_env):
    client = hybrid_env["client"]
    SessionLocal = hybrid_env["session_factory"]

    admin = _register(client, "m5_iso_admin@example.com", "IsoAdmin")
    viewer = _register(client, "m5_iso_viewer@example.com", "IsoViewer")
    outsider = _register(client, "m5_iso_outsider@example.com", "IsoOutsider")
    ws_id = UUID(admin["workspaces"][0]["workspace_id"])
    other_ws_id = UUID(outsider["workspaces"][0]["workspace_id"])

    add_res = client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        headers=_hdr(admin["access_token"]),
        json={"email": viewer["user"]["email"], "role": "viewer"},
    )
    assert add_res.status_code == 201

    doc_id, _, _ = _seed_chunk(
        SessionLocal,
        ws_id,
        title="Prism Spec",
        text="Old version contains UNIQUE_TOKEN_ALPHA.",
        embedding=_unit_vec(2),
        version_number=1,
        make_current=False,
    )
    _, v2_id, v2_chunk = _seed_chunk(
        SessionLocal,
        ws_id,
        doc_id=doc_id,
        title="Prism Spec",
        text="Current version contains UNIQUE_TOKEN_ALPHA and pgvector.",
        embedding=_unit_vec(2),
        version_number=2,
        make_current=True,
    )
    _seed_chunk(
        SessionLocal,
        ws_id,
        title="Deleted Spec",
        text="Deleted doc contains UNIQUE_TOKEN_ALPHA.",
        embedding=_unit_vec(2),
        status=DocumentStatus.DELETED.value,
    )
    _seed_chunk(
        SessionLocal,
        other_ws_id,
        title="Other Tenant Spec",
        text="Tenant B secret UNIQUE_TOKEN_ALPHA.",
        embedding=_unit_vec(2),
    )

    # Viewer can execute hybrid search and sees ONLY current, active, in-workspace chunk
    res = client.post(
        f"/api/v1/workspaces/{ws_id}/search",
        headers=_hdr(viewer["access_token"]),
        json={"query": "UNIQUE_TOKEN_ALPHA"},
    )
    assert res.status_code == 200, res.text
    hits = res.json()["results"]
    assert len(hits) == 1
    assert hits[0]["chunk_id"] == str(v2_chunk)
    assert hits[0]["document_version_id"] == str(v2_id)

    # Outsider blocked with 404 in both hybrid and keyword modes
    for mode in ("hybrid", "keyword"):
        r = client.post(
            f"/api/v1/workspaces/{ws_id}/search",
            headers=_hdr(outsider["access_token"]),
            json={"query": "UNIQUE_TOKEN_ALPHA", "search_mode": mode},
        )
        assert r.status_code == 404

    # Local-only workspace still blocks Gemini in hybrid mode, allows keyword mode without calling Gemini
    with SessionLocal() as db:
        ws = db.get(Workspace, ws_id)
        ws.data_residency_policy = "local_only"
        db.commit()

    called = {"flag": False}

    class _BoomModels:
        def embed_content(self, **kwargs):
            called["flag"] = True
            raise AssertionError("Gemini must not be called")

    from app.core.config import Settings

    hybrid_env["app"].dependency_overrides[get_embedding_provider] = lambda: GeminiEmbeddingProvider(
        Settings(_env_file=None, embedding_provider="gemini", gemini_api_key="dummy"),
        client=SimpleNamespace(models=_BoomModels()),
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/search",
            headers=_hdr(viewer["access_token"]),
            json={"query": "UNIQUE_TOKEN_ALPHA"},
        ).status_code
        == 409
    )
    assert called["flag"] is False
    kw_local = client.post(
        f"/api/v1/workspaces/{ws_id}/search",
        headers=_hdr(viewer["access_token"]),
        json={"query": "UNIQUE_TOKEN_ALPHA", "search_mode": "keyword"},
    )
    assert kw_local.status_code == 200
    assert [r["chunk_id"] for r in kw_local.json()["results"]] == [str(v2_chunk)]
    assert called["flag"] is False


def test_empty_invalid_and_edge_case_queries(hybrid_env):
    client = hybrid_env["client"]
    SessionLocal = hybrid_env["session_factory"]

    user = _register(client, "m5_edge@example.com", "Edge")
    ws_id = UUID(user["workspaces"][0]["workspace_id"])
    _seed_chunk(
        SessionLocal,
        ws_id,
        title="Sample",
        text="Postgres full text search supports websearch_to_tsquery.",
        embedding=_unit_vec(10),
    )

    # Empty string -> 422, whitespace -> 400
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/search",
            headers=_hdr(user["access_token"]),
            json={"query": ""},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/search",
            headers=_hdr(user["access_token"]),
            json={"query": "   \t\n  "},
        ).status_code
        == 400
    )
    # Invalid search_mode, top_k, min_score -> 422
    for bad_payload in [
        {"query": "postgres", "search_mode": "invalid"},
        {"query": "postgres", "top_k": 0},
        {"query": "postgres", "top_k": 21},
        {"query": "postgres", "min_score": -0.1},
        {"query": "postgres", "min_score": 1.1},
    ]:
        assert (
            client.post(
                f"/api/v1/workspaces/{ws_id}/search",
                headers=_hdr(user["access_token"]),
                json=bad_payload,
            ).status_code
            == 422
        )

    # Punctuation-only, stopword-only, and malformed quote queries must not crash
    for benign_edge in ["???", "the and of", '"unclosed quote postgres']:
        res = client.post(
            f"/api/v1/workspaces/{ws_id}/search",
            headers=_hdr(user["access_token"]),
            json={"query": benign_edge, "search_mode": "keyword"},
        )
        assert res.status_code == 200, res.text


def test_postgres_fts_sql_compiles_and_fallback_policy():
    strict_stmt = _build_pg_strict_fts_stmt([], "FastAPI pgvector", 20)
    strict_sql = str(strict_stmt.compile(dialect=postgresql.dialect()))
    assert "websearch_to_tsquery" in strict_sql
    assert "phraseto_tsquery" in strict_sql
    assert "ts_rank_cd" in strict_sql
    assert "document_chunks.search_vector @@" in strict_sql
    assert "numnode" in strict_sql

    or_stmt = _build_pg_or_fts_stmt([], "FastAPI pgvector", 20)
    or_sql = str(or_stmt.compile(dialect=postgresql.dialect()))
    assert "plainto_tsquery" in or_sql
    assert "ts_rank_cd" in or_sql
    assert "document_chunks.search_vector @@" in or_sql

    assert _should_allow_or_fallback("What databases does Sarthak use?") is True
    assert _should_allow_or_fallback('"exact phrase"') is False
    assert _should_allow_or_fallback("sarthakpatil-17") is False
    assert _should_allow_or_fallback("foo@example.com") is False
    assert _should_allow_or_fallback("FastAPI OR Django") is False
    assert _should_allow_or_fallback("python -java") is False
    assert _should_allow_or_fallback("FastAPI") is False


def test_m5_migration_chain_on_disposable_sqlite(tmp_path: Path):
    db_file = tmp_path / "m5_mig.db"
    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file}")

    command.upgrade(cfg, "0003_m3_chunks_embeddings")
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0003_m3_chunks_embeddings")
    command.upgrade(cfg, "head")
