from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import jwt
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_storage_service
from app.core.config import Settings, clear_settings_cache
from app.core.database import Base, get_db, reset_db_engine_cache
from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    hash_refresh_token,
    verify_password,
)
from app.db.models import AuditLog, RefreshToken, install_sqlite_audit_immutability_triggers
from app.main import create_app
from app.services.audit import sanitize_audit_metadata
from app.services.storage import (
    InMemoryStorageService,
    StorageAccessError,
    assert_key_in_workspace,
    build_workspace_object_key,
    validate_upload_file_metadata,
)
from app.worker.celery_app import celery_app, worker_ping


TEST_JWT_SECRET = "test-secret-key-with-more-than-32-characters-for-m1!"


@pytest.fixture()
def m1_env(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "m1_test.db"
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

    client = TestClient(app)
    yield {
        "client": client,
        "engine": engine,
        "session_factory": TestingSession,
        "storage": storage,
        "db_url": db_url,
    }

    app.dependency_overrides.clear()
    engine.dispose()
    reset_db_engine_cache()
    clear_settings_cache()


def _register_user(client: TestClient, email: str, full_name: str, password: str = "StrongPass123!"):
    res = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": password,
            "full_name": full_name,
            "workspace_name": f"{full_name} Space",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _auth_header(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


# ---------------------------------------------------------------------------
# Migrations & Database Connectivity
# ---------------------------------------------------------------------------
def test_alembic_upgrade_downgrade_upgrade_cycle(tmp_path: Path):
    backend_dir = Path(__file__).resolve().parents[1]
    db_file = tmp_path / "alembic_cycle.db"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file}")

    command.upgrade(cfg, "head")
    engine = create_engine(f"sqlite:///{db_file}")
    with engine.connect() as conn:
        tables = {
            row[0]
            for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
        }
    expected = {
        "workspaces",
        "users",
        "workspace_memberships",
        "refresh_tokens",
        "documents",
        "document_versions",
        "audit_logs",
    }
    assert expected.issubset(tables)
    # Full head now includes M2 (pages/blocks) and M3 (document_chunks).
    assert {"document_pages", "document_blocks", "document_chunks"}.issubset(tables)

    command.downgrade(cfg, "base")
    with engine.connect() as conn:
        tables_after_down = {
            row[0]
            for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
        }
    assert expected.isdisjoint(tables_after_down)

    command.upgrade(cfg, "head")
    engine.dispose()


# ---------------------------------------------------------------------------
# Password Hashing & JWT Security
# ---------------------------------------------------------------------------
def test_argon2id_password_hashing():
    hashed = hash_password("MySecureLegalPass!9")
    assert hashed.startswith("$argon2id$")
    assert verify_password("MySecureLegalPass!9", hashed) is True
    assert verify_password("wrong-password", hashed) is False
    assert verify_password("", hashed) is False
    with pytest.raises(ValueError):
        hash_password("")


def test_jwt_create_decode_expiration_and_secret_validation():
    settings = Settings(_env_file=None, jwt_secret_key=TEST_JWT_SECRET)
    user_id = uuid4()
    token, expires_in = create_access_token(user_id, settings=settings)
    assert expires_in == settings.access_token_expire_minutes * 60

    payload = decode_access_token(token, settings=settings)
    assert payload["sub"] == str(user_id)
    assert payload["type"] == "access"

    expired_token, _ = create_access_token(
        user_id, settings=settings, expires_delta=timedelta(seconds=-5)
    )
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_access_token(expired_token, settings=settings)

    short_secret_settings = Settings(_env_file=None, jwt_secret_key="too-short")
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        create_access_token(user_id, settings=short_secret_settings)


# ---------------------------------------------------------------------------
# Auth Flow, Refresh Rotation, Reuse Detection & Logout
# ---------------------------------------------------------------------------
def test_auth_register_login_refresh_rotation_reuse_and_logout(m1_env):
    client = m1_env["client"]
    SessionLocal = m1_env["session_factory"]

    reg = _register_user(client, "alice@example.com", "Alice Counsel")
    assert reg["user"]["email"] == "alice@example.com"
    assert len(reg["workspaces"]) == 1
    assert reg["workspaces"][0]["role"] == "admin"

    # Duplicate registration rejected
    dup = client.post(
        "/api/v1/auth/register",
        json={"email": "ALICE@example.com", "password": "StrongPass123!", "full_name": "Alice Dup"},
    )
    assert dup.status_code == 409

    # Plaintext refresh token is never stored in DB
    raw_refresh_1 = reg["refresh_token"]
    with SessionLocal() as db:
        token_row = db.execute(select(RefreshToken)).scalar_one()
        assert token_row.token_hash != raw_refresh_1
        assert token_row.token_hash == hash_refresh_token(raw_refresh_1)

    # Wrong password rejected and audited
    bad_login = client.post(
        "/api/v1/auth/login",
        json={"email": "alice@example.com", "password": "WrongPassword!"},
    )
    assert bad_login.status_code == 401

    # Valid login works
    login = client.post(
        "/api/v1/auth/login",
        json={"email": "alice@example.com", "password": "StrongPass123!"},
    )
    assert login.status_code == 200
    access_2 = login.json()["access_token"]
    refresh_2 = login.json()["refresh_token"]

    # /me returns user + workspace
    me = client.get("/api/v1/auth/me", headers=_auth_header(access_2))
    assert me.status_code == 200
    assert me.json()["user"]["email"] == "alice@example.com"

    # Refresh rotation issues new pair and revokes old
    refreshed = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_2})
    assert refreshed.status_code == 200
    refresh_3 = refreshed.json()["refresh_token"]
    assert refresh_3 != refresh_2

    # Presenting revoked refresh_2 triggers reuse detection and revokes refresh_3 too!
    reuse = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_2})
    assert reuse.status_code == 401

    after_reuse = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_3})
    assert after_reuse.status_code == 401

    # Logout revokes current token
    logout_res = client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": raw_refresh_1},
        headers=_auth_header(access_2),
    )
    assert logout_res.status_code == 204
    revoked_attempt = client.post("/api/v1/auth/refresh", json={"refresh_token": raw_refresh_1})
    assert revoked_attempt.status_code == 401


