from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, clear_settings_cache
from app.core.database import Base, get_db
from app.core.rate_limit import auth_rate_limiter
from app.db.models import install_sqlite_audit_immutability_triggers
from app.main import create_app
from app.services.llm_service import GeminiLLMProvider
from app.services.session_manager import SessionManager
from app.services.storage import S3CompatibleStorageService


TEST_JWT_SECRET = "m7-test-secret-key-at-least-32-characters-long"


@pytest.fixture()
def m7_app(monkeypatch):
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("JWT_SECRET_KEY", TEST_JWT_SECRET)
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("REDIS_URL", "")
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    monkeypatch.setenv("AUTH_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("AUTH_LOGIN_RATE_LIMIT", "3")
    monkeypatch.setenv("TRUST_PROXY_HEADERS", "false")
    clear_settings_cache()
    auth_rate_limiter.reset()

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    install_sqlite_audit_immutability_triggers(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    app = create_app()

    def _override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    yield app
    app.dependency_overrides.clear()
    engine.dispose()
    auth_rate_limiter.reset()
    clear_settings_cache()


def test_production_config_rejects_unsafe_defaults():
    unsafe = Settings(
        _env_file=None,
        app_env="production",
        debug=True,
        jwt_secret_key="short",
        database_url="",
        redis_url="",
        refresh_cookie_secure=False,
        cors_allowed_origins=["*"],
    )
    with pytest.raises(RuntimeError) as exc_info:
        unsafe.validate_production_config()
    msg = str(exc_info.value)
    assert "DEBUG" in msg
    assert "JWT_SECRET_KEY" in msg
    assert "DATABASE_URL" in msg
    assert "REDIS_URL" in msg
    assert "REFRESH_COOKIE_SECURE" in msg
    assert "CORS_ALLOWED_ORIGINS" in msg


def test_production_config_accepts_hardened_settings():
    safe = Settings(
        _env_file=None,
        app_env="production",
        debug=False,
        jwt_secret_key="a" * 48,
        database_url="postgresql+psycopg://app:pass@db:5432/documind",
        redis_url="redis://redis:6379/0",
        refresh_cookie_secure=True,
        cors_allowed_origins=["https://app.documind.example"],
        storage_bucket="documind-prod",
        storage_use_iam=True,
        llm_provider="mock",
        embedding_provider="mock",
    )
    safe.validate_production_config()


def test_jwt_algorithm_rejects_none_and_asymmetric():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_algorithm="none")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_algorithm="RS256")  # type: ignore[arg-type]


def test_security_headers_and_request_id_present(m7_app):
    client = TestClient(m7_app)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert resp.headers["X-Request-ID"].startswith("req_")


def test_unhandled_exception_returns_safe_json_without_trace_or_secret(m7_app):
    @m7_app.get("/_m7_boom")
    def _boom():
        raise RuntimeError("SUPER_SECRET_DB_PASSWORD_LEAK")

    client = TestClient(m7_app, raise_server_exceptions=False)
    resp = client.get("/_m7_boom")
    assert resp.status_code == 500
    body = resp.json()
    assert body["detail"] == "An internal server error occurred."
    assert body["request_id"].startswith("req_")
    assert "SUPER_SECRET_DB_PASSWORD_LEAK" not in resp.text
    assert "Traceback" not in resp.text


def test_auth_login_rate_limit_enforced_and_ignores_spoofed_xff(m7_app):
    client = TestClient(m7_app)
    for i in range(3):
        resp = client.post(
            "/api/v1/auth/login",
            json={"email": "nobody@example.com", "password": "wrong-password"},
            headers={"X-Forwarded-For": f"198.51.100.{i + 1}"},
        )
        assert resp.status_code == 401

    limited = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "wrong-password"},
        headers={"X-Forwarded-For": "198.51.100.99"},
    )
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) >= 1


def test_refresh_invalid_token_deletes_cookie(m7_app):
    client = TestClient(m7_app)
    resp = client.post("/api/v1/auth/refresh", json={"refresh_token": "does-not-exist"})
    assert resp.status_code == 401
    set_cookie = resp.headers.get("set-cookie", "")
    assert "documind_refresh_token=" in set_cookie
    assert "Max-Age=0" in set_cookie or "expires=" in set_cookie.lower()


def test_health_ready_closes_redis_client_on_error(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("REDIS_URL", "redis://unreachable:6379/0")
    monkeypatch.setenv("STORAGE_BUCKET", "")
    clear_settings_cache()

    fake_client = MagicMock()
    fake_client.ping.side_effect = ConnectionError("down")

    app = create_app()
    client = TestClient(app)
    with patch("redis.from_url", return_value=fake_client) as from_url:
        resp = client.get("/health/ready")

    assert resp.status_code == 503
    assert resp.json()["checks"]["redis"] == "error:ConnectionError"
    from_url.assert_called_once()
    fake_client.close.assert_called_once()
    clear_settings_cache()


def test_gemini_llm_extract_retries_on_429_and_honors_retry_delay():
    sleeps: list[float] = []
    calls = {"n": 0}

    class _RateLimitErr(Exception):
        code = 429

        def __str__(self) -> str:
            return "RESOURCE_EXHAUSTED retry in 2.5s"

    class _FakeModels:
        def generate_content(self, **_kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise _RateLimitErr()
            return SimpleNamespace(
                text='{"needs_clarification": false, "clarification_question": null, "updates": {"full_name": "Ada Lovelace"}}'
            )

    provider = GeminiLLMProvider(
        model="gemini-3.5-flash-lite",
        client=SimpleNamespace(models=_FakeModels()),
        max_retries=2,
        base_backoff_seconds=0.5,
        sleep_fn=sleeps.append,
    )
    res = provider.extract("My name is Ada Lovelace")
    assert res.updates.full_name == "Ada Lovelace"
    assert calls["n"] == 2
    assert sleeps == [2.5]


def test_session_manager_bounds_in_memory_sessions():
    mgr = SessionManager(max_sessions=2)
    s1 = mgr.create_session()
    s2 = mgr.create_session()
    s3 = mgr.create_session()
    with pytest.raises(KeyError):
        mgr.get_session(s1)
    assert mgr.get_session(s2) is not None
    assert mgr.get_session(s3) is not None


def test_storage_service_sets_bounded_timeouts():
    settings = Settings(
        _env_file=None,
        storage_bucket="test-bucket",
        storage_endpoint_url="http://localhost:8333",
        storage_access_key="key",
        storage_secret_key="secret",
        storage_connect_timeout_seconds=4,
        storage_read_timeout_seconds=15,
    )
    svc = S3CompatibleStorageService(settings)
    assert svc.client.meta.config.connect_timeout == 4
    assert svc.client.meta.config.read_timeout == 15
    assert svc.client.meta.config.retries == {"total_max_attempts": 2, "mode": "standard"}
