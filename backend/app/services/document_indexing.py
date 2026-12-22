from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
from typing import Callable, Optional
from uuid import UUID, uuid4

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models import (
    Document,
    DocumentBlock,
    DocumentChunk,
    DocumentVersion,
    IndexingStatus,
    ProcessingStatus,
    Workspace,
)
from app.services.audit import record_audit_event
from app.services.chunking import ChunkDraft, build_chunks_from_blocks
from app.services.document_processing import LifecycleError, compute_backoff_seconds
from app.services.embeddings import (
    EmbeddingError,
    EmbeddingProvider,
    EmbeddingUnavailableError,
    assert_cloud_embeddings_allowed,
)


logger = logging.getLogger(__name__)

IndexTaskDispatcher = Callable[[str, str, str], Optional[str]]


def build_embedding_input(draft: ChunkDraft, *, document_title: str) -> str:
    """
    Build the text sent to the embedding provider with document title and section
    path context so split/table chunks remain semantically retrievable.
    Never modifies stored `chunk.text` or citation quotes.
    """
    header_parts: list[str] = []
    title = (document_title or "").strip()
    if title:
        header_parts.append(f"Document: {title}")
    section = (draft.section_path or "").strip()
    if section:
        header_parts.append(f"Section: {section}")
    if not header_parts:
        return draft.text
    return "\n".join(header_parts) + "\n\n" + draft.text


@dataclass(frozen=True)
class IndexingOutcome:
    status: str  # "indexed" | "blocked_local_only" | "failed" | "retry_scheduled" | "skipped"
    chunk_count: int = 0
    embedding_model: Optional[str] = None
    embedding_dim: Optional[int] = None
    error_code: Optional[str] = None
    error_detail_safe: Optional[str] = None
    retry_countdown: Optional[int] = None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_stale_indexing(version: DocumentVersion, *, now: datetime, stale_minutes: int) -> bool:
    if version.indexing_status != IndexingStatus.INDEXING.value:
        return False
    lease_exp = _as_utc(version.indexing_lease_expires_at)
    if lease_exp is not None and lease_exp < now:
        return True
    updated_at = _as_utc(version.updated_at)
    if updated_at is not None and (now - updated_at) >= timedelta(minutes=stale_minutes):
        return True
    return False


