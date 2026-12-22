import math
import threading
from types import SimpleNamespace
from uuid import UUID, uuid4

from celery.exceptions import SoftTimeLimitExceeded
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session as SASession, sessionmaker

from app.core.config import Settings
from app.core.database import Base
from app.db.models import (
    AuditLog,
    Document,
    DocumentBlock,
    DocumentChunk,
    DocumentPage,
    DocumentVersion,
    IndexingStatus,
    ProcessingStatus,
    Workspace,
    install_sqlite_audit_immutability_triggers,
)
from app.services.document_indexing import (
    _persist_indexed_chunks_atomically,
    claim_indexing_lease,
    enqueue_document_index,
    index_document_version,
)
from app.services.document_processing import LifecycleError
from app.services.embeddings import (
    EmbeddingError,
    GeminiEmbeddingProvider,
    MockEmbeddingProvider,
)
from app.worker.celery_app import celery_app


def _make_session_factory(tmp_path):
    db_file = tmp_path / f"m3_idx_{uuid4().hex[:6]}.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _set_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    install_sqlite_audit_immutability_triggers(engine)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _seed_completed_document(
    session_factory,
    *,
    residency_policy: str = "cloud_allowed",
    processing_status: str = ProcessingStatus.COMPLETED.value,
):
    ws_id = uuid4()
    doc_id = uuid4()
    ver_id = uuid4()
    page_id = uuid4()
    b1_id = uuid4()
    b2_id = uuid4()

    with session_factory() as db:
        db.add(
            Workspace(
                id=ws_id,
                name="Test WS",
                slug=f"test-ws-{ws_id.hex[:8]}",
                data_residency_policy=residency_policy,
                default_llm_provider="mock",
            )
        )
        db.add(
            Document(
                id=doc_id,
                workspace_id=ws_id,
                title="Master Services Agreement",
                document_type="msa",
                status="active",
                current_version_id=ver_id,
            )
        )
        db.add(
            DocumentVersion(
                id=ver_id,
                workspace_id=ws_id,
                document_id=doc_id,
                version_number=1,
                original_filename="msa.pdf",
                mime_type="application/pdf",
                byte_size=1024,
                storage_key=f"workspaces/{ws_id}/documents/{doc_id}/v1/msa.pdf",
                upload_status="uploaded",
                processing_status=processing_status,
                page_count=1 if processing_status == ProcessingStatus.COMPLETED.value else None,
            )
        )
        if processing_status == ProcessingStatus.COMPLETED.value:
            db.add(
                DocumentPage(
                    id=page_id,
                    workspace_id=ws_id,
                    document_version_id=ver_id,
                    page_number=1,
                    width_pt=612.0,
                    height_pt=792.0,
                    text_content="1. Confidentiality\nReceiving Party shall keep information secret.",
                    char_count=68,
                )
            )
            db.flush()
            db.add(
                DocumentBlock(
                    id=b1_id,
                    workspace_id=ws_id,
                    document_version_id=ver_id,
                    page_id=page_id,
                    page_number=1,
                    block_order=0,
                    block_type="heading",
                    heading_level=1,
                    section_path="1. Confidentiality",
                    text="1. Confidentiality",
                    char_start=0,
                    char_end=18,
                    bbox_json={"x0": 0.1, "y0": 0.1, "x1": 0.8, "y1": 0.15},
                )
            )
            db.add(
                DocumentBlock(
                    id=b2_id,
                    workspace_id=ws_id,
                    document_version_id=ver_id,
                    page_id=page_id,
                    page_number=1,
                    block_order=1,
                    block_type="paragraph",
                    section_path="1. Confidentiality",
                    text="Receiving Party shall keep information secret for five years.",
                    char_start=19,
                    char_end=80,
                    bbox_json={"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.3},
                )
            )
        db.commit()

    return ws_id, doc_id, ver_id, [str(b1_id), str(b2_id)]


def _l2_norm(vec: list[float]) -> float:
    return math.sqrt(sum(x * x for x in vec))


def test_celery_index_task_registered():
    task = celery_app.tasks["documind.documents.index_version"]
    assert task.acks_late is True
    assert task.max_retries == 2


def test_index_version_with_mock_embeddings_persists_chunks_and_audit(tmp_path):
    engine, SessionLocal = _make_session_factory(tmp_path)
    try:
        ws_id, doc_id, ver_id, block_ids = _seed_completed_document(SessionLocal)
        dispatched: list[tuple[str, str, str]] = []
        settings = Settings(_env_file=None, embedding_provider="mock")

        with SessionLocal() as db:
            ver = enqueue_document_index(
                db,
                workspace_id=ws_id,
                document_version_id=ver_id,
                actor_user_id=None,
                task_dispatcher=lambda w, v, r: dispatched.append((w, v, r)) or "task-1",
            )
            assert ver.indexing_status == IndexingStatus.QUEUED.value
            run_id = ver.indexing_run_id

        outcome = index_document_version(
            SessionLocal,
            workspace_id=ws_id,
            document_version_id=ver_id,
            run_id=run_id,
            worker_owner="worker-1:t1",
            embedding_provider=MockEmbeddingProvider(dimension=768),
            settings=settings,
        )
        assert outcome.status == "indexed"
        assert outcome.chunk_count == 1
        assert outcome.embedding_model == "mock-embedding-v1"
        assert outcome.embedding_dim == 768

        with SessionLocal() as db:
            ver = db.get(DocumentVersion, ver_id)
            assert ver.processing_status == ProcessingStatus.COMPLETED.value
            assert ver.indexing_status == IndexingStatus.INDEXED.value
            assert ver.chunk_count == 1
            assert ver.indexed_at is not None

            chunks = db.execute(
                select(DocumentChunk).where(DocumentChunk.document_version_id == ver_id)
            ).scalars().all()
            assert len(chunks) == 1
            ch = chunks[0]
            assert ch.document_id == doc_id
            assert ch.page_start == 1 and ch.page_end == 1
            assert ch.section_path == "1. Confidentiality"
            assert ch.source_block_ids_json == block_ids
            assert ch.primary_bbox_json == {"x0": 0.1, "y0": 0.1, "x1": 0.8, "y1": 0.15}
            assert len(ch.embedding) == 768
            assert abs(_l2_norm(ch.embedding) - 1.0) < 1e-6

            logs = db.execute(
                select(AuditLog).where(AuditLog.workspace_id == ws_id).order_by(AuditLog.id)
            ).scalars().all()
            actions = [l.action for l in logs]
            assert actions == ["document.indexing_queued", "document.indexing_completed"]
            for log in logs:
                assert "Receiving Party" not in str(log.metadata_json)
    finally:
        engine.dispose()


def test_index_version_with_gemini_fake_client_on_cloud_allowed(tmp_path):
    engine, SessionLocal = _make_session_factory(tmp_path)
    try:
        ws_id, _doc_id, ver_id, _ = _seed_completed_document(SessionLocal, residency_policy="cloud_allowed")
        settings = Settings(
            _env_file=None,
            embedding_provider="gemini",
            embedding_model="gemini-embedding-001",
            embedding_dimension=768,
            gemini_api_key="dummy-never-sent",
        )
        seen_calls: list[dict] = []

        class _FakeModels:
            def embed_content(self, *, model, contents, config):
                seen_calls.append(
                    {"model": model, "count": len(contents), "task": config.task_type, "dim": config.output_dimensionality}
                )
                return SimpleNamespace(embeddings=[SimpleNamespace(values=[2.5] * 768) for _ in contents])

        provider = GeminiEmbeddingProvider(settings, client=SimpleNamespace(models=_FakeModels()))

        with SessionLocal() as db:
            ver = enqueue_document_index(
                db,
                workspace_id=ws_id,
                document_version_id=ver_id,
                actor_user_id=None,
                task_dispatcher=lambda *_: "task-g",
            )
            run_id = ver.indexing_run_id

        outcome = index_document_version(
            SessionLocal,
            workspace_id=ws_id,
            document_version_id=ver_id,
            run_id=run_id,
            worker_owner="worker-g",
            embedding_provider=provider,
            settings=settings,
        )
        assert outcome.status == "indexed"
        assert outcome.embedding_model == "gemini-embedding-001"
        assert outcome.embedding_dim == 768
        assert seen_calls == [
            {"model": "gemini-embedding-001", "count": 1, "task": "RETRIEVAL_DOCUMENT", "dim": 768}
        ]

        with SessionLocal() as db:
            ch = db.execute(select(DocumentChunk).where(DocumentChunk.document_version_id == ver_id)).scalar_one()
            assert ch.embedding_model == "gemini-embedding-001"
            assert ch.embedding_dim == 768
            assert abs(_l2_norm(ch.embedding) - 1.0) < 1e-6
    finally:
        engine.dispose()


def test_local_only_workspace_blocks_gemini_and_saves_null_embeddings(tmp_path):
    engine, SessionLocal = _make_session_factory(tmp_path)
    try:
        ws_id, _doc_id, ver_id, block_ids = _seed_completed_document(
            SessionLocal, residency_policy="local_only"
        )
        settings = Settings(
            _env_file=None,
            embedding_provider="gemini",
            embedding_model="gemini-embedding-001",
            embedding_dimension=768,
            gemini_api_key="dummy-never-used",
        )
        cloud_called = {"flag": False}

        class _BoomModels:
            def embed_content(self, **kwargs):
                cloud_called["flag"] = True
                raise AssertionError("Cloud Gemini must NEVER be called for local_only workspace!")

        provider = GeminiEmbeddingProvider(settings, client=SimpleNamespace(models=_BoomModels()))

        with SessionLocal() as db:
            ver = enqueue_document_index(
                db,
                workspace_id=ws_id,
                document_version_id=ver_id,
                actor_user_id=None,
                task_dispatcher=lambda *_: "task-local",
            )
            run_id = ver.indexing_run_id

        outcome = index_document_version(
            SessionLocal,
            workspace_id=ws_id,
            document_version_id=ver_id,
            run_id=run_id,
            worker_owner="worker-local",
            embedding_provider=provider,
            settings=settings,
        )
        assert cloud_called["flag"] is False
        assert outcome.status == "blocked_local_only"
        assert outcome.error_code == "EMBEDDING_BLOCKED_LOCAL_ONLY"
        assert outcome.chunk_count == 1

        with SessionLocal() as db:
            ver = db.get(DocumentVersion, ver_id)
            assert ver.processing_status == ProcessingStatus.COMPLETED.value
            assert ver.indexing_status == IndexingStatus.BLOCKED_LOCAL_ONLY.value
            assert ver.embedding_model is None
            assert ver.embedding_dim is None
            assert ver.chunk_count == 1

            ch = db.execute(select(DocumentChunk).where(DocumentChunk.document_version_id == ver_id)).scalar_one()
            assert ch.embedding is None
            assert ch.embedding_model is None
            assert ch.embedding_dim is None
            assert ch.source_block_ids_json == block_ids

            actions = [
                l.action
                for l in db.execute(select(AuditLog).where(AuditLog.workspace_id == ws_id).order_by(AuditLog.id)).scalars()
            ]
            assert "document.indexing_blocked_local_only" in actions
    finally:
        engine.dispose()


def test_concurrent_lease_claim_and_duplicate_delivery(tmp_path):
    engine, SessionLocal = _make_session_factory(tmp_path)
    try:
        ws_id, _doc_id, ver_id, _ = _seed_completed_document(SessionLocal)
        with SessionLocal() as db:
            ver = enqueue_document_index(
                db,
                workspace_id=ws_id,
                document_version_id=ver_id,
                actor_user_id=None,
                task_dispatcher=lambda *_: "t-race",
            )
            run_id = ver.indexing_run_id

        barrier = threading.Barrier(2)
        results: list[bool] = []
        lock = threading.Lock()

        def _contender(owner: str):
            with SessionLocal() as db:
                barrier.wait(timeout=5)
                claimed = claim_indexing_lease(
                    db,
                    workspace_id=ws_id,
                    document_version_id=ver_id,
                    run_id=run_id,
                    worker_owner=owner,
                    lease_seconds=300,
                )
                with lock:
                    results.append(claimed is not None)

        t1 = threading.Thread(target=_contender, args=("worker-a",))
        t2 = threading.Thread(target=_contender, args=("worker-b",))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        assert sorted(results) == [False, True]

        # Duplicate delivery with same run_id after lease is held must skip
        dup_out = index_document_version(
            SessionLocal,
            workspace_id=ws_id,
            document_version_id=ver_id,
            run_id=run_id,
            worker_owner="worker-dup",
            embedding_provider=MockEmbeddingProvider(),
            settings=Settings(_env_file=None),
        )
        assert dup_out.status == "skipped"
    finally:
        engine.dispose()


def test_failures_preserve_previous_chunks_and_completed_parse_status(tmp_path, monkeypatch):
    engine, SessionLocal = _make_session_factory(tmp_path)
    try:
        ws_id, doc_id, ver_id, _ = _seed_completed_document(SessionLocal)
        settings = Settings(_env_file=None, parse_max_auto_retries=2)

        # Initial valid index
        with SessionLocal() as db:
            ver = enqueue_document_index(
                db,
                workspace_id=ws_id,
                document_version_id=ver_id,
                actor_user_id=None,
                task_dispatcher=lambda *_: "t-1",
            )
            r1 = ver.indexing_run_id

        ok = index_document_version(
            SessionLocal,
            workspace_id=ws_id,
            document_version_id=ver_id,
            run_id=r1,
            worker_owner="w1",
            embedding_provider=MockEmbeddingProvider(),
            settings=settings,
        )
        assert ok.status == "indexed"

        # 1. Retryable transient failure keeps existing chunks & processing_status=completed
        class _TransientFailProvider(MockEmbeddingProvider):
            def embed_documents(self, texts):
                raise EmbeddingError("EMBEDDING_TRANSIENT_FAILURE", "Temporary 503", retryable=True)

        with SessionLocal() as db:
            ver = enqueue_document_index(
                db,
                workspace_id=ws_id,
                document_version_id=ver_id,
                actor_user_id=None,
                task_dispatcher=lambda *_: "t-2",
                allow_reindex=True,
            )
            r2 = ver.indexing_run_id

        retry_out = index_document_version(
            SessionLocal,
            workspace_id=ws_id,
            document_version_id=ver_id,
            run_id=r2,
            worker_owner="w2",
            embedding_provider=_TransientFailProvider(),
            settings=settings,
            auto_retry_index=0,
        )
        assert retry_out.status == "retry_scheduled"
        assert retry_out.retry_countdown == 5

        # Exhausted retry -> indexing_status=failed, processing_status STILL completed, old chunk intact
        fail_out = index_document_version(
            SessionLocal,
            workspace_id=ws_id,
            document_version_id=ver_id,
            run_id=r2,
            worker_owner="w2",
            embedding_provider=_TransientFailProvider(),
            settings=settings,
            auto_retry_index=2,
        )
        assert fail_out.status == "failed"

        with SessionLocal() as db:
            ver = db.get(DocumentVersion, ver_id)
            assert ver.processing_status == ProcessingStatus.COMPLETED.value
            assert ver.indexing_status == IndexingStatus.FAILED.value
            assert len(db.execute(select(DocumentChunk).where(DocumentChunk.document_version_id == ver_id)).scalars().all()) == 1

        # 2. Permanent error fails immediately without scheduling retry
        class _PermFailProvider(MockEmbeddingProvider):
            def embed_documents(self, texts):
                raise EmbeddingError("EMBEDDING_AUTH_ERROR", "Bad key", retryable=False)

        with SessionLocal() as db:
            ver = enqueue_document_index(
                db,
                workspace_id=ws_id,
                document_version_id=ver_id,
                actor_user_id=None,
                task_dispatcher=lambda *_: "t-3",
                allow_reindex=True,
            )
            r3 = ver.indexing_run_id

        perm_out = index_document_version(
            SessionLocal,
            workspace_id=ws_id,
            document_version_id=ver_id,
            run_id=r3,
            worker_owner="w3",
            embedding_provider=_PermFailProvider(),
            settings=settings,
            auto_retry_index=0,
        )
        assert perm_out.status == "failed"
        assert perm_out.error_code == "EMBEDDING_AUTH_ERROR"

        # 3. Mid-transaction insert failure rolls back without deleting previous chunk
        with SessionLocal() as db:
            ver = enqueue_document_index(
                db,
                workspace_id=ws_id,
                document_version_id=ver_id,
                actor_user_id=None,
                task_dispatcher=lambda *_: "t-4",
                allow_reindex=True,
            )
            r4 = ver.indexing_run_id
            claim_indexing_lease(
                db,
                workspace_id=ws_id,
                document_version_id=ver_id,
                run_id=r4,
                worker_owner="w4",
                lease_seconds=300,
            )

        orig_flush = SASession.flush
        once = {"fail": True}

        def _boom_flush(self, *args, **kwargs):
            if once["fail"] and any(isinstance(o, DocumentChunk) for o in self.new):
                once["fail"] = False
                raise RuntimeError("Simulated chunk insert error")
            return orig_flush(self, *args, **kwargs)

        from app.services.chunking import ChunkDraft

        bad_draft = ChunkDraft(
            chunk_index=0,
            text="Replacement chunk that fails mid-flush",
            token_estimate=9,
            page_start=1,
            page_end=1,
            section_path="1. Confidentiality",
            source_block_ids=[],
            primary_bbox=None,
            char_start=0,
            char_end=38,
        )
        monkeypatch.setattr(SASession, "flush", _boom_flush)
        with SessionLocal() as db:
            with pytest.raises(RuntimeError, match="Simulated chunk insert error"):
                _persist_indexed_chunks_atomically(
                    db,
                    workspace_id=ws_id,
                    document_id=doc_id,
                    document_version_id=ver_id,
                    run_id=r4,
                    worker_owner="w4",
                    chunks=[bad_draft],
                    vectors=[[0.0] * 768],
                    embedding_provider="mock",
                    embedding_model="mock-embedding-v1",
                    embedding_dim=768,
                    final_status=IndexingStatus.INDEXED.value,
                    audit_action="document.indexing_completed",
                )
            db.rollback()

        with SessionLocal() as db:
            saved_chunks = db.execute(
                select(DocumentChunk).where(DocumentChunk.document_version_id == ver_id)
            ).scalars().all()
            assert len(saved_chunks) == 1
            assert "Receiving Party" in saved_chunks[0].text

        # 4. Zombie worker with mismatched run_id/owner is blocked
        with SessionLocal() as db:
            zombie_ok = _persist_indexed_chunks_atomically(
                db,
                workspace_id=ws_id,
                document_id=doc_id,
                document_version_id=ver_id,
                run_id=uuid4(),
                worker_owner="zombie",
                chunks=[],
                vectors=[],
                embedding_provider="mock",
                embedding_model="mock-embedding-v1",
                embedding_dim=768,
                final_status=IndexingStatus.INDEXED.value,
                audit_action="document.indexing_completed",
            )
            assert zombie_ok is False
    finally:
        engine.dispose()


def test_non_completed_and_cross_workspace_rejected_and_soft_timeout_propagates(tmp_path):
    engine, SessionLocal = _make_session_factory(tmp_path)
    try:
        ws_id, _doc_id, ver_uploaded, _ = _seed_completed_document(
            SessionLocal, processing_status=ProcessingStatus.UPLOADED.value
        )
        ws2_id, _doc2_id, ver_completed, _ = _seed_completed_document(
            SessionLocal, processing_status=ProcessingStatus.COMPLETED.value
        )
        other_ws = uuid4()

        with SessionLocal() as db:
            # Cannot index non-completed document
            with pytest.raises(LifecycleError) as not_parsed:
                enqueue_document_index(
                    db,
                    workspace_id=ws_id,
                    document_version_id=ver_uploaded,
                    actor_user_id=None,
                    task_dispatcher=lambda *_: "nope",
                )
            assert not_parsed.value.status_code == 409
            assert not_parsed.value.error_code == "DOCUMENT_NOT_PARSED"

            # Cross-workspace enqueue returns 404
            with pytest.raises(LifecycleError) as cross_ws:
                enqueue_document_index(
                    db,
                    workspace_id=other_ws,
                    document_version_id=ver_completed,
                    actor_user_id=None,
                    task_dispatcher=lambda *_: "nope",
                )
            assert cross_ws.value.status_code == 404

            ver = enqueue_document_index(
                db,
                workspace_id=ws2_id,
                document_version_id=ver_completed,
                actor_user_id=None,
                task_dispatcher=lambda *_: "t-to",
            )
            run_id = ver.indexing_run_id

            # Cross-workspace claim returns None
            assert (
                claim_indexing_lease(
                    db,
                    workspace_id=other_ws,
                    document_version_id=ver_completed,
                    run_id=run_id,
                    worker_owner="intruder",
                    lease_seconds=300,
                )
                is None
            )

        # SoftTimeLimitExceeded must propagate to Celery task handler
        class _TimeoutProvider(MockEmbeddingProvider):
            def embed_documents(self, texts):
                raise SoftTimeLimitExceeded()

        with pytest.raises(SoftTimeLimitExceeded):
            index_document_version(
                SessionLocal,
                workspace_id=ws2_id,
                document_version_id=ver_completed,
                run_id=run_id,
                worker_owner="w-timeout",
                embedding_provider=_TimeoutProvider(),
                settings=Settings(_env_file=None),
            )
    finally:
        engine.dispose()
