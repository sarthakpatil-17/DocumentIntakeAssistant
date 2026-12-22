from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
from typing import Callable, Optional
from uuid import UUID, uuid4

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models import (
    Document,
    DocumentBlock,
    DocumentPage,
    DocumentVersion,
    ProcessingStatus,
)
from app.services.audit import record_audit_event
from app.services.parsing import (
    DocumentParseError,
    DocumentParser,
    ParsedDocument,
)
from app.services.storage import StorageAccessError, StorageService, assert_key_in_workspace


logger = logging.getLogger(__name__)

TaskDispatcher = Callable[[str, str, str], Optional[str]]


class LifecycleError(Exception):
    """Domain error mapped cleanly to HTTP status codes by API routes."""

    def __init__(self, status_code: int, error_code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message


@dataclass(frozen=True)
class ProcessingOutcome:
    status: str  # "completed" | "failed" | "retry_scheduled" | "skipped"
    error_code: Optional[str] = None
    error_detail_safe: Optional[str] = None
    retry_countdown: Optional[int] = None
    page_count: Optional[int] = None
    block_count: int = 0
    ocr_used: bool = False
    ocr_engine: Optional[str] = None
    extra: dict[str, object] = field(default_factory=dict)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_backoff_seconds(retry_index: int) -> int:
    """Exponential backoff (5s, 10s, 20s, ...) capped at 60s."""
    return min(60, 5 * (2 ** max(retry_index, 0)))


def _is_stale_processing(version: DocumentVersion, *, now: datetime, stale_minutes: int) -> bool:
    if version.processing_status != ProcessingStatus.PROCESSING.value:
        return False
    lease_exp = _as_utc(version.processing_lease_expires_at)
    if lease_exp is not None and lease_exp < now:
        return True
    started_at = _as_utc(version.processing_started_at)
    if started_at is not None and (now - started_at) >= timedelta(minutes=stale_minutes):
        return True
    return False


def enqueue_document_parse(
    db: Session,
    *,
    workspace_id: UUID,
    document_version_id: UUID,
    actor_user_id: Optional[UUID],
    request_id: Optional[str],
    ip_addr: Optional[str],
    task_dispatcher: TaskDispatcher,
    allow_retry: bool = False,
    stale_minutes: int = 10,
) -> DocumentVersion:
    """
    Transition a document version to `queued` with a fresh `processing_run_id`,
    commit before dispatch (avoiding worker race conditions), and enqueue the task.
    """
    version = db.execute(
        select(DocumentVersion)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            DocumentVersion.id == document_version_id,
            DocumentVersion.workspace_id == workspace_id,
            Document.workspace_id == workspace_id,
            Document.status != "deleted",
        )
    ).scalar_one_or_none()
    if version is None:
        raise LifecycleError(404, "DOCUMENT_VERSION_NOT_FOUND", "Document version not found.")

    now = utc_now()
    current = version.processing_status

    if allow_retry:
        stale = _is_stale_processing(version, now=now, stale_minutes=stale_minutes)
        if current not in {ProcessingStatus.FAILED.value} and not stale:
            raise LifecycleError(
                409,
                "RETRY_NOT_ALLOWED",
                f"Cannot retry processing when status is '{current}' and not stale.",
            )
    elif current != ProcessingStatus.UPLOADED.value:
        raise LifecycleError(
            409,
            "ENQUEUE_NOT_ALLOWED",
            f"Cannot enqueue initial processing when status is '{current}'.",
        )

    run_id = uuid4()
    version.processing_status = ProcessingStatus.QUEUED.value
    version.processing_run_id = run_id
    version.processing_lease_owner = None
    version.processing_lease_expires_at = None
    version.processing_completed_at = None
    version.error_code = None
    version.error_detail_safe = None
    version.updated_at = now

    record_audit_event(
        db,
        action="document.processing_retry_requested" if allow_retry else "document.processing_queued",
        resource_type="document_version",
        resource_id=str(version.id),
        workspace_id=workspace_id,
        actor_user_id=actor_user_id,
        request_id=request_id,
        ip_addr=ip_addr,
        metadata={
            "processing_status": ProcessingStatus.QUEUED.value,
            "attempt_number": version.processing_attempts,
        },
    )
    db.commit()

    try:
        task_id = task_dispatcher(str(workspace_id), str(document_version_id), str(run_id))
    except Exception as exc:
        logger.error(
            "Failed to enqueue document parse task",
            extra={
                "workspace_id": str(workspace_id),
                "resource_id": str(document_version_id),
                "error_type": type(exc).__name__,
                "error_code": "QUEUE_DISPATCH_FAILED",
                "event": "document.queue_dispatch_failed",
            },
        )
        version.processing_status = ProcessingStatus.FAILED.value
        version.error_code = "QUEUE_DISPATCH_FAILED"
        version.error_detail_safe = "Failed to enqueue document for processing. Please retry."
        version.processing_completed_at = utc_now()
        record_audit_event(
            db,
            action="document.processing_failed",
            resource_type="document_version",
            resource_id=str(version.id),
            workspace_id=workspace_id,
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip_addr=ip_addr,
            metadata={
                "processing_status": ProcessingStatus.FAILED.value,
                "error_code": "QUEUE_DISPATCH_FAILED",
            },
        )
        db.commit()
        raise LifecycleError(
            502,
            "QUEUE_DISPATCH_FAILED",
            "Unable to queue document for processing right now. Please retry.",
        ) from exc

    if task_id:
        version.celery_task_id = task_id
        db.commit()

    db.refresh(version)
    return version