# ---------------------------------------------------------------------------
# RBAC, Workspace Policy & Cross-Workspace Isolation (IDOR Protection)
# ---------------------------------------------------------------------------
def test_rbac_all_four_roles_and_workspace_isolation(m1_env):
    client = m1_env["client"]

    admin = _register_user(client, "admin@example.com", "Admin User")
    reviewer = _register_user(client, "reviewer@example.com", "Reviewer User")
    analyst = _register_user(client, "analyst@example.com", "Analyst User")
    viewer = _register_user(client, "viewer@example.com", "Viewer User")
    outsider = _register_user(client, "outsider@example.com", "Outsider User")

    ws_id = admin["workspaces"][0]["workspace_id"]
    outsider_ws_id = outsider["workspaces"][0]["workspace_id"]
    admin_hdr = _auth_header(admin["access_token"])
    reviewer_hdr = _auth_header(reviewer["access_token"])
    analyst_hdr = _auth_header(analyst["access_token"])
    viewer_hdr = _auth_header(viewer["access_token"])
    outsider_hdr = _auth_header(outsider["access_token"])

    # local_only workspace rejects cloud gemini provider
    bad_ws = client.post(
        "/api/v1/workspaces",
        headers=admin_hdr,
        json={"name": "Airgap", "data_residency_policy": "local_only", "default_llm_provider": "gemini"},
    )
    assert bad_ws.status_code == 400

    # Admin adds Reviewer, Analyst, Viewer
    for email, role in [
        ("reviewer@example.com", "reviewer"),
        ("analyst@example.com", "analyst"),
        ("viewer@example.com", "viewer"),
    ]:
        add = client.post(
            f"/api/v1/workspaces/{ws_id}/members",
            headers=admin_hdr,
            json={"email": email, "role": role},
        )
        assert add.status_code == 201, add.text

    # Cannot demote or remove last admin
    demote_last = client.patch(
        f"/api/v1/workspaces/{ws_id}/members/{admin['user']['id']}",
        headers=admin_hdr,
        json={"role": "reviewer"},
    )
    assert demote_last.status_code == 400
    remove_last = client.delete(
        f"/api/v1/workspaces/{ws_id}/members/{admin['user']['id']}",
        headers=admin_hdr,
    )
    assert remove_last.status_code == 400

    # Analyst creates document metadata (allowed)
    doc_payload = {
        "title": "Master Services Agreement",
        "document_type": "msa",
        "original_filename": "msa_draft.pdf",
        "mime_type": "application/pdf",
        "byte_size": 2048,
    }
    doc_res = client.post(f"/api/v1/workspaces/{ws_id}/documents", headers=analyst_hdr, json=doc_payload)
    assert doc_res.status_code == 201, doc_res.text
    doc_id = doc_res.json()["document"]["id"]
    ver_id = doc_res.json()["version"]["id"]
    assert doc_res.json()["version"]["storage_key"].startswith(f"workspaces/{ws_id}/documents/{doc_id}/")

    # Viewer cannot upload or delete
    assert (
        client.post(f"/api/v1/workspaces/{ws_id}/documents", headers=viewer_hdr, json=doc_payload).status_code
        == 403
    )
    assert client.delete(f"/api/v1/workspaces/{ws_id}/documents/{doc_id}", headers=viewer_hdr).status_code == 403
    # Analyst and Reviewer cannot delete documents or read audit logs
    assert client.delete(f"/api/v1/workspaces/{ws_id}/documents/{doc_id}", headers=analyst_hdr).status_code == 403
    assert (
        client.delete(f"/api/v1/workspaces/{ws_id}/documents/{doc_id}", headers=reviewer_hdr).status_code == 403
    )
    assert client.get(f"/api/v1/workspaces/{ws_id}/audit-logs", headers=reviewer_hdr).status_code == 403
    assert client.get(f"/api/v1/workspaces/{ws_id}/audit-logs", headers=analyst_hdr).status_code == 403
    assert client.get(f"/api/v1/workspaces/{ws_id}/audit-logs", headers=viewer_hdr).status_code == 403

    # Viewer CAN read documents and request presigned download URL
    assert client.get(f"/api/v1/workspaces/{ws_id}/documents", headers=viewer_hdr).status_code == 200
    dl = client.get(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/download-url",
        headers=viewer_hdr,
    )
    assert dl.status_code == 200
    assert dl.json()["expires_in"] <= 900

    # Cross-workspace isolation / IDOR negative tests (outsider gets 404 everywhere)
    assert client.get(f"/api/v1/workspaces/{ws_id}", headers=outsider_hdr).status_code == 404
    assert client.get(f"/api/v1/workspaces/{ws_id}/documents", headers=outsider_hdr).status_code == 404
    assert client.get(f"/api/v1/workspaces/{ws_id}/documents/{doc_id}", headers=outsider_hdr).status_code == 404
    assert (
        client.get(
            f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{ver_id}/download-url",
            headers=outsider_hdr,
        ).status_code
        == 404
    )
    assert client.get(f"/api/v1/workspaces/{ws_id}/audit-logs", headers=outsider_hdr).status_code == 404
    assert client.get(f"/api/v1/workspaces/{ws_id}/members", headers=outsider_hdr).status_code == 404
    # Outsider cannot fetch Admin's doc even via Outsider's own workspace URL
    assert (
        client.get(f"/api/v1/workspaces/{outsider_ws_id}/documents/{doc_id}", headers=outsider_hdr).status_code
        == 404
    )

    # Admin can delete doc and inspect audit logs
    assert client.delete(f"/api/v1/workspaces/{ws_id}/documents/{doc_id}", headers=admin_hdr).status_code == 204
    logs = client.get(f"/api/v1/workspaces/{ws_id}/audit-logs", headers=admin_hdr)
    assert logs.status_code == 200
    actions = {item["action"] for item in logs.json()["items"]}
    assert {
        "auth.register",
        "workspace.member_added",
        "document.upload_reserved",
        "document.download_url_issued",
        "document.deleted",
    }.issubset(actions)


