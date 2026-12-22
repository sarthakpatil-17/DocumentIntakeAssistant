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
    DocumentPage,
    DocumentStatus,
    DocumentVersion,
    ProcessingStatus,
    Workspace,
    install_sqlite_audit_immutability_triggers,
)
from app.main import create_app
from app.schemas.comparison import (
    DiffPromptItem,
    LLMClassifiedChange,
    LLMDocumentComparisonOutput,
)
from app.services.llm_service import GeminiLLMProvider, LLMProvider, MockLLMProvider
from app.services.storage import InMemoryStorageService


class _RecordingCompareLLM(LLMProvider):
    provider_name = "mock"
    model_name = "recording-cmp-v1"

    def __init__(self, handler=None) -> None:
        self.calls: list[tuple[list[DiffPromptItem], str, str]] = []
        self._handler = handler

    def extract(self, user_message: str):
        raise NotImplementedError

    def generate_grounded_answer(self, *, question: str, evidence):
        raise NotImplementedError

    def compare_document_diffs(
        self,
        *,
        diffs,
        source_title: str,
        target_title: str,
    ) -> LLMDocumentComparisonOutput:
        captured = list(diffs)
        self.calls.append((captured, source_title, target_title))
        if self._handler is not None:
            return self._handler(captured, source_title, target_title)
        return MockLLMProvider().compare_document_diffs(
            diffs=captured,
            source_title=source_title,
            target_title=target_title,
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


def _seed_version(
    SessionLocal,
    ws_id: UUID,
    *,
    title: str,
    doc_id: UUID | None = None,
    version_number: int = 1,
    doc_type: str = "msa",
    mime_type: str = "application/pdf",
    status: str = DocumentStatus.ACTIVE.value,
    processing_status: str = ProcessingStatus.COMPLETED.value,
    blocks: list[tuple[str, int | None, str | None]] | None = None,
) -> tuple[UUID, UUID]:
    d_id = doc_id or uuid4()
    v_id = uuid4()
    with SessionLocal() as db:
        doc = db.get(Document, d_id)
        if doc is None:
            doc = Document(
                id=d_id,
                workspace_id=ws_id,
                title=title,
                document_type=doc_type,
                status=status,
                current_version_id=v_id,
            )
            db.add(doc)
        db.add(
            DocumentVersion(
                id=v_id,
                workspace_id=ws_id,
                document_id=d_id,
                version_number=version_number,
                original_filename=f"doc_v{version_number}.pdf",
                mime_type=mime_type,
                byte_size=2048,
                storage_key=f"workspaces/{ws_id}/documents/{d_id}/v{version_number}/doc.pdf",
                upload_status="uploaded",
                processing_status=processing_status,
                page_count=max(1, len(blocks or [])),
            )
        )
        db.flush()
        pages_added: dict[int, UUID] = {}
        for idx, (text, page_no, section_path) in enumerate(blocks or []):
            p_id = None
            if page_no is not None:
                if page_no not in pages_added:
                    p_id = uuid4()
                    pages_added[page_no] = p_id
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
                else:
                    p_id = pages_added[page_no]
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
                    bbox_json={"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.35},
                )
            )
        db.commit()
    return d_id, v_id


@pytest.fixture()
def m63_env(tmp_path, monkeypatch):
    db_url = f"sqlite:///{tmp_path / 'm63_cmp.db'}"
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

    llm = _RecordingCompareLLM()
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