def enqueue_document_index(
    db: Session,
    *,
    workspace_id: UUID,
    document_version_id: UUID,
    actor_user_id: Optional[UUID],
    request_id: Optional[str] = None,
    ip_addr: Optional[str] = None,
    task_dispatcher: IndexTaskDispatcher,
    allow_reindex: bool = False,
    stale_minutes: int = 10,
) -> DocumentVersion:
    """
    Queue indexing for a `completed` document version.

    Commits the fresh `indexing_run_id` and `queued` state before dispatching to
    Celery to avoid worker race conditions. Never modifies `processing_status`.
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

    if version.processing_status != ProcessingStatus.COMPLETED.value:
        raise LifecycleError(
            409,
            "DOCUMENT_NOT_PARSED",
            f"Cannot index version while processing_status is '{version.processing_status}'.",
        )

    now = utc_now()
    current = version.indexing_status
    stale = _is_stale_indexing(version, now=now, stale_minutes=stale_minutes)

    allowed_states = (
        {
            IndexingStatus.NOT_INDEXED.value,
            IndexingStatus.FAILED.value,
            IndexingStatus.BLOCKED_LOCAL_ONLY.value,
            IndexingStatus.INDEXED.value,
        }
        if allow_reindex
        else {
            IndexingStatus.NOT_INDEXED.value,
            IndexingStatus.FAILED.value,
            IndexingStatus.BLOCKED_LOCAL_ONLY.value,
        }
    )
    if current not in allowed_states and not stale:
        raise LifecycleError(
            409,
            "INDEXING_NOT_ALLOWED",
            f"Cannot enqueue indexing when indexing_status is '{current}'.",
        )

    run_id = uuid4()
    version.indexing_status = IndexingStatus.QUEUED.value
    version.indexing_run_id = run_id
    version.indexing_lease_owner = None
    version.indexing_lease_expires_at = None
    version.indexing_error_code = None
    version.indexing_error_detail_safe = None
    version.updated_at = now

    record_audit_event(
        db,
        action="document.indexing_queued",
        resource_type="document_version",
        resource_id=str(version.id),
        workspace_id=workspace_id,
        actor_user_id=actor_user_id,
        request_id=request_id,
        ip_addr=ip_addr,
        metadata={"indexing_status": IndexingStatus.QUEUED.value},
    )
    db.commit()

    try:
        task_dispatcher(str(workspace_id), str(document_version_id), str(run_id))
    except Exception as exc:
        logger.error(
            "Failed to enqueue document indexing task",
            extra={
                "workspace_id": str(workspace_id),
                "resource_id": str(document_version_id),
                "error_type": type(exc).__name__,
                "error_code": "INDEX_QUEUE_DISPATCH_FAILED",
                "event": "document.index_queue_dispatch_failed",
            },
        )
        version.indexing_status = IndexingStatus.FAILED.value
        version.indexing_error_code = "INDEX_QUEUE_DISPATCH_FAILED"
        version.indexing_error_detail_safe = "Failed to queue document for indexing. Please retry."
        version.updated_at = utc_now()
        record_audit_event(
            db,
            action="document.indexing_failed",
            resource_type="document_version",
            resource_id=str(version.id),
            workspace_id=workspace_id,
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip_addr=ip_addr,
            metadata={
                "indexing_status": IndexingStatus.FAILED.value,
                "error_code": "INDEX_QUEUE_DISPATCH_FAILED",
            },
        )
        db.commit()
        raise LifecycleError(
            502,
            "INDEX_QUEUE_DISPATCH_FAILED",
            "Unable to queue document for indexing right now. Please retry.",
        ) from exc

    db.refresh(version)
    return version


def claim_indexing_lease(
    db: Session,
    *,
    workspace_id: UUID,
    document_version_id: UUID,
    run_id: UUID,
    worker_owner: str,
    lease_seconds: int,
) -> Optional[DocumentVersion]:
    """
    Concurrency-safe atomic indexing lease claim via a single conditional UPDATE.
    Guarantees duplicate deliveries never index the same version concurrently.
    """
    now = utc_now()
    lease_expires = now + timedelta(seconds=lease_seconds)

    stmt = (
        update(DocumentVersion)
        .where(
            DocumentVersion.id == document_version_id,
            DocumentVersion.workspace_id == workspace_id,
            DocumentVersion.processing_status == ProcessingStatus.COMPLETED.value,
            DocumentVersion.indexing_run_id == run_id,
            (
                (DocumentVersion.indexing_status == IndexingStatus.QUEUED.value)
                | (
                    (DocumentVersion.indexing_status == IndexingStatus.INDEXING.value)
                    & DocumentVersion.indexing_lease_expires_at.is_not(None)
                    & (DocumentVersion.indexing_lease_expires_at < now)
                )
            ),
        )
        .values(
            indexing_status=IndexingStatus.INDEXING.value,
            indexing_lease_owner=worker_owner[:128],
            indexing_lease_expires_at=lease_expires,
            indexing_error_code=None,
            indexing_error_detail_safe=None,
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
    db.commit()
    db.refresh(version)
    return version


def _persist_indexed_chunks_atomically(
    db: Session,
    *,
    workspace_id: UUID,
    document_id: UUID,
    document_version_id: UUID,
    run_id: UUID,
    worker_owner: str,
    chunks: list[ChunkDraft],
    vectors: Optional[list[list[float]]],
    embedding_provider: Optional[str],
    embedding_model: Optional[str],
    embedding_dim: Optional[int],
    final_status: str,
    error_code: Optional[str] = None,
    error_detail_safe: Optional[str] = None,
    audit_action: str,
) -> bool:
    """
    Replace chunks and update indexing metadata inside one atomic transaction.
    Verifies active run_id + lease owner BEFORE deleting prior chunks so a zombie
    worker or failed transaction can never destroy previously valid chunks.
    """
    now = utc_now()
    guard = db.execute(
        update(DocumentVersion)
        .where(
            DocumentVersion.id == document_version_id,
            DocumentVersion.workspace_id == workspace_id,
            DocumentVersion.indexing_run_id == run_id,
            DocumentVersion.indexing_lease_owner == worker_owner[:128],
            DocumentVersion.indexing_status == IndexingStatus.INDEXING.value,
        )
        .values(
            indexing_status=final_status,
            indexing_lease_owner=None,
            indexing_lease_expires_at=None,
            chunk_count=len(chunks),
            embedding_model=embedding_model,
            embedding_dim=embedding_dim,
            indexed_at=now if final_status == IndexingStatus.INDEXED.value else None,
            indexing_error_code=error_code[:64] if error_code else None,
            indexing_error_detail_safe=error_detail_safe[:500] if error_detail_safe else None,
            updated_at=now,
        )
    )
    if guard.rowcount != 1:
        db.rollback()
        return False

    db.execute(
        delete(DocumentChunk).where(
            DocumentChunk.workspace_id == workspace_id,
            DocumentChunk.document_version_id == document_version_id,
        )
    )

    for idx, draft in enumerate(chunks):
        emb = vectors[idx] if vectors is not None else None
        db.add(
            DocumentChunk(
                id=uuid4(),
                workspace_id=workspace_id,
                document_id=document_id,
                document_version_id=document_version_id,
                chunk_index=draft.chunk_index,
                text=draft.text,
                token_estimate=draft.token_estimate,
                page_start=draft.page_start,
                page_end=draft.page_end,
                section_path=draft.section_path,
                source_block_ids_json=list(draft.source_block_ids),
                primary_bbox_json=draft.primary_bbox,
                char_start=draft.char_start,
                char_end=draft.char_end,
                embedding=emb,
                embedding_model=embedding_model if emb is not None else None,
                embedding_dim=embedding_dim if emb is not None else None,
            )
        )

    db.flush()

    record_audit_event(
        db,
        action=audit_action,
        resource_type="document_version",
        resource_id=str(document_version_id),
        workspace_id=workspace_id,
        metadata={
            "indexing_status": final_status,
            "chunk_count": len(chunks),
            "embedding_provider": embedding_provider,
            "embedding_model": embedding_model,
            "embedding_dim": embedding_dim,
            "error_code": error_code[:64] if error_code else None,
        },
    )
    db.commit()
    return True


def _record_indexing_failure_or_retry(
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
) -> IndexingOutcome:
    """Record retryable or terminal indexing failure without touching M2 processing_status."""
    now = utc_now()
    should_retry = retryable and auto_retry_index < max_auto_retries
    target_status = IndexingStatus.QUEUED.value if should_retry else IndexingStatus.FAILED.value

    guard = db.execute(
        update(DocumentVersion)
        .where(
            DocumentVersion.id == document_version_id,
            DocumentVersion.workspace_id == workspace_id,
            DocumentVersion.indexing_run_id == run_id,
            DocumentVersion.indexing_lease_owner == worker_owner[:128],
            DocumentVersion.indexing_status == IndexingStatus.INDEXING.value,
        )
        .values(
            indexing_status=target_status,
            indexing_lease_owner=None,
            indexing_lease_expires_at=None,
            indexing_error_code=error_code[:64],
            indexing_error_detail_safe=error_detail_safe[:500],
            updated_at=now,
        )
    )
    if guard.rowcount != 1:
        db.rollback()
        return IndexingOutcome(status="skipped")

    if should_retry:
        countdown = compute_backoff_seconds(auto_retry_index)
        record_audit_event(
            db,
            action="document.indexing_queued",
            resource_type="document_version",
            resource_id=str(document_version_id),
            workspace_id=workspace_id,
            metadata={
                "indexing_status": target_status,
                "error_code": error_code[:64],
                "attempt_number": auto_retry_index + 1,
            },
        )
        db.commit()
        return IndexingOutcome(
            status="retry_scheduled",
            error_code=error_code,
            error_detail_safe=error_detail_safe,
            retry_countdown=countdown,
        )

    record_audit_event(
        db,
        action="document.indexing_failed",
        resource_type="document_version",
        resource_id=str(document_version_id),
        workspace_id=workspace_id,
        metadata={
            "indexing_status": target_status,
            "error_code": error_code[:64],
        },
    )
    db.commit()
    return IndexingOutcome(
        status="failed",
        error_code=error_code,
        error_detail_safe=error_detail_safe,
    )


def index_document_version(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: UUID,
    document_version_id: UUID,
    run_id: UUID,
    worker_owner: str,
    embedding_provider: EmbeddingProvider,
    settings: Settings,
    auto_retry_index: int = 0,
) -> IndexingOutcome:
    """
    Execute one idempotent, lease-guarded chunking and embedding attempt for a
    completed document version.
    """
    lease_seconds = max(settings.stale_processing_minutes * 60, 300)

    with session_factory() as db:
        claimed = claim_indexing_lease(
            db,
            workspace_id=workspace_id,
            document_version_id=document_version_id,
            run_id=run_id,
            worker_owner=worker_owner,
            lease_seconds=lease_seconds,
        )
        if claimed is None:
            return IndexingOutcome(status="skipped")

        document_id = claimed.document_id
        document = db.get(Document, document_id)
        document_title = document.title if document is not None else ""
        workspace = db.get(Workspace, workspace_id)
        if workspace is None:
            return _record_indexing_failure_or_retry(
                db,
                workspace_id=workspace_id,
                document_version_id=document_version_id,
                run_id=run_id,
                worker_owner=worker_owner,
                error_code="WORKSPACE_NOT_FOUND",
                error_detail_safe="Target workspace could not be found.",
                retryable=False,
                auto_retry_index=auto_retry_index,
                max_auto_retries=settings.parse_max_auto_retries,
            )
        residency_policy = workspace.data_residency_policy

        blocks = (
            db.execute(
                select(DocumentBlock)
                .where(
                    DocumentBlock.workspace_id == workspace_id,
                    DocumentBlock.document_version_id == document_version_id,
                )
                .order_by(DocumentBlock.block_order.asc())
            )
            .scalars()
            .all()
        )
        chunks = build_chunks_from_blocks(blocks)

    # Check workspace residency policy BEFORE any cloud embedding call.
    try:
        assert_cloud_embeddings_allowed(
            residency_policy,
            provider_name=embedding_provider.provider_name,
        )
    except EmbeddingUnavailableError as exc:
        with session_factory() as db:
            persisted = _persist_indexed_chunks_atomically(
                db,
                workspace_id=workspace_id,
                document_id=document_id,
                document_version_id=document_version_id,
                run_id=run_id,
                worker_owner=worker_owner,
                chunks=chunks,
                vectors=None,
                embedding_provider=embedding_provider.provider_name,
                embedding_model=None,
                embedding_dim=None,
                final_status=IndexingStatus.BLOCKED_LOCAL_ONLY.value,
                error_code=exc.error_code,
                error_detail_safe=exc.detail_safe,
                audit_action="document.indexing_blocked_local_only",
            )
            if not persisted:
                return IndexingOutcome(status="skipped")
        return IndexingOutcome(
            status="blocked_local_only",
            chunk_count=len(chunks),
            error_code=exc.error_code,
            error_detail_safe=exc.detail_safe,
        )

    vectors: list[list[float]] = []
    emb_model: Optional[str] = None
    emb_dim: Optional[int] = None
    if chunks:
        try:
            embedding_inputs = [
                build_embedding_input(c, document_title=document_title) for c in chunks
            ]
            emb_result = embedding_provider.embed_documents(embedding_inputs)
            if len(emb_result.vectors) != len(chunks):
                raise EmbeddingError(
                    "EMBEDDING_COUNT_MISMATCH",
                    f"Expected {len(chunks)} embeddings, received {len(emb_result.vectors)}.",
                    retryable=False,
                )
            vectors = emb_result.vectors
            emb_model = emb_result.model
            emb_dim = emb_result.dimension
        except SoftTimeLimitExceeded:
            raise
        except EmbeddingError as exc:
            with session_factory() as db:
                return _record_indexing_failure_or_retry(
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
                "Unexpected failure while generating embeddings",
                extra={
                    "workspace_id": str(workspace_id),
                    "resource_id": str(document_version_id),
                    "error_type": type(exc).__name__,
                    "event": "document.indexing_unexpected_error",
                },
            )
            with session_factory() as db:
                return _record_indexing_failure_or_retry(
                    db,
                    workspace_id=workspace_id,
                    document_version_id=document_version_id,
                    run_id=run_id,
                    worker_owner=worker_owner,
                    error_code="INDEXING_UNEXPECTED_ERROR",
                    error_detail_safe="Temporary error while indexing document chunks.",
                    retryable=True,
                    auto_retry_index=auto_retry_index,
                    max_auto_retries=settings.parse_max_auto_retries,
                )

    with session_factory() as db:
        persisted = _persist_indexed_chunks_atomically(
            db,
            workspace_id=workspace_id,
            document_id=document_id,
            document_version_id=document_version_id,
            run_id=run_id,
            worker_owner=worker_owner,
            chunks=chunks,
            vectors=vectors if chunks else [],
            embedding_provider=embedding_provider.provider_name if chunks else None,
            embedding_model=emb_model,
            embedding_dim=emb_dim,
            final_status=IndexingStatus.INDEXED.value,
            audit_action="document.indexing_completed",
        )
        if not persisted:
            return IndexingOutcome(status="skipped")

    return IndexingOutcome(
        status="indexed",
        chunk_count=len(chunks),
        embedding_model=emb_model,
        embedding_dim=emb_dim,
    )