# ---------------------------------------------------------------------------
# Append-Only Audit Log Enforcement & Metadata Allowlist
# ---------------------------------------------------------------------------
def test_audit_log_metadata_sanitization_and_db_immutability(m1_env):
    sanitized = sanitize_audit_metadata(
        {
            "new_role": "reviewer",
            "password": "leaked-password",
            "access_token": "leaked-jwt",
            "document_content": "confidential text",
            "email": "user@example.com",
        }
    )
    assert sanitized == {"new_role": "reviewer"}

    client = m1_env["client"]
    engine = m1_env["engine"]
    _register_user(client, "auditcheck@example.com", "Audit Check")

    with engine.connect() as conn:
        count = conn.execute(text("SELECT COUNT(*) FROM audit_logs")).scalar_one()
        assert count >= 1

        with pytest.raises(IntegrityError):
            conn.execute(text("UPDATE audit_logs SET action = 'tampered'"))
            conn.commit()

    with engine.connect() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(text("DELETE FROM audit_logs"))
            conn.commit()


# ---------------------------------------------------------------------------
# Storage Boundaries, Presign Limits & Celery Skeleton
# ---------------------------------------------------------------------------
def test_storage_workspace_isolation_and_upload_validation():
    ws_a = uuid4()
    ws_b = uuid4()
    doc_id = uuid4()
    storage = InMemoryStorageService()

    key_a = build_workspace_object_key(ws_a, doc_id, 1, "../../evil contract.pdf")
    assert key_a.startswith(f"workspaces/{ws_a}/documents/{doc_id}/v1/")
    assert ".." not in key_a

    storage.put_object(
        workspace_id=ws_a,
        object_key=key_a,
        data=b"%PDF-1.4 sample",
        content_type="application/pdf",
    )
    assert storage.get_object_metadata(workspace_id=ws_a, object_key=key_a)["content_length"] == 15

    # Cross-workspace storage access blocked
    with pytest.raises(StorageAccessError):
        assert_key_in_workspace(ws_b, key_a)
    with pytest.raises(StorageAccessError):
        storage.get_object_metadata(workspace_id=ws_b, object_key=key_a)
    with pytest.raises(StorageAccessError):
        storage.generate_presigned_get_url(workspace_id=ws_b, object_key=key_a)
    with pytest.raises(StorageAccessError):
        storage.delete_object(workspace_id=ws_b, object_key=key_a)

    # Path traversal blocked
    with pytest.raises(StorageAccessError):
        assert_key_in_workspace(ws_a, f"workspaces/{ws_a}/../{ws_b}/secret.pdf")

    # Upload metadata validation
    assert validate_upload_file_metadata("contract.pdf", "application/pdf", 1024, 10_000) == ".pdf"
    with pytest.raises(ValueError, match="pdf and .docx"):
        validate_upload_file_metadata("malware.exe", "application/octet-stream", 100, 10_000)
    with pytest.raises(ValueError, match="MIME type"):
        validate_upload_file_metadata("fake.pdf", "text/plain", 100, 10_000)
    with pytest.raises(ValueError, match="maximum allowed size"):
        validate_upload_file_metadata("huge.pdf", "application/pdf", 50_000, 10_000)

    # Presigned URL expiry capped
    with pytest.raises(ValueError, match="between 1 and 900"):
        storage.generate_presigned_get_url(workspace_id=ws_a, object_key=key_a, expires_in=3600)