def claim_processing_lease(
    db: Session,
    *,
    workspace_id: UUID,
    document_version_id: UUID,
    run_id: UUID,
    worker_owner: str,
    lease_seconds: int,
) -> Optional[DocumentVersion]:
    """
    Concurrency-safe atomic lease claim via a single conditional UPDATE.
    Only succeeds if:
      - workspace_id & processing_run_id match exactly, AND
      - status is `queued`, OR status is `processing` with an EXPIRED lease.
    Guarantees duplicate deliveries never run concurrently on the same version.
    """
    now = utc_now()
    lease_expires = now + timedelta(seconds=lease_seconds)

    stmt = (
        update(DocumentVersion)
        .where(
            DocumentVersion.id == document_version_id,
            DocumentVersion.workspace_id == workspace_id,
            DocumentVersion.processing_run_id == run_id,
            (
                (DocumentVersion.processing_status == ProcessingStatus.QUEUED.value)
                | (
                    (DocumentVersion.processing_status == ProcessingStatus.PROCESSING.value)
                    & DocumentVersion.processing_lease_expires_at.is_not(None)
                    & (DocumentVersion.processing_lease_expires_at < now)
                )
            ),
        )
        .values(
            processing_status=ProcessingStatus.PROCESSING.value,
            processing_attempts=DocumentVersion.processing_attempts + 1,
            processing_lease_owner=worker_owner[:128],
            processing_lease_expires_at=lease_expires,
            processing_started_at=now,
            processing_completed_at=None,
            error_code=None,
            error_detail_safe=None,
            updated_at=now,
        )
    )
    result = db.execute(stmt)
    if result.rowcount != 1:
        db.rollback()
        return None

    version = db.execute(
        select(DocumentVersion).where(
            DocumentVersion.id == document_version_id,
            DocumentVersion.workspace_id == workspace_id,
        )
    ).scalar_one()

    record_audit_event(
        db,
        action="document.processing_started",
        resource_type="document_version",
        resource_id=str(version.id),
        workspace_id=workspace_id,
        actor_user_id=version.created_by,
        metadata={
            "processing_status": ProcessingStatus.PROCESSING.value,
            "attempt_number": version.processing_attempts,
        },
    )
    db.commit()
    db.refresh(version)
    return version


