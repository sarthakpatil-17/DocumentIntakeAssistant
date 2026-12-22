import logging
from uuid import UUID

from celery import Celery
from celery.exceptions import SoftTimeLimitExceeded
from celery.signals import setup_logging, worker_init

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.core.logging import configure_logging
from app.services.document_indexing import (
    _record_indexing_failure_or_retry,
    enqueue_document_index,
    index_document_version,
)
from app.services.document_processing import _record_failure_or_retry, process_document_version
from app.services.embeddings import create_embedding_provider
from app.services.parsing import DoclingDocumentParser
from app.services.storage import create_storage_service


logger = logging.getLogger(__name__)


def create_celery_app() -> Celery:
    settings = get_settings()
    settings.validate_production_config()
    broker = settings.effective_celery_broker_url or "redis://localhost:6379/0"
    backend = settings.effective_celery_result_backend or broker

    celery = Celery(
        "documind_worker",
        broker=broker,
        backend=backend,
    )
    celery.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_track_started=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        broker_connection_retry_on_startup=True,
        broker_transport_options={"socket_connect_timeout": 5, "socket_timeout": 10},
        result_expires=3600,
        task_soft_time_limit=settings.docling_soft_timeout_seconds,
        task_time_limit=settings.docling_hard_timeout_seconds,
    )
    return celery


celery_app = create_celery_app()


@setup_logging.connect
def _configure_celery_json_logging(**_kwargs) -> None:
    """Keep Celery worker logs on the app's allowlisted structured JSON formatter."""
    configure_logging(get_settings().log_level)


@worker_init.connect
def _validate_worker_production_config(**_kwargs) -> None:
    """Fail fast on unsafe production settings when a Celery worker starts."""
    settings = get_settings()
    settings.validate_production_config()
    logger.info(
        "Celery worker starting",
        extra={
            "app_env": settings.app_env,
            "llm_provider": settings.llm_provider,
            "llm_model": settings.llm_model if settings.llm_provider == "gemini" else "mock",
            "event": "worker.startup",
        },
    )


@celery_app.task(name="documind.health.ping")
def worker_ping() -> dict[str, str]:
    """Minimal M1 connectivity task verifying Celery broker/worker execution."""
    return {"status": "ok"}


@celery_app.task(
    bind=True,
    name="documind.documents.parse_version",
    max_retries=2,
    acks_late=True,
)
def parse_document_version_task(
    self,
    workspace_id: str,
    document_version_id: str,
    run_id: str,
) -> dict[str, object]:
    """
    Asynchronous idempotent task that fetches a PDF/DOCX from SeaweedFS, parses it
    via Docling (+ RapidOCR/Tesseract fallback), and persists pages & blocks atomically.
    """
    settings = get_settings()
    session_factory = get_session_factory()
    storage = create_storage_service(settings)
    parser = DoclingDocumentParser(settings=settings)
    worker_owner = f"{getattr(self.request, 'hostname', 'worker')}:{getattr(self.request, 'id', 'local')}"

    try:
        outcome = process_document_version(
            session_factory,
            workspace_id=UUID(workspace_id),
            document_version_id=UUID(document_version_id),
            run_id=UUID(run_id),
            worker_owner=worker_owner,
            storage=storage,
            parser=parser,
            settings=settings,
            auto_retry_index=int(getattr(self.request, "retries", 0)),
        )
    except SoftTimeLimitExceeded as exc:
        logger.error(
            "Celery soft time limit exceeded while parsing document",
            extra={
                "workspace_id": workspace_id,
                "resource_id": document_version_id,
                "error_code": "PARSER_TIMEOUT",
                "event": "document.celery_soft_timeout",
            },
        )
        with session_factory() as db:
            outcome = _record_failure_or_retry(
                db,
                workspace_id=UUID(workspace_id),
                document_version_id=UUID(document_version_id),
                run_id=UUID(run_id),
                worker_owner=worker_owner,
                error_code="PARSER_TIMEOUT",
                error_detail_safe="Document parsing exceeded the worker time limit.",
                retryable=True,
                auto_retry_index=int(getattr(self.request, "retries", 0)),
                max_auto_retries=settings.parse_max_auto_retries,
            )
        if outcome.status == "retry_scheduled":
            raise self.retry(countdown=outcome.retry_countdown or 10, exc=exc)
        return {"status": outcome.status, "error_code": outcome.error_code}

    if outcome.status == "retry_scheduled":
        raise self.retry(countdown=outcome.retry_countdown or 5)

    if outcome.status == "completed" and settings.auto_index_after_parse:
        try:
            with session_factory() as db:
                enqueue_document_index(
                    db,
                    workspace_id=UUID(workspace_id),
                    document_version_id=UUID(document_version_id),
                    actor_user_id=None,
                    task_dispatcher=dispatch_index_version_task,
                    allow_reindex=False,
                    stale_minutes=settings.stale_processing_minutes,
                )
        except Exception as exc:
            # Never turn a completed M2 parse into a failed parse if auto-index dispatch fails.
            logger.warning(
                "Auto-index enqueue after parse failed",
                extra={
                    "workspace_id": workspace_id,
                    "resource_id": document_version_id,
                    "error_type": type(exc).__name__,
                    "event": "document.auto_index_enqueue_failed",
                },
            )

    return {
        "status": outcome.status,
        "page_count": outcome.page_count,
        "block_count": outcome.block_count,
        "ocr_used": outcome.ocr_used,
        "ocr_engine": outcome.ocr_engine,
        "error_code": outcome.error_code,
    }