def test_health_probes_and_celery_skeleton(m1_env):
    client = m1_env["client"]
    assert client.get("/health/live").status_code == 200
    ready = client.get("/health/ready")
    # Redis is intentionally unconfigured in unit test fixture -> 503 with structured checks
    assert ready.status_code == 503
    assert ready.json()["checks"]["database"] == "ok"
    assert ready.json()["checks"]["storage"] == "ok"

    assert "documind.health.ping" in celery_app.tasks
    assert worker_ping() == {"status": "ok"}


def test_celery_kombu_redis_transport_version_compatibility():
    """Guard against kombu VersionMismatch on Redis transport startup."""
    from kombu.transport.redis import Channel
    import redis

    assert redis.VERSION >= (6, 4, 0), f"Expected redis-py >= 6.4.0, got {redis.__version__}"
    assert redis.VERSION < (9, 0, 0), f"Expected redis-py < 9.0.0, got {redis.__version__}"
    # Exercise Kombu's runtime Redis version guard directly without opening a socket.
    client_cls = Channel._get_client(type("Stub", (), {"global_keyprefix": None})())
    assert client_cls is redis.Redis


def test_s3_storage_missing_object_and_sse_behavior():
    """Regression test: translate S3 NoSuchKey/404 to FileNotFoundError and set AES256 only on AWS S3."""
    import io
    from botocore.exceptions import ClientError
    from app.services.storage import S3CompatibleStorageService

    ws_id = uuid4()
    key = build_workspace_object_key(ws_id, uuid4(), 1, "sample.pdf")
    captured_puts: list[dict] = []

    class _FakeS3Client:
        def put_object(self, **kwargs):
            captured_puts.append(kwargs)

        def get_object(self, **kwargs):
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "Not found"}}, "GetObject")

        def head_object(self, **kwargs):
            raise ClientError({"Error": {"Code": "404", "Message": "Not found"}}, "HeadObject")

    aws_settings = Settings(
        _env_file=None,
        storage_bucket="documind-test",
        storage_endpoint_url=None,
        storage_use_iam=False,
        storage_access_key="dummy",
        storage_secret_key="dummy",
    )
    svc_aws = S3CompatibleStorageService(aws_settings)
    svc_aws.client = _FakeS3Client()

    svc_aws.put_object(workspace_id=ws_id, object_key=key, data=b"%PDF", content_type="application/pdf")
    svc_aws.put_object_stream(
        workspace_id=ws_id, object_key=key, stream=io.BytesIO(b"%PDF"), content_type="application/pdf"
    )
    assert captured_puts[0]["ServerSideEncryption"] == "AES256"
    assert captured_puts[1]["ServerSideEncryption"] == "AES256"

    with pytest.raises(FileNotFoundError):
        next(svc_aws.iter_object_chunks(workspace_id=ws_id, object_key=key))
    with pytest.raises(FileNotFoundError):
        svc_aws.get_object_metadata(workspace_id=ws_id, object_key=key)

    custom_settings = Settings(
        _env_file=None,
        storage_bucket="documind-test",
        storage_endpoint_url="http://seaweedfs:8333",
        storage_use_iam=False,
        storage_access_key="dummy",
        storage_secret_key="dummy",
    )
    svc_local = S3CompatibleStorageService(custom_settings)
    svc_local.client = _FakeS3Client()
    svc_local.put_object_stream(
        workspace_id=ws_id, object_key=key, stream=io.BytesIO(b"%PDF"), content_type="application/pdf"
    )
    assert "ServerSideEncryption" not in captured_puts[2]