def test_identical_and_formatting_only_skip_llm(m63_env):
    client = m63_env["client"]
    SessionLocal = m63_env["session_factory"]
    llm = m63_env["llm"]

    user = _register(client, "m63_fmt@example.com", "Fmt")
    ws_id = UUID(user["workspaces"][0]["workspace_id"])

    d_id, v1 = _seed_version(
        SessionLocal,
        ws_id,
        title="MSA",
        version_number=1,
        blocks=[
            ("The Agreement shall remain effective for twelve months.", 1, "Term"),
            ("Payment is due within 30 days.", 1, "Payment"),
        ],
    )
    _, v2 = _seed_version(
        SessionLocal,
        ws_id,
        doc_id=d_id,
        title="MSA",
        version_number=2,
        blocks=[
            ("The Agreement shall remain effective for twelve months.", 1, "Term"),
            ("Payment is due within 30 days.", 1, "Payment"),
        ],
    )
    _, v3 = _seed_version(
        SessionLocal,
        ws_id,
        doc_id=d_id,
        title="MSA",
        version_number=3,
        blocks=[
            ("the agreement   shall remain\n effective for twelve months.", 1, "Term"),
            ("PAYMENT IS DUE WITHIN 30 DAYS.", 1, "Payment"),
        ],
    )

    # Identical -> 0 LLM calls
    r_same = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/compare",
        headers=_hdr(user["access_token"]),
        json={
            "source_document_id": str(d_id),
            "source_version_id": str(v1),
            "target_document_id": str(d_id),
            "target_version_id": str(v2),
        },
    )
    assert r_same.status_code == 200, r_same.text
    b_same = r_same.json()
    assert b_same["same_document"] is True
    assert b_same["identical"] is True
    assert b_same["metadata"]["llm_called"] is False
    assert b_same["stats"]["unchanged_count"] == 2
    assert llm.calls == []

    # Formatting-only -> 0 LLM calls, clearly flagged as formatting_only
    r_fmt = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/compare",
        headers=_hdr(user["access_token"]),
        json={
            "source_document_id": str(d_id),
            "source_version_id": str(v1),
            "target_document_id": str(d_id),
            "target_version_id": str(v3),
        },
    )
    assert r_fmt.status_code == 200, r_fmt.text
    b_fmt = r_fmt.json()
    assert b_fmt["identical"] is False
    assert b_fmt["formatting_only_differences"] is True
    assert b_fmt["stats"]["formatting_only_count"] == 2
    assert b_fmt["metadata"]["llm_called"] is False
    assert llm.calls == []


