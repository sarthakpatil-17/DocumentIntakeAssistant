from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from app.api.deps import get_client_ip
from app.core.config import Settings, clear_settings_cache
from app.main import create_app
from app.worker.celery_app import _validate_worker_production_config, create_celery_app


def _valid_prod_settings(**overrides) -> Settings:
    params = dict(
        _env_file=None,
        app_env="production",
        debug=False,
        jwt_secret_key="x" * 48,
        database_url="postgresql+psycopg://app:pass@db.internal:5432/documind",
        redis_url="rediss://:pass@redis.internal:6379/0",
        refresh_cookie_secure=True,
        cors_allowed_origins=["https://app.documind.example"],
        storage_bucket="documind-prod-bucket",
        storage_use_iam=True,
        llm_provider="mock",
        embedding_provider="mock",
    )
    params.update(overrides)
    return Settings(**params)


def test_prod_rejects_empty_http_and_localhost_cors_origins():
    with pytest.raises(RuntimeError, match="CORS_ALLOWED_ORIGINS"):
        _valid_prod_settings(cors_allowed_origins=[]).validate_production_config()

    with pytest.raises(RuntimeError, match="HTTPS"):
        _valid_prod_settings(cors_allowed_origins=["http://app.documind.example"]).validate_production_config()

    for local_origin in ("https://localhost:5173", "https://127.0.0.1:5173", "https://[::1]:5173"):
        with pytest.raises(RuntimeError, match="localhost"):
            _valid_prod_settings(cors_allowed_origins=[local_origin]).validate_production_config()


def test_prod_rejects_missing_storage_creds_when_iam_disabled():
    with pytest.raises(RuntimeError, match="STORAGE_ACCESS_KEY"):
        _valid_prod_settings(
            storage_use_iam=False,
            storage_access_key=None,
            storage_secret_key=None,
        ).validate_production_config()

    # Valid when explicit keys are provided
    _valid_prod_settings(
        storage_use_iam=False,
        storage_access_key="prod-access-key",
        storage_secret_key="prod-secret-key",
    ).validate_production_config()


def test_prod_rejects_trust_proxy_headers_without_trusted_proxy_ips():
    with pytest.raises(RuntimeError, match="TRUSTED_PROXY_IPS"):
        _valid_prod_settings(
            trust_proxy_headers=True,
            trusted_proxy_ips=[],
        ).validate_production_config()

    _valid_prod_settings(
        trust_proxy_headers=True,
        trusted_proxy_ips=["10.0.0.0/8", "127.0.0.1"],
    ).validate_production_config()


def test_trusted_proxy_ips_parses_comma_separated_and_json():
    s1 = Settings(_env_file=None, trusted_proxy_ips="10.0.0.1, 172.16.0.0/12")  # type: ignore[arg-type]
    assert s1.trusted_proxy_ips == ["10.0.0.1", "172.16.0.0/12"]

    s2 = Settings(_env_file=None, trusted_proxy_ips='["127.0.0.1", "10.0.0.0/8"]')  # type: ignore[arg-type]
    assert s2.trusted_proxy_ips == ["127.0.0.1", "10.0.0.0/8"]


def test_get_client_ip_only_trusts_xff_from_configured_proxy_peers(monkeypatch):
    monkeypatch.setenv("TRUST_PROXY_HEADERS", "true")
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "10.0.0.0/8,127.0.0.1")
    clear_settings_cache()
    try:
        trusted_req = SimpleNamespace(
            client=SimpleNamespace(host="10.2.3.4"),
            headers={"x-forwarded-for": "203.0.113.42, 10.2.3.4"},
        )
        assert get_client_ip(trusted_req) == "203.0.113.42"  # type: ignore[arg-type]

        untrusted_req = SimpleNamespace(
            client=SimpleNamespace(host="198.51.100.7"),
            headers={"x-forwarded-for": "203.0.113.99"},
        )
        assert get_client_ip(untrusted_req) == "198.51.100.7"  # type: ignore[arg-type]

        malformed_req = SimpleNamespace(
            client=SimpleNamespace(host="10.2.3.4"),
            headers={"x-forwarded-for": "not-an-ip"},
        )
        assert get_client_ip(malformed_req) == "10.2.3.4"  # type: ignore[arg-type]
    finally:
        clear_settings_cache()


def test_openapi_docs_disabled_in_production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DEBUG", "false")
    monkeypatch.setenv("JWT_SECRET_KEY", "p" * 48)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://app:pass@db.internal:5432/documind")
    monkeypatch.setenv("REDIS_URL", "rediss://:pass@redis.internal:6379/0")
    monkeypatch.setenv("REFRESH_COOKIE_SECURE", "true")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", '["https://app.documind.example"]')
    monkeypatch.setenv("STORAGE_BUCKET", "documind-prod")
    monkeypatch.setenv("STORAGE_USE_IAM", "true")
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    clear_settings_cache()
    try:
        app = create_app()
        client = TestClient(app)
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
        assert client.get("/openapi.json").status_code == 404
        assert client.get("/health/live").status_code == 200
        assert app.openapi_url is None
    finally:
        clear_settings_cache()


def test_celery_startup_validates_production_config(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DEBUG", "true")
    monkeypatch.setenv("JWT_SECRET_KEY", "short")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", '["http://localhost:5173"]')
    clear_settings_cache()
    try:
        with pytest.raises(RuntimeError, match="Invalid production configuration"):
            create_celery_app()
        with pytest.raises(RuntimeError, match="Invalid production configuration"):
            _validate_worker_production_config()
    finally:
        clear_settings_cache()


def test_celery_setup_logging_uses_json_formatter():
    from app.worker.celery_app import _configure_celery_json_logging

    with patch("app.worker.celery_app.configure_logging") as mock_cfg:
        _configure_celery_json_logging()
    mock_cfg.assert_called_once()