def dispatch_parse_version_task(
    workspace_id: str,
    document_version_id: str,
    run_id: str,
) -> str:
    """Default Celery task dispatcher invoked by FastAPI endpoints."""
    async_result = parse_document_version_task.apply_async(
        args=[workspace_id, document_version_id, run_id]
    )
    return str(async_result.id)


@celery_app.task(
    bind=True,
    name="documind.documents.index_version",
    max_retries=2,
    acks_late=True,
)
def index_document_version_task(
    self,
    workspace_id: str,
    document_version_id: str,
    run_id: str,
) -> dict[str, object]:
    """
    Asynchronous idempotent task that chunks parsed DocumentBlock records,
    enforces workspace data residency, generates L2-normalized embeddings, and
    persists `document_chunks` atomically.
    """
    settings = get_settings()
    session_factory = get_session_factory()
    embedding_provider = create_embedding_provider(settings)
    worker_owner = f"{getattr(self.request, 'hostname', 'worker')}:{getattr(self.request, 'id', 'local')}"

    try:
        outcome = index_document_version(
            session_factory,
            workspace_id=UUID(workspace_id),
            document_version_id=UUID(document_version_id),
            run_id=UUID(run_id),
            worker_owner=worker_owner,
            embedding_provider=embedding_provider,
            settings=settings,
            auto_retry_index=int(getattr(self.request, "retries", 0)),
        )
    except SoftTimeLimitExceeded as exc:
        logger.error(
            "Celery soft time limit exceeded while indexing document",
            extra={
                "workspace_id": workspace_id,
                "resource_id": document_version_id,
                "error_code": "INDEXING_TIMEOUT",
                "event": "document.index_celery_soft_timeout",
            },
        )
        with session_factory() as db:
            outcome = _record_indexing_failure_or_retry(
                db,
                workspace_id=UUID(workspace_id),
                document_version_id=UUID(document_version_id),
                run_id=UUID(run_id),
                worker_owner=worker_owner,
                error_code="INDEXING_TIMEOUT",
                error_detail_safe="Document indexing exceeded the worker time limit.",
                retryable=True,
                auto_retry_index=int(getattr(self.request, "retries", 0)),
                max_auto_retries=settings.parse_max_auto_retries,
            )
        if outcome.status == "retry_scheduled":
            raise self.retry(countdown=outcome.retry_countdown or 10, exc=exc)
        return {"status": outcome.status, "error_code": outcome.error_code}

    if outcome.status == "retry_scheduled":
        raise self.retry(countdown=outcome.retry_countdown or 5)

    return {
        "status": outcome.status,
        "chunk_count": outcome.chunk_count,
        "embedding_model": outcome.embedding_model,
        "embedding_dim": outcome.embedding_dim,
        "error_code": outcome.error_code,
    }


def dispatch_index_version_task(
    workspace_id: str,
    document_version_id: str,
    run_id: str,
) -> str:
    """Default Celery task dispatcher for indexing jobs."""
    async_result = index_document_version_task.apply_async(
        args=[workspace_id, document_version_id, run_id]
    )
    return str(async_result.id)