def _persist_parsed_result_atomically(
    db: Session,
    *,
    workspace_id: UUID,
    document_version_id: UUID,
    run_id: UUID,
    worker_owner: str,
    parsed: ParsedDocument,
) -> bool:
    """
    Replace pages & blocks and mark `completed` in a single atomic transaction.
    Verifies the active run_id + lease owner still match so a stale zombie worker
    can never overwrite a newer run.
    """
    now = utc_now()
    # Lock/guard the version row inside the same transaction BEFORE deleting prior pages/blocks.
    guard = db.execute(
        update(DocumentVersion)
        .where(
            DocumentVersion.id == document_version_id,
            DocumentVersion.workspace_id == workspace_id,
            DocumentVersion.processing_run_id == run_id,
            DocumentVersion.processing_lease_owner == worker_owner[:128],
            DocumentVersion.processing_status == ProcessingStatus.PROCESSING.value,
        )
        .values(
            processing_status=ProcessingStatus.COMPLETED.value,
            processing_lease_owner=None,
            processing_lease_expires_at=None,
            page_count=parsed.page_count,
            ocr_used=parsed.ocr_used,
            ocr_engine=parsed.ocr_engine,
            parser_name=parsed.parser_name,
            parser_version=parsed.parser_version,
            parse_summary_json=parsed.summary or {},
            parse_duration_ms=parsed.duration_ms,
            processing_completed_at=now,
            error_code=None,
            error_detail_safe=None,
            updated_at=now,
        )
    )
    if guard.rowcount != 1:
        db.rollback()
        return False

    # Replace any prior rows for this version cleanly inside the same transaction.
    db.execute(
        delete(DocumentBlock).where(
            DocumentBlock.workspace_id == workspace_id,
            DocumentBlock.document_version_id == document_version_id,
        )
    )
    db.execute(
        delete(DocumentPage).where(
            DocumentPage.workspace_id == workspace_id,
            DocumentPage.document_version_id == document_version_id,
        )
    )

    page_id_by_number: dict[int, UUID] = {}
    for page in parsed.pages:
        page_id = uuid4()
        page_id_by_number[page.page_number] = page_id
        db.add(
            DocumentPage(
                id=page_id,
                workspace_id=workspace_id,
                document_version_id=document_version_id,
                page_number=page.page_number,
                width_pt=page.width_pt,
                height_pt=page.height_pt,
                text_content=page.text_content,
                char_count=page.char_count,
                ocr_used=page.ocr_used,
                ocr_engine=page.ocr_engine,
                ocr_confidence=page.ocr_confidence,
                has_images=page.has_images,
            )
        )
    db.flush()

    for block in parsed.blocks:
        db.add(
            DocumentBlock(
                id=uuid4(),
                workspace_id=workspace_id,
                document_version_id=document_version_id,
                page_id=page_id_by_number.get(block.page_number) if block.page_number is not None else None,
                page_number=block.page_number,
                block_order=block.block_order,
                block_type=block.block_type,
                heading_level=block.heading_level,
                section_path=block.section_path,
                text=block.text,
                table_json=block.table_json,
                char_start=block.char_start,
                char_end=block.char_end,
                bbox_json=block.bbox.to_dict() if block.bbox is not None else None,
                docling_ref=block.docling_ref,
            )
        )

    record_audit_event(
        db,
        action="document.processing_completed",
        resource_type="document_version",
        resource_id=str(document_version_id),
        workspace_id=workspace_id,
        metadata={
            "processing_status": ProcessingStatus.COMPLETED.value,
            "page_count": parsed.page_count,
            "ocr_used": parsed.ocr_used,
            "ocr_engine": parsed.ocr_engine,
            "parse_duration_ms": parsed.duration_ms,
        },
    )
    db.commit()
    return True


def _record_failure_or_retry(
    db: Session,
    *,
    workspace_id: UUID,
    document_version_id: UUID,
    run_id: UUID,
    worker_owner: str,
    error_code: str,
    error_detail_safe: str,
    retryable: bool,
    auto_retry_index: int,
    max_auto_retries: int,
) -> ProcessingOutcome:
    now = utc_now()
    should_retry = retryable and auto_retry_index < max_auto_retries
    target_status = ProcessingStatus.QUEUED.value if should_retry else ProcessingStatus.FAILED.value

    guard = db.execute(
        update(DocumentVersion)
        .where(
            DocumentVersion.id == document_version_id,
            DocumentVersion.workspace_id == workspace_id,
            DocumentVersion.processing_run_id == run_id,
            DocumentVersion.processing_lease_owner == worker_owner[:128],
            DocumentVersion.processing_status == ProcessingStatus.PROCESSING.value,
        )
        .values(
            processing_status=target_status,
            processing_lease_owner=None,
            processing_lease_expires_at=None,
            processing_completed_at=None if should_retry else now,
            error_code=error_code[:64],
            error_detail_safe=error_detail_safe[:500],
            updated_at=now,
        )
    )
    if guard.rowcount != 1:
        db.rollback()
        return ProcessingOutcome(status="skipped")

    if should_retry:
        countdown = compute_backoff_seconds(auto_retry_index)
        record_audit_event(
            db,
            action="document.processing_queued",
            resource_type="document_version",
            resource_id=str(document_version_id),
            workspace_id=workspace_id,
            metadata={
                "processing_status": target_status,
                "error_code": error_code[:64],
                "attempt_number": auto_retry_index + 1,
            },
        )
        db.commit()
        return ProcessingOutcome(
            status="retry_scheduled",
            error_code=error_code,
            error_detail_safe=error_detail_safe,
            retry_countdown=countdown,
        )

    record_audit_event(
        db,
        action="document.processing_failed",
        resource_type="document_version",
        resource_id=str(document_version_id),
        workspace_id=workspace_id,
        metadata={
            "processing_status": target_status,
            "error_code": error_code[:64],
        },
    )
    db.commit()
    return ProcessingOutcome(
        status="failed",
        error_code=error_code,
        error_detail_safe=error_detail_safe,
    )


