from fastapi.testclient import TestClient
import pytest

from app.core.config import Settings, clear_settings_cache
from app.main import create_app


PROD_ORIGIN = "https://documind-ai-three-indol.vercel.app"
LOCAL_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
)
AUTH_PATHS = (
    "/api/v1/auth/login",
    "/api/v1/auth/register",
    "/api/v1/auth/refresh",
)
ALLOWED_ORIGINS_JSON = (
    '["http://localhost:5173","http://127.0.0.1:5173",'
    '"http://localhost:3000",'
    '"https://documind-ai-three-indol.vercel.app"]'
)


@pytest.fixture()
def cors_client(monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", ALLOWED_ORIGINS_JSON)
    clear_settings_cache()
    try:
        app = create_app()
        yield TestClient(app)
    finally:
        clear_settings_cache()


@pytest.mark.parametrize("path", AUTH_PATHS)
def test_cors_preflight_allows_production_origin_for_auth_endpoints(cors_client, path):
    response = cors_client.options(
        path,
        headers={
            "Origin": PROD_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type, ngrok-skip-browser-warning",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == PROD_ORIGIN
    assert response.headers["access-control-allow-origin"] != "*"
    assert response.headers["access-control-allow-credentials"] == "true"
    assert "Origin" in response.headers.get("vary", "")

    allowed_methods = {
        m.strip() for m in response.headers["access-control-allow-methods"].split(",")
    }
    assert {"GET", "POST", "PATCH", "DELETE", "OPTIONS"} == allowed_methods
    assert "PUT" not in allowed_methods

    allowed_headers = {
        h.strip().lower() for h in response.headers["access-control-allow-headers"].split(",")
    }
    assert {
        "authorization",
        "content-type",
        "x-request-id",
        "ngrok-skip-browser-warning",
    }.issubset(allowed_headers)

    # Security and tracing headers remain attached via outer middleware.
    assert response.headers["x-request-id"].startswith("req_")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"


@pytest.mark.parametrize("origin", LOCAL_ORIGINS)
@pytest.mark.parametrize("path", AUTH_PATHS)
def test_cors_preflight_allows_localhost_origins(cors_client, origin, path):
    response = cors_client.options(
        path,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers["access-control-allow-credentials"] == "true"


@pytest.mark.parametrize(
    "origin",
    (
        "https://evil.example",
        "https://documind-ai-three-indol.vercel.app.evil.example",
        "http://documind-ai-three-indol.vercel.app",
    ),
)
@pytest.mark.parametrize("path", AUTH_PATHS)
def test_cors_preflight_rejects_unapproved_origins(cors_client, origin, path):
    response = cors_client.options(
        path,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_cors_preflight_allows_ngrok_header_for_document_list_get(cors_client):
    response = cors_client.options(
        "/api/v1/workspaces/00000000-0000-0000-0000-000000000000/documents",
        headers={
            "Origin": PROD_ORIGIN,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization, ngrok-skip-browser-warning",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == PROD_ORIGIN
    assert response.headers["access-control-allow-credentials"] == "true"
    allowed_headers = {
        h.strip().lower() for h in response.headers["access-control-allow-headers"].split(",")
    }
    assert {"authorization", "ngrok-skip-browser-warning"}.issubset(allowed_headers)


def test_cors_preflight_rejects_disallowed_header(cors_client):
    response = cors_client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": PROD_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "X-Unexpected-Header",
        },
    )

    assert response.status_code == 400


def test_cors_simple_get_health_headers(cors_client):
    allowed = cors_client.get("/health", headers={"Origin": PROD_ORIGIN})
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == PROD_ORIGIN
    assert allowed.headers["access-control-allow-credentials"] == "true"

    rejected = cors_client.get("/health", headers={"Origin": "https://evil.example"})
    assert rejected.status_code == 200
    assert "access-control-allow-origin" not in rejected.headers


def test_production_config_accepts_exact_vercel_origin():
    settings = Settings(
        _env_file=None,
        app_env="production",
        debug=False,
        jwt_secret_key="p" * 48,
        database_url="postgresql+psycopg://app:pass@db.internal:5432/documind",
        redis_url="rediss://:pass@redis.internal:6379/0",
        refresh_cookie_secure=True,
        cors_allowed_origins=[PROD_ORIGIN],
        storage_bucket="documind-prod",
        storage_use_iam=True,
        llm_provider="mock",
        embedding_provider="mock",
    )
    settings.validate_production_config()
