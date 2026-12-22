from functools import lru_cache
from typing import Annotated, Literal, Optional
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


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

    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(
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
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7
    refresh_cookie_name: str = "documind_refresh_token"
    refresh_cookie_secure: bool = False
    refresh_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    allow_public_registration: bool = True

    # Auth rate limiting (fixed window per client IP; Redis-backed with in-memory fallback)
    auth_rate_limit_enabled: bool = True
    auth_login_rate_limit: int = Field(default=20, ge=1)
    auth_register_rate_limit: int = Field(default=10, ge=1)
    auth_refresh_rate_limit: int = Field(default=60, ge=1)
    trust_proxy_headers: bool = False
    trusted_proxy_ips: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # Object Storage (SeaweedFS S3 gateway locally / AWS S3 in cloud)
    storage_endpoint_url: Optional[str] = None
    storage_bucket: str = "documind-artifacts"
    storage_region: str = "us-east-1"
    storage_access_key: Optional[str] = None
    storage_secret_key: Optional[str] = None
    storage_use_iam: bool = False
    storage_presign_expire_seconds: int = 300
    storage_max_upload_bytes: int = 26_214_400  # 25 MB
    storage_connect_timeout_seconds: int = Field(default=5, ge=1, le=60)
    storage_read_timeout_seconds: int = Field(default=30, ge=1, le=300)

    # Document parsing & OCR configuration (Milestone 2)
    max_page_count: int = 200
    ocr_enabled: bool = True
    ocr_primary_engine: Literal["rapidocr", "tesseract"] = "rapidocr"
    ocr_fallback_engine: Literal["tesseract", "none"] = "tesseract"
    ocr_min_chars_per_page: int = 50
    docling_soft_timeout_seconds: int = 180
    docling_hard_timeout_seconds: int = 210
    parse_max_auto_retries: int = 2
    stale_processing_minutes: int = 10

    # LLM provider configuration.
    # Defaults to "mock" so local development and tests never require cloud keys.
    # Release 1 supports "mock" and "gemini". Ollama is deferred to Release 2.
    llm_provider: Literal["mock", "gemini"] = "mock"
    llm_model: str = "gemini-3.5-flash-lite"
    gemini_api_key: Optional[str] = None
    gemini_timeout_seconds: float = Field(default=60.0, gt=0.0, le=300.0)

    # Embedding configuration (intended target; permanent vector migration blocked
    # until live gemini-embedding-001 768-dim verification completes).
    embedding_provider: Literal["mock", "gemini"] = "mock"
    embedding_model: str = "gemini-embedding-001"
    embedding_dimension: int = 768
    embedding_doc_task_type: str = "RETRIEVAL_DOCUMENT"
    embedding_query_task_type: str = "RETRIEVAL_QUERY"
    auto_index_after_parse: bool = False

    @property
    def effective_celery_broker_url(self) -> str:
        return self.celery_broker_url or self.redis_url

    @property
    def effective_celery_result_backend(self) -> str:
        return self.celery_result_backend or self.redis_url

    @field_validator("cors_allowed_origins", "trusted_proxy_ips", mode="before")
    @classmethod
    def parse_string_list(cls, value: object) -> list[str]:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                import json

                parsed = json.loads(stripped)
                if not isinstance(parsed, list):
                    raise ValueError("List setting JSON must be a list.")
                return [str(item).strip() for item in parsed if str(item).strip()]
            return [item.strip() for item in stripped.split(",") if item.strip()]
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        raise ValueError("Invalid list setting format.")

    def validate_production_config(self) -> None:
        """Fail fast on unsafe development defaults when APP_ENV=production."""
        if self.app_env != "production":
            return

        issues: list[str] = []
        if self.debug:
            issues.append("DEBUG must be false in production.")
        if not self.jwt_secret_key or len(self.jwt_secret_key) < 32:
            issues.append("JWT_SECRET_KEY must be at least 32 characters in production.")
        if not self.database_url:
            issues.append("DATABASE_URL must be configured in production.")
        if not self.redis_url:
            issues.append("REDIS_URL must be configured in production.")
        if not self.refresh_cookie_secure:
            issues.append("REFRESH_COOKIE_SECURE must be true in production.")
        if self.refresh_cookie_samesite == "none" and not self.refresh_cookie_secure:
            issues.append("REFRESH_COOKIE_SAMESITE=none requires REFRESH_COOKIE_SECURE=true.")
        if not self.cors_allowed_origins:
            issues.append("CORS_ALLOWED_ORIGINS must list explicit HTTPS origins in production.")
        elif "*" in self.cors_allowed_origins:
            issues.append("CORS_ALLOWED_ORIGINS cannot contain '*' when credentials are allowed.")
        else:
            local_hosts = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}
            for origin in self.cors_allowed_origins:
                parsed = urlparse(origin)
                hostname = (parsed.hostname or "").lower()
                if parsed.scheme != "https" or not hostname:
                    issues.append("CORS_ALLOWED_ORIGINS must use explicit HTTPS origins in production.")
                    break
                if hostname in local_hosts:
                    issues.append("CORS_ALLOWED_ORIGINS cannot include localhost origins in production.")
                    break
        if self.trust_proxy_headers and not self.trusted_proxy_ips:
            issues.append(
                "TRUSTED_PROXY_IPS must be configured when TRUST_PROXY_HEADERS=true in production."
            )
        if not self.storage_bucket:
            issues.append("STORAGE_BUCKET must be configured in production.")
        elif not self.storage_use_iam and (not self.storage_access_key or not self.storage_secret_key):
            issues.append(
                "STORAGE_ACCESS_KEY and STORAGE_SECRET_KEY must be configured when STORAGE_USE_IAM=false."
            )
        if self.llm_provider == "gemini" and not self.gemini_api_key:
            issues.append("GEMINI_API_KEY must be configured when LLM_PROVIDER=gemini.")
        if self.embedding_provider == "gemini" and not self.gemini_api_key:
            issues.append("GEMINI_API_KEY must be configured when EMBEDDING_PROVIDER=gemini.")

        if issues:
            raise RuntimeError("Invalid production configuration: " + " ".join(issues))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()


def clear_settings_cache() -> None:
    """Clear cached settings (useful for tests modifying environment variables)."""
    get_settings.cache_clear()