def _fetch_document_bytes(storage: StorageService, *, workspace_id: UUID, object_key: str) -> bytes:
    assert_key_in_workspace(workspace_id, object_key)
    chunks = list(storage.iter_object_chunks(workspace_id=workspace_id, object_key=object_key))
    return b"".join(chunks)


def process_document_version(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: UUID,
    document_version_id: UUID,
    run_id: UUID,
    worker_owner: str,
    storage: StorageService,
    parser: DocumentParser,
    settings: Settings,
    auto_retry_index: int = 0,
) -> ProcessingOutcome:
    """Execute one idempotent, lease-guarded parse attempt."""
    lease_seconds = max(settings.stale_processing_minutes * 60, settings.docling_hard_timeout_seconds + 30)

    with session_factory() as db:
        claimed = claim_processing_lease(
            db,
            workspace_id=workspace_id,
            document_version_id=document_version_id,
            run_id=run_id,
            worker_owner=worker_owner,
            lease_seconds=lease_seconds,
        )
        if claimed is None:
            return ProcessingOutcome(status="skipped")
        storage_key = claimed.storage_key
        filename = claimed.original_filename
        extension = Path(filename).suffix.lower()

    try:
        file_bytes = _fetch_document_bytes(
            storage,
            workspace_id=workspace_id,
            object_key=storage_key,
        )
        parsed = parser.parse_bytes(file_bytes, filename=filename, extension=extension)
    except StorageAccessError:
        with session_factory() as db:
            return _record_failure_or_retry(
                db,
                workspace_id=workspace_id,
                document_version_id=document_version_id,
                run_id=run_id,
                worker_owner=worker_owner,
                error_code="STORAGE_ACCESS_DENIED",
                error_detail_safe="Stored document could not be accessed due to workspace permissions.",
                retryable=False,
                auto_retry_index=auto_retry_index,
                max_auto_retries=settings.parse_max_auto_retries,
            )
    except FileNotFoundError:
        with session_factory() as db:
            return _record_failure_or_retry(
                db,
                workspace_id=workspace_id,
                document_version_id=document_version_id,
                run_id=run_id,
                worker_owner=worker_owner,
                error_code="STORAGE_OBJECT_MISSING",
                error_detail_safe="The uploaded document file could not be found in storage.",
                retryable=False,
                auto_retry_index=auto_retry_index,
                max_auto_retries=settings.parse_max_auto_retries,
            )
    except SoftTimeLimitExceeded:
        raise
    except DocumentParseError as exc:
        with session_factory() as db:
            return _record_failure_or_retry(
                db,
                workspace_id=workspace_id,
                document_version_id=document_version_id,
                run_id=run_id,
                worker_owner=worker_owner,
                error_code=exc.error_code,
                error_detail_safe=exc.detail_safe,
                retryable=exc.retryable,
                auto_retry_index=auto_retry_index,
                max_auto_retries=settings.parse_max_auto_retries,
            )
    except Exception as exc:
        logger.error(
            "Transient failure during document processing",
            extra={
                "workspace_id": str(workspace_id),
                "resource_id": str(document_version_id),
                "error_type": type(exc).__name__,
                "event": "document.processing_unexpected_error",
            },
        )
        with session_factory() as db:
            return _record_failure_or_retry(
                db,
                workspace_id=workspace_id,
                document_version_id=document_version_id,
                run_id=run_id,
                worker_owner=worker_owner,
                error_code="STORAGE_TRANSIENT_ERROR",
                error_detail_safe="Temporary error while retrieving or processing the document.",
                retryable=True,
                auto_retry_index=auto_retry_index,
                max_auto_retries=settings.parse_max_auto_retries,
            )

    with session_factory() as db:
        persisted = _persist_parsed_result_atomically(
            db,
            workspace_id=workspace_id,
            document_version_id=document_version_id,
            run_id=run_id,
            worker_owner=worker_owner,
            parsed=parsed,
        )
        if not persisted:
            return ProcessingOutcome(status="skipped")

    return ProcessingOutcome(
        status="completed",
        page_count=parsed.page_count,
        block_count=len(parsed.blocks),
        ocr_used=parsed.ocr_used,
        ocr_engine=parsed.ocr_engine,
    )
