from functools import lru_cache
from typing import Literal, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed runtime configuration loaded from environment and optional .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "DocuMind AI API"
    app_version: str = "0.2.0-m1"
    app_env: Literal["development", "testing", "staging", "production"] = "development"
    debug: bool = False
    log_level: str = "INFO"

    cors_allowed_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ]
    )

    # Database (required for M1 /api/v1 endpoints; empty default allows M0 mock-only startup)
    database_url: str = ""
    db_echo: bool = False
    db_pool_size: int = 5
    db_max_overflow: int = 10

    # Redis & Celery
    redis_url: str = ""
    celery_broker_url: str = ""
    celery_result_backend: str = ""

    # Authentication & JWT (no hardcoded secret; must be >= 32 chars when issuing/verifying tokens)
    jwt_secret_key: str = ""
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7
    refresh_cookie_name: str = "documind_refresh_token"
    refresh_cookie_secure: bool = False
    refresh_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    allow_public_registration: bool = True

    # Object Storage (SeaweedFS S3 gateway locally / AWS S3 in cloud)
    storage_endpoint_url: Optional[str] = None
    storage_bucket: str = "documind-artifacts"
    storage_region: str = "us-east-1"
    storage_access_key: Optional[str] = None
    storage_secret_key: Optional[str] = None
    storage_use_iam: bool = False
    storage_presign_expire_seconds: int = 300
    storage_max_upload_bytes: int = 26_214_400  # 25 MB

    # LLM provider configuration.
    # Defaults to "mock" so local development and tests never require cloud keys.
    # Release 1 supports "mock" and "gemini". Ollama is deferred to Release 2.
    llm_provider: Literal["mock", "gemini"] = "mock"
    llm_model: str = "gemini-2.5-flash"
    gemini_api_key: Optional[str] = None

    # Embedding configuration (intended target; permanent vector migration blocked
    # until live gemini-embedding-001 768-dim verification completes).
    embedding_provider: Literal["mock", "gemini"] = "mock"
    embedding_model: str = "gemini-embedding-001"
    embedding_dimension: int = 768
    embedding_doc_task_type: str = "RETRIEVAL_DOCUMENT"
    embedding_query_task_type: str = "RETRIEVAL_QUERY"

    @property
    def effective_celery_broker_url(self) -> str:
        return self.celery_broker_url or self.redis_url

    @property
    def effective_celery_result_backend(self) -> str:
        return self.celery_result_backend or self.redis_url

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> list[str]:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                import json

                parsed = json.loads(stripped)
                if not isinstance(parsed, list):
                    raise ValueError("CORS_ALLOWED_ORIGINS JSON must be a list.")
                return [str(item).strip() for item in parsed if str(item).strip()]
            return [origin.strip() for origin in stripped.split(",") if origin.strip()]
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        raise ValueError("Invalid CORS_ALLOWED_ORIGINS format.")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()


def clear_settings_cache() -> None:
    """Clear cached settings (useful for tests modifying environment variables)."""
    get_settings.cache_clear()
