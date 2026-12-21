from contextlib import asynccontextmanager
import logging
from typing import AsyncIterator
from uuid import uuid4

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.chat import router as legacy_chat_router
from app.api.deps import get_storage_service
from app.api.v1.router import api_v1_router
from app.core.config import get_settings
from app.core.database import get_engine
from app.core.logging import configure_logging
from app.services.storage import StorageService


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    logger.info(
        "Application starting",
        extra={
            "app_env": settings.app_env,
            "llm_provider": settings.llm_provider,
            "llm_model": settings.llm_model if settings.llm_provider == "gemini" else "mock",
        },
    )
    yield
    logger.info("Application shutting down")


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)

    application = FastAPI(
        title=settings.app_name,
        description=(
            "DocuMind AI backend (Milestone 1 foundation: auth, RBAC, workspace isolation, "
            "audit logging, SeaweedFS/S3 storage foundation). Legacy Personal Wishes intake "
            "remains temporarily preserved at /api/legacy/chat."
        ),
        version=settings.app_version,
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.middleware("http")
    async def attach_request_id(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or f"req_{uuid4().hex}"
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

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
    def health_ready(storage: StorageService = Depends(get_storage_service)) -> JSONResponse:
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
            try:
                import redis as redis_lib

                client = redis_lib.from_url(active_settings.redis_url, socket_connect_timeout=2)
                client.ping()
                checks["redis"] = "ok"
            except Exception as exc:
                checks["redis"] = f"error:{type(exc).__name__}"
                overall_ok = False

        # Storage check
        if not active_settings.storage_bucket:
            checks["storage"] = "unconfigured"
            overall_ok = False
        else:
            try:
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