def test_added_removed_modified_and_evidence_verification(m63_env):
    client = m63_env["client"]
    SessionLocal = m63_env["session_factory"]

    admin = _register(client, "m63_diff@example.com", "Diff")
    ws_id = UUID(admin["workspaces"][0]["workspace_id"])

    d_id, v1 = _seed_version(
        SessionLocal,
        ws_id,
        title="Acme MSA",
        version_number=1,
        blocks=[
            ("The annual service fee is $50,000 USD due on 2026-01-15.", 1, "Payment"),
            ("Legacy escrow clause applies to archived media assets only.", 2, "Escrow"),
            ("Standard governing law is Delaware.", 3, "Law"),
        ],
    )
    _, v2 = _seed_version(
        SessionLocal,
        ws_id,
        doc_id=d_id,
        title="Acme MSA",
        version_number=2,
        blocks=[
            ("The annual service fee is $75,000 USD due on 2026-02-01.", 1, "Payment"),
            ("Vendor shall provide quarterly security audit reports to Client.", 2, "Security"),
            ("Standard governing law is Delaware.", 3, "Law"),
        ],
    )

    def _handler(diffs, _s, _t):
        by_type = {d.change_type: d for d in diffs}
        mod = by_type["modified"]
        add = by_type["added"]
        rem = by_type["removed"]
        return LLMDocumentComparisonOutput(
            summary="Fee increased from $50,000 to $75,000, payment date shifted, escrow removed, and audit obligation added.",
            changes=[
                LLMClassifiedChange(
                    diff_id=mod.diff_id,
                    category="monetary_payment",
                    impact="high",
                    title="Annual fee and payment date updated",
                    explanation="Fee increased from $50,000 USD to $75,000 USD and due date moved to 2026-02-01.",
                    source_quote="$50,000 USD due on 2026-01-15",
                    target_quote="$75,000 USD due on 2026-02-01",
                ),
                LLMClassifiedChange(
                    diff_id=add.diff_id,
                    category="obligations",
                    impact="medium",
                    title="New security audit obligation",
                    explanation="Vendor must now deliver quarterly security audits.",
                    source_quote=None,
                    target_quote="quarterly security audit reports",
                ),
                LLMClassifiedChange(
                    diff_id=rem.diff_id,
                    category="content",
                    impact="low",
                    title="Removed legacy escrow clause",
                    explanation="Escrow text is no longer present in v2.",
                    source_quote="Legacy escrow clause",
                    target_quote=None,
                ),
                LLMClassifiedChange(
                    # Fabricated quote must be rejected!
                    diff_id=mod.diff_id,
                    category="liability",
                    impact="high",
                    title="Hallucinated liability change",
                    explanation="Should be dropped.",
                    source_quote="fake quote",
                    target_quote="also fake",
                ),
            ],
        )

    m63_env["llm"]._handler = _handler
    res = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/compare",
        headers=_hdr(admin["access_token"]),
        json={
            "source_document_id": str(d_id),
            "source_version_id": str(v1),
            "target_document_id": str(d_id),
            "target_version_id": str(v2),
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["stats"]["modified_count"] == 1
    assert body["stats"]["added_count"] == 1
    assert body["stats"]["removed_count"] == 1
    assert body["stats"]["unchanged_count"] == 1
    assert body["metadata"]["llm_called"] is True
    assert body["metadata"]["rejected_evidence_count"] == 1

    # Sorted high -> medium -> low
    assert [c["impact"] for c in body["important_changes"]] == ["high", "medium", "low"]
    high = body["important_changes"][0]
    assert high["source_evidence"]["page_start"] == 1
    assert high["target_evidence"]["page_start"] == 1
    assert "$50,000" in high["source_evidence"]["quote"]
    assert "$75,000" in high["target_evidence"]["quote"]

    # Audit log privacy check (no dollar amounts or quotes leaked)
    with SessionLocal() as db:
        logs = (
            db.execute(
                select(AuditLog).where(
                    AuditLog.workspace_id == ws_id,
                    AuditLog.action == "document.comparison_executed",
                )
            )
            .scalars()
            .all()
        )
        assert len(logs) == 1
        meta_raw = str(logs[0].metadata_json).lower()
        assert "50,000" not in meta_raw
        assert "escrow" not in meta_raw
        assert logs[0].metadata_json["modified_count"] == 1


def test_long_doc_bounded_batching_isolation_rbac_local_only_and_errors(m63_env, monkeypatch):
    client = m63_env["client"]
    SessionLocal = m63_env["session_factory"]

    admin = _register(client, "m63_sec_admin@example.com", "Admin")
    viewer = _register(client, "m63_sec_viewer@example.com", "Viewer")
    outsider = _register(client, "m63_sec_outsider@example.com", "Outsider")
    ws_id = UUID(admin["workspaces"][0]["workspace_id"])
    other_ws_id = UUID(outsider["workspaces"][0]["workspace_id"])

    client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        headers=_hdr(admin["access_token"]),
        json={"email": viewer["user"]["email"], "role": "viewer"},
    )
    with SessionLocal() as db:
        ws = db.get(Workspace, ws_id)
        ws.data_residency_policy = "cloud_allowed"
        db.commit()

    # Large docs (> 5 batches of substantive diffs) -> bounded & truncated=True
    big_a_doc, big_a_ver = _seed_version(
        SessionLocal,
        ws_id,
        title="Big A",
        blocks=[(f"Clause A-{i}: Fee is ${i},000 USD payable on schedule. " * 60, i + 1, f"Sec {i}") for i in range(40)],
    )
    big_b_doc, big_b_ver = _seed_version(
        SessionLocal,
        ws_id,
        title="Big B",
        blocks=[(f"Clause B-{i}: Payment is ${i + 10},000 INR with revised notice. " * 60, i + 1, f"Sec {i}") for i in range(40)],
    )
    m63_env["llm"]._handler = lambda *_: LLMDocumentComparisonOutput(summary="Bounded diff summary.", changes=[])
    r_big = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/compare",
        headers=_hdr(viewer["access_token"]),
        json={
            "source_document_id": str(big_a_doc),
            "source_version_id": str(big_a_ver),
            "target_document_id": str(big_b_doc),
            "target_version_id": str(big_b_ver),
        },
    )
    assert r_big.status_code == 200, r_big.text
    assert r_big.json()["metadata"]["truncated"] is True
    assert r_big.json()["metadata"]["batches_processed"] == 5

    # Cross-tenant target doc -> 404; outsider -> 404
    other_doc, other_ver = _seed_version(
        SessionLocal,
        other_ws_id,
        title="Tenant B Secret",
        blocks=[("Confidential terms belonging solely to tenant B.", 1, None)],
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/compare",
            headers=_hdr(admin["access_token"]),
            json={
                "source_document_id": str(big_a_doc),
                "source_version_id": str(big_a_ver),
                "target_document_id": str(other_doc),
                "target_version_id": str(other_ver),
            },
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/compare",
            headers=_hdr(outsider["access_token"]),
            json={
                "source_document_id": str(big_a_doc),
                "source_version_id": str(big_a_ver),
                "target_document_id": str(big_b_doc),
                "target_version_id": str(big_b_ver),
            },
        ).status_code
        == 404
    )

    # Unsupported format -> 422; unready -> 409; insufficient content -> 200 sufficient_content=False
    bad_doc, bad_ver = _seed_version(
        SessionLocal, ws_id, title="TXT", mime_type="text/plain",
        blocks=[("Unsupported document content longer than twenty chars.", 1, None)],
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/compare",
            headers=_hdr(admin["access_token"]),
            json={
                "source_document_id": str(big_a_doc),
                "source_version_id": str(big_a_ver),
                "target_document_id": str(bad_doc),
                "target_version_id": str(bad_ver),
            },
        ).status_code
        == 422
    )
    unready_doc, unready_ver = _seed_version(
        SessionLocal, ws_id, title="Pending", processing_status=ProcessingStatus.QUEUED.value,
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/compare",
            headers=_hdr(admin["access_token"]),
            json={
                "source_document_id": str(big_a_doc),
                "source_version_id": str(big_a_ver),
                "target_document_id": str(unready_doc),
                "target_version_id": str(unready_ver),
            },
        ).status_code
        == 409
    )
    short_doc, short_ver = _seed_version(
        SessionLocal, ws_id, title="Short", blocks=[("tiny", 1, None)],
    )
    r_short = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/compare",
        headers=_hdr(admin["access_token"]),
        json={
            "source_document_id": str(big_a_doc),
            "source_version_id": str(big_a_ver),
            "target_document_id": str(short_doc),
            "target_version_id": str(short_ver),
        },
    )
    assert r_short.status_code == 200
    assert r_short.json()["sufficient_content"] is False

    # Invalid Gemini response -> 502 LLM_INVALID_RESPONSE
    small_a, small_av = _seed_version(SessionLocal, ws_id, title="SA", blocks=[("Fee is $1000 USD payable monthly.", 1, None)])
    small_b, small_bv = _seed_version(SessionLocal, ws_id, title="SB", blocks=[("Fee is $2000 USD payable monthly.", 1, None)])

    class _BadModels:
        def generate_content(self, **kwargs):
            return SimpleNamespace(text="{broken json")

    m63_env["app"].dependency_overrides[get_llm_provider] = lambda: GeminiLLMProvider(
        model="gemini-3.5-flash-lite",
        client=SimpleNamespace(models=_BadModels()),
        sleep_fn=lambda _: None,
    )
    r_bad = client.post(
        f"/api/v1/workspaces/{ws_id}/documents/compare",
        headers=_hdr(admin["access_token"]),
        json={
            "source_document_id": str(small_a),
            "source_version_id": str(small_av),
            "target_document_id": str(small_b),
            "target_version_id": str(small_bv),
        },
    )
    assert r_bad.status_code == 502
    assert r_bad.json()["detail"]["code"] == "LLM_INVALID_RESPONSE"

    # local_only residency blocks Gemini -> 409
    with SessionLocal() as db:
        ws = db.get(Workspace, ws_id)
        ws.data_residency_policy = "local_only"
        db.commit()

    called = {"flag": False}

    class _BoomModels:
        def generate_content(self, **kwargs):
            called["flag"] = True
            raise AssertionError("Gemini must not be called on local_only workspace!")

    m63_env["app"].dependency_overrides[get_llm_provider] = lambda: GeminiLLMProvider(
        model="gemini-3.5-flash-lite",
        client=SimpleNamespace(models=_BoomModels()),
    )
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/compare",
            headers=_hdr(admin["access_token"]),
            json={
                "source_document_id": str(small_a),
                "source_version_id": str(small_av),
                "target_document_id": str(small_b),
                "target_version_id": str(small_bv),
            },
        ).status_code
        == 409
    )
    assert called["flag"] is False

    m63_env["app"].dependency_overrides.pop(get_llm_provider, None)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    clear_settings_cache()
    assert (
        client.post(
            f"/api/v1/workspaces/{ws_id}/documents/compare",
            headers=_hdr(admin["access_token"]),
            json={
                "source_document_id": str(small_a),
                "source_version_id": str(small_av),
                "target_document_id": str(small_b),
                "target_version_id": str(small_bv),
            },
        ).status_code
        == 409
    )
