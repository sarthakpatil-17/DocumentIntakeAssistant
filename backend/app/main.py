from contextlib import asynccontextmanager
import logging
from typing import AsyncIterator
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.chat import router as legacy_chat_router
from app.api.deps import get_storage_service
from app.api.v1.router import api_v1_router
from app.core.config import get_settings
from app.core.database import get_engine
from app.core.logging import configure_logging
from app.core.rate_limit import auth_rate_limiter
from app.services.storage import StorageService


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    settings.validate_production_config()
    logger.info(
        "Application starting",
        extra={
            "app_env": settings.app_env,
            "llm_provider": settings.llm_provider,
            "llm_model": settings.llm_model if settings.llm_provider == "gemini" else "mock",
        },
    )
    yield
    auth_rate_limiter.close()
    if get_engine.cache_info().currsize:
        get_engine().dispose()
    logger.info("Application shutting down")


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    is_production = settings.app_env == "production"

    application = FastAPI(
        title=settings.app_name,
        description=(
            "DocuMind AI Legal & Contract Document Intelligence Platform API "
            "(authentication, RBAC, workspace isolation, document ingestion & OCR, "
            "hybrid search, evidence-grounded RAG Q&A, structured extraction, contract "
            "intelligence, document comparison, and audit logging). Legacy Personal Wishes "
            "intake remains preserved at /api/legacy/chat."
        ),
        version=settings.app_version,
        lifespan=lifespan,
        docs_url=None if is_production else "/docs",
        redoc_url=None if is_production else "/redoc",
        openapi_url=None if is_production else "/openapi.json",
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Request-ID",
            "ngrok-skip-browser-warning",
        ],
    )

    @application.middleware("http")
    async def attach_request_id_and_security_headers(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or f"req_{uuid4().hex}"
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        logger.error(
            "Unhandled server exception",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status_code": 500,
                "error_type": type(exc).__name__,
                "event": "http.unhandled_exception",
            },
        )
        headers = {"X-Request-ID": request_id} if request_id else None
        return JSONResponse(
            status_code=500,
            content={"detail": "An internal server error occurred.", "request_id": request_id},
            headers=headers,
        )

    application.include_router(legacy_chat_router)
    application.include_router(api_v1_router)

    @application.get("/")
    def root() -> dict[str, str]:
        return {
            "message": f"{settings.app_name} is running",
            "version": settings.app_version,
        }

    @application.get("/health")
    def health() -> dict[str, str]:
        active_settings = get_settings()
        return {
            "status": "healthy",
            "env": active_settings.app_env,
            "llm_provider": active_settings.llm_provider,
        }

    @application.get("/health/live")
    def health_live() -> dict[str, str]:
        return {"status": "live"}

    @application.get("/health/ready")
    def health_ready(request: Request) -> JSONResponse:
        active_settings = get_settings()
        checks: dict[str, str] = {}
        overall_ok = True

        # Database check
        if not active_settings.database_url:
            checks["database"] = "unconfigured"
            overall_ok = False
        else:
            try:
                with get_engine().connect() as conn:
                    conn.execute(text("SELECT 1"))
                checks["database"] = "ok"
            except Exception as exc:
                checks["database"] = f"error:{type(exc).__name__}"
                overall_ok = False

        # Redis check
        if not active_settings.redis_url:
            checks["redis"] = "unconfigured"
            overall_ok = False
        else:
            client = None
            try:
                import redis as redis_lib

                client = redis_lib.from_url(
                    active_settings.redis_url,
                    socket_connect_timeout=2,
                    socket_timeout=2,
                )
                client.ping()
                checks["redis"] = "ok"
            except Exception as exc:
                checks["redis"] = f"error:{type(exc).__name__}"
                overall_ok = False
            finally:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass

        # Storage check (resolve lazily so unconfigured storage returns 503 instead of 500)
        storage_override = request.app.dependency_overrides.get(get_storage_service)
        if not active_settings.storage_bucket and storage_override is None:
            checks["storage"] = "unconfigured"
            overall_ok = False
        else:
            try:
                storage: StorageService = (
                    storage_override() if storage_override is not None else get_storage_service()
                )
                checks["storage"] = "ok" if storage.ping() else "error:unreachable"
                if checks["storage"] != "ok":
                    overall_ok = False
            except Exception as exc:
                checks["storage"] = f"error:{type(exc).__name__}"
                overall_ok = False

        status_code = 200 if overall_ok else 503
        return JSONResponse(
            status_code=status_code,
            content={"status": "ready" if overall_ok else "not_ready", "checks": checks},
        )

    return application


app = create_app()
