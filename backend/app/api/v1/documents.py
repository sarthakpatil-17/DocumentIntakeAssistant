import logging
from pathlib import Path
import re
from typing import Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import (
    WorkspaceContext,
    get_client_ip,
    get_index_task_dispatcher,
    get_llm_provider,
    get_parse_task_dispatcher,
    get_request_id,
    get_storage_service,
    get_workspace_context,
    require_workspace_roles,
)
from app.core.config import get_settings
from app.core.database import get_db
from app.db.models import (
    ALLOWED_DOCUMENT_TYPES,
    BlockType,
    Document,
    DocumentBlock,
    DocumentChunk,
    DocumentPage,
    DocumentStatus,
    DocumentVersion,
    ProcessingStatus,
    UploadStatus,
    WorkspaceRole,
)
from app.schemas.document import (
    DocumentBlockResponse,
    DocumentChunkListResponse,
    DocumentChunkResponse,
    DocumentCreateRequest,
    DocumentCreateResponse,
    DocumentIndexResponse,
    DocumentListResponse,
    DocumentPageResponse,
    DocumentParsedContentResponse,
    DocumentResponse,
    DocumentRetryResponse,
    DocumentUploadResponse,
    DocumentVersionResponse,
    DocumentVersionStatusResponse,
    PresignedDownloadResponse,
)
from app.schemas.comparison import (
    DocumentComparisonRequest,
    DocumentComparisonResponse,
)
from app.schemas.contract import ContractAnalysisResponse
from app.schemas.extraction import DocumentExtractionResponse
from app.services.audit import record_audit_event
from app.services.contract_intelligence import analyze_workspace_contract
from app.services.document_comparison import compare_workspace_documents
from app.services.document_extraction import (
    ExtractionLifecycleError,
    extract_document_intelligence,
)
from app.services.document_indexing import (
    IndexTaskDispatcher,
    enqueue_document_index,
)
from app.services.document_processing import (
    LifecycleError,
    TaskDispatcher,
    enqueue_document_parse,
)
from app.services.llm_service import LLMError, LLMProvider, LLMUnavailableError
from app.services.storage import (
    StorageAccessError,
    StorageService,
    build_workspace_object_key,
    validate_upload_file_metadata,
)
from app.services.upload_validation import (
    UploadValidationError,
    read_upload_to_spooled_file,
    sanitize_filename,
    validate_extension_and_mime,
    validate_file_signature_and_structure,
)


logger = logging.getLogger(__name__)
_SAFE_DOWNLOAD_RE = re.compile(r"[^A-Za-z0-9._-]+")

router = APIRouter(prefix="/workspaces/{workspace_id}/documents", tags=["documents"])


@router.post("", response_model=DocumentCreateResponse, status_code=status.HTTP_201_CREATED)
def create_document_metadata(
    payload: DocumentCreateRequest,
    request: Request,
    ctx: WorkspaceContext = Depends(
        require_workspace_roles(
            WorkspaceRole.ADMIN,
            WorkspaceRole.REVIEWER,
            WorkspaceRole.ANALYST,
        )
    ),
    db: Session = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> DocumentCreateResponse:
    """
    Milestone 1 metadata foundation: reserve a workspace-scoped document + v1 record
    and return a short-lived presigned PUT URL. Parsing/OCR/AI arrive in M2/M3.
    """
    settings = get_settings()
    try:
        validate_upload_file_metadata(
            payload.original_filename,
            payload.mime_type,
            payload.byte_size,
            settings.storage_max_upload_bytes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    doc_id = uuid4()
    version_id = uuid4()
    clean_filename = Path(payload.original_filename).name.strip()
    storage_key = build_workspace_object_key(
        workspace_id=ctx.workspace.id,
        document_id=doc_id,
        version_number=1,
        filename=clean_filename,
    )

    doc = Document(
        id=doc_id,
        workspace_id=ctx.workspace.id,
        title=payload.title.strip(),
        document_type=payload.document_type,
        status=DocumentStatus.ACTIVE.value,
        current_version_id=version_id,
        created_by=ctx.user.id,
    )
    version = DocumentVersion(
        id=version_id,
        workspace_id=ctx.workspace.id,
        document_id=doc_id,
        version_number=1,
        original_filename=clean_filename,
        mime_type=payload.mime_type,
        byte_size=payload.byte_size,
        sha256_hash=payload.sha256_hash.lower() if payload.sha256_hash else None,
        storage_key=storage_key,
        upload_status=UploadStatus.PENDING.value,
        created_by=ctx.user.id,
    )
    db.add(doc)
    db.add(version)
    db.flush()

    upload_url, expires_in = storage.generate_presigned_put_url(
        workspace_id=ctx.workspace.id,
        object_key=storage_key,
        content_type=payload.mime_type,
    )

    record_audit_event(
        db,
        action="document.upload_reserved",
        resource_type="document",
        resource_id=str(doc.id),
        workspace_id=ctx.workspace.id,
        actor_user_id=ctx.user.id,
        request_id=get_request_id(request),
        ip_addr=get_client_ip(request),
        metadata={
            "version_number": 1,
            "mime_type": payload.mime_type,
            "byte_size": payload.byte_size,
            "document_type": payload.document_type,
            "expires_in_seconds": expires_in,
        },
    )
    db.commit()

    doc_loaded = db.execute(
        select(Document)
        .options(selectinload(Document.versions))
        .where(Document.id == doc.id, Document.workspace_id == ctx.workspace.id)
    ).scalar_one()
    ver_loaded = next(v for v in doc_loaded.versions if v.id == version_id)

    return DocumentCreateResponse(
        document=DocumentResponse.model_validate(doc_loaded),
        version=DocumentVersionResponse.model_validate(ver_loaded),
        upload_url=upload_url,
        upload_url_expires_in=expires_in,
    )


def _to_version_status(version: DocumentVersion) -> DocumentVersionStatusResponse:
    return DocumentVersionStatusResponse(
        id=version.id,
        document_id=version.document_id,
        workspace_id=version.workspace_id,
        version_number=version.version_number,
        upload_status=version.upload_status,
        processing_status=version.processing_status,
        processing_attempts=version.processing_attempts,
        page_count=version.page_count,
        ocr_used=version.ocr_used,
        ocr_engine=version.ocr_engine,
        parser_name=version.parser_name,
        parser_version=version.parser_version,
        parse_summary_json=version.parse_summary_json or {},
        parse_duration_ms=version.parse_duration_ms,
        processing_started_at=version.processing_started_at,
        processing_completed_at=version.processing_completed_at,
        error_code=version.error_code,
        error_detail_safe=version.error_detail_safe,
        indexing_status=version.indexing_status,
        chunk_count=version.chunk_count,
        embedding_model=version.embedding_model,
        embedding_dim=version.embedding_dim,
        indexed_at=version.indexed_at,
        indexing_error_code=version.indexing_error_code,
        indexing_error_detail_safe=version.indexing_error_detail_safe,
        updated_at=version.updated_at,
    )


def _load_workspace_version(
    db: Session,
    *,
    workspace_id: UUID,
    document_id: UUID,
    version_id: UUID,
) -> DocumentVersion:
    version = db.execute(
        select(DocumentVersion)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            DocumentVersion.id == version_id,
            DocumentVersion.document_id == document_id,
            DocumentVersion.workspace_id == workspace_id,
            Document.workspace_id == workspace_id,
            Document.status != DocumentStatus.DELETED.value,
        )
    ).scalar_one_or_none()
    if version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document version not found.",
        )
    return version


@router.post("/upload", response_model=DocumentUploadResponse, status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    title: Optional[str] = Form(default=None),
    document_type: str = Form(default="unknown"),
    ctx: WorkspaceContext = Depends(
        require_workspace_roles(
            WorkspaceRole.ADMIN,
            WorkspaceRole.REVIEWER,
            WorkspaceRole.ANALYST,
        )
    ),
    db: Session = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
    task_dispatcher: TaskDispatcher = Depends(get_parse_task_dispatcher),
) -> DocumentUploadResponse:
    """
    Secure API-proxied multipart upload for PDF and DOCX files.

    Enforces chunked size cap (without trusting Content-Length), extension/MIME
    alignment, binary signatures, PDF encryption/page limits, DOCX ZIP-bomb/macro
    guards, private workspace-scoped SeaweedFS storage, and cleanup on failure.
    Never exposes storage credentials or raw SeaweedFS URLs to the frontend.
    """
    settings = get_settings()
    normalized_type = document_type.strip().lower() or "unknown"
    if normalized_type not in ALLOWED_DOCUMENT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid document_type value.",
        )

    spool = None
    storage_key: Optional[str] = None
    stored_in_object_store = False

    try:
        clean_filename = sanitize_filename(file.filename)
        ext, verified_mime = validate_extension_and_mime(clean_filename, file.content_type)
        spool, byte_size, sha256_hash = await read_upload_to_spooled_file(
            file,
            max_bytes=settings.storage_max_upload_bytes,
        )
        page_count = validate_file_signature_and_structure(
            spool,
            extension=ext,
            max_page_count=settings.max_page_count,
        )

        resolved_title = (title or Path(clean_filename).stem).strip()[:255] or "Untitled Document"
        doc_id = uuid4()
        version_id = uuid4()
        storage_key = build_workspace_object_key(
            workspace_id=ctx.workspace.id,
            document_id=doc_id,
            version_number=1,
            filename=clean_filename,
        )

        try:
            storage.put_object_stream(
                workspace_id=ctx.workspace.id,
                object_key=storage_key,
                stream=spool,
                content_type=verified_mime,
                metadata={"document-id": str(doc_id), "version-number": "1"},
            )
            stored_in_object_store = True
        except Exception as exc:
            logger.error(
                "Document storage upload failed",
                extra={
                    "workspace_id": str(ctx.workspace.id),
                    "user_id": str(ctx.user.id),
                    "request_id": get_request_id(request),
                    "error_type": type(exc).__name__,
                    "event": "document.storage_upload_failed",
                },
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Document storage is temporarily unavailable. Please try again.",
            ) from exc

        doc = Document(
            id=doc_id,
            workspace_id=ctx.workspace.id,
            title=resolved_title,
            document_type=normalized_type,
            status=DocumentStatus.ACTIVE.value,
            current_version_id=version_id,
            created_by=ctx.user.id,
        )
        version = DocumentVersion(
            id=version_id,
            workspace_id=ctx.workspace.id,
            document_id=doc_id,
            version_number=1,
            original_filename=clean_filename,
            mime_type=verified_mime,
            byte_size=byte_size,
            sha256_hash=sha256_hash,
            storage_key=storage_key,
            upload_status=UploadStatus.UPLOADED.value,
            processing_status=ProcessingStatus.UPLOADED.value,
            page_count=page_count,
            created_by=ctx.user.id,
        )
        db.add(doc)
        db.add(version)
        db.flush()

        record_audit_event(
            db,
            action="document.uploaded",
            resource_type="document",
            resource_id=str(doc.id),
            workspace_id=ctx.workspace.id,
            actor_user_id=ctx.user.id,
            request_id=get_request_id(request),
            ip_addr=get_client_ip(request),
            metadata={
                "version_number": 1,
                "mime_type": verified_mime,
                "byte_size": byte_size,
                "document_type": normalized_type,
                "page_count": page_count,
                "processing_status": ProcessingStatus.UPLOADED.value,
            },
        )
        try:
            db.commit()
        except Exception as exc:
            db.rollback()
            if stored_in_object_store and storage_key is not None:
                try:
                    storage.delete_object(workspace_id=ctx.workspace.id, object_key=storage_key)
                except Exception as cleanup_exc:
                    logger.error(
                        "Storage cleanup after DB failure failed",
                        extra={
                            "workspace_id": str(ctx.workspace.id),
                            "request_id": get_request_id(request),
                            "error_type": type(cleanup_exc).__name__,
                            "event": "document.storage_cleanup_failed",
                        },
                    )
            logger.error(
                "Document metadata persistence failed",
                extra={
                    "workspace_id": str(ctx.workspace.id),
                    "user_id": str(ctx.user.id),
                    "request_id": get_request_id(request),
                    "error_type": type(exc).__name__,
                    "event": "document.db_persist_failed",
                },
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to save document metadata.",
            ) from exc

        try:
            enqueue_document_parse(
                db,
                workspace_id=ctx.workspace.id,
                document_version_id=version_id,
                actor_user_id=ctx.user.id,
                request_id=get_request_id(request),
                ip_addr=get_client_ip(request),
                task_dispatcher=task_dispatcher,
                allow_retry=False,
                stale_minutes=settings.stale_processing_minutes,
            )
        except LifecycleError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"code": exc.error_code, "message": exc.message},
            ) from exc

        doc_loaded = db.execute(
            select(Document)
            .options(selectinload(Document.versions))
            .where(Document.id == doc.id, Document.workspace_id == ctx.workspace.id)
        ).scalar_one()
        ver_loaded = next(v for v in doc_loaded.versions if v.id == version_id)

        return DocumentUploadResponse(
            document=DocumentResponse.model_validate(doc_loaded),
            version=DocumentVersionResponse.model_validate(ver_loaded),
        )
    except UploadValidationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.error_code, "message": exc.message},
        ) from exc
    finally:
        if spool is not None:
            spool.close()
        await file.close()


@router.get("", response_model=DocumentListResponse)
def list_documents(
    processing_status: Optional[str] = Query(default=None),
    document_type: Optional[str] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(get_workspace_context),
    db: Session = Depends(get_db),
) -> DocumentListResponse:
    filters = [
        Document.workspace_id == ctx.workspace.id,
        Document.status != DocumentStatus.DELETED.value,
    ]
    if document_type:
        if document_type not in ALLOWED_DOCUMENT_TYPES:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid document_type filter.")
        filters.append(Document.document_type == document_type)

    query = select(Document).options(selectinload(Document.versions)).where(*filters)
    count_query = select(func.count(func.distinct(Document.id))).select_from(Document).where(*filters)

    if processing_status:
        valid_statuses = {s.value for s in ProcessingStatus}
        if processing_status not in valid_statuses:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid processing_status filter.")
        query = query.join(
            DocumentVersion,
            DocumentVersion.id == Document.current_version_id,
        ).where(
            DocumentVersion.workspace_id == ctx.workspace.id,
            DocumentVersion.processing_status == processing_status,
        )
        count_query = count_query.join(
            DocumentVersion,
            DocumentVersion.id == Document.current_version_id,
        ).where(
            DocumentVersion.workspace_id == ctx.workspace.id,
            DocumentVersion.processing_status == processing_status,
        )

    total = db.execute(count_query).scalar_one() or 0
    items = (
        db.execute(query.order_by(Document.updated_at.desc()).limit(limit).offset(offset))
        .scalars()
        .all()
    )
    return DocumentListResponse(
        items=[DocumentResponse.model_validate(doc) for doc in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/compare", response_model=DocumentComparisonResponse)
def compare_documents_endpoint(
    payload: DocumentComparisonRequest,
    request: Request,
    ctx: WorkspaceContext = Depends(get_workspace_context),
    db: Session = Depends(get_db),
    llm_provider: LLMProvider = Depends(get_llm_provider),
) -> DocumentComparisonResponse:
    """
    Compare two parsed documents or two versions of the same document inside
    the authorized workspace using deterministic diffing plus bounded Gemini
    change classification with dual-document evidence verification.
    """
    try:
        return compare_workspace_documents(
            db,
            workspace=ctx.workspace,
            source_document_id=payload.source_document_id,
            source_version_id=payload.source_version_id,
            target_document_id=payload.target_document_id,
            target_version_id=payload.target_version_id,
            actor_user_id=ctx.user.id,
            request_id=get_request_id(request),
            ip_addr=get_client_ip(request),
            llm_provider=llm_provider,
        )
    except ExtractionLifecycleError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.error_code, "message": exc.message},
        ) from exc
    except LLMUnavailableError as exc:
        http_status = (
            status.HTTP_409_CONFLICT
            if exc.error_code == "LLM_BLOCKED_LOCAL_ONLY"
            else status.HTTP_503_SERVICE_UNAVAILABLE
        )
        raise HTTPException(
            status_code=http_status,
            detail={"code": exc.error_code, "message": exc.detail_safe},
        ) from exc
    except LLMError as exc:
        http_status = (
            status.HTTP_503_SERVICE_UNAVAILABLE
            if exc.retryable
            else status.HTTP_502_BAD_GATEWAY
        )
        raise HTTPException(
            status_code=http_status,
            detail={"code": exc.error_code, "message": exc.detail_safe},
        ) from exc


@router.get("/{document_id}", response_model=DocumentResponse)
def get_document(
    document_id: UUID,
    ctx: WorkspaceContext = Depends(get_workspace_context),
    db: Session = Depends(get_db),
) -> DocumentResponse:
    doc = db.execute(
        select(Document)
        .options(selectinload(Document.versions))
        .where(
            Document.id == document_id,
            Document.workspace_id == ctx.workspace.id,
            Document.status != DocumentStatus.DELETED.value,
        )
    ).scalar_one_or_none()
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found.",
        )
    return DocumentResponse.model_validate(doc)


@router.get(
    "/{document_id}/versions/{version_id}/status",
    response_model=DocumentVersionStatusResponse,
)
def get_version_processing_status(
    document_id: UUID,
    version_id: UUID,
    ctx: WorkspaceContext = Depends(get_workspace_context),
    db: Session = Depends(get_db),
) -> DocumentVersionStatusResponse:
    version = _load_workspace_version(
        db,
        workspace_id=ctx.workspace.id,
        document_id=document_id,
        version_id=version_id,
    )
    return _to_version_status(version)


@router.get(
    "/{document_id}/versions/{version_id}/parsed",
    response_model=DocumentParsedContentResponse,
)
def get_version_parsed_content(
    document_id: UUID,
    version_id: UUID,
    page: Optional[int] = Query(default=None, ge=1),
    block_type: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(get_workspace_context),
    db: Session = Depends(get_db),
) -> DocumentParsedContentResponse:
    version = _load_workspace_version(
        db,
        workspace_id=ctx.workspace.id,
        document_id=document_id,
        version_id=version_id,
    )
    if version.processing_status != ProcessingStatus.COMPLETED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "DOCUMENT_NOT_READY",
                "message": f"Parsed content is unavailable while processing_status is '{version.processing_status}'.",
            },
        )

    if block_type is not None and block_type not in {b.value for b in BlockType}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid block_type filter.")

    page_filters = [
        DocumentPage.workspace_id == ctx.workspace.id,
        DocumentPage.document_version_id == version_id,
    ]
    if page is not None:
        page_filters.append(DocumentPage.page_number == page)
    pages = (
        db.execute(select(DocumentPage).where(*page_filters).order_by(DocumentPage.page_number.asc()))
        .scalars()
        .all()
    )

    block_filters = [
        DocumentBlock.workspace_id == ctx.workspace.id,
        DocumentBlock.document_version_id == version_id,
    ]
    if page is not None:
        block_filters.append(DocumentBlock.page_number == page)
    if block_type is not None:
        block_filters.append(DocumentBlock.block_type == block_type)

    total_blocks = db.execute(select(func.count(DocumentBlock.id)).where(*block_filters)).scalar_one() or 0
    blocks = (
        db.execute(
            select(DocumentBlock)
            .where(*block_filters)
            .order_by(DocumentBlock.block_order.asc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )

    return DocumentParsedContentResponse(
        version=_to_version_status(version),
        pages=[DocumentPageResponse.model_validate(p) for p in pages],
        blocks=[DocumentBlockResponse.model_validate(b) for b in blocks],
        total_blocks=total_blocks,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{document_id}/versions/{version_id}/retry",
    response_model=DocumentRetryResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def retry_version_processing(
    document_id: UUID,
    version_id: UUID,
    request: Request,
    ctx: WorkspaceContext = Depends(
        require_workspace_roles(
            WorkspaceRole.ADMIN,
            WorkspaceRole.REVIEWER,
            WorkspaceRole.ANALYST,
        )
    ),
    db: Session = Depends(get_db),
    task_dispatcher: TaskDispatcher = Depends(get_parse_task_dispatcher),
) -> DocumentRetryResponse:
    _load_workspace_version(
        db,
        workspace_id=ctx.workspace.id,
        document_id=document_id,
        version_id=version_id,
    )
    settings = get_settings()
    try:
        version = enqueue_document_parse(
            db,
            workspace_id=ctx.workspace.id,
            document_version_id=version_id,
            actor_user_id=ctx.user.id,
            request_id=get_request_id(request),
            ip_addr=get_client_ip(request),
            task_dispatcher=task_dispatcher,
            allow_retry=True,
            stale_minutes=settings.stale_processing_minutes,
        )
    except LifecycleError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.error_code, "message": exc.message},
        ) from exc

    return DocumentRetryResponse(version=_to_version_status(version))


@router.post(
    "/{document_id}/versions/{version_id}/index",
    response_model=DocumentIndexResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def index_document_version_endpoint(
    document_id: UUID,
    version_id: UUID,
    request: Request,
    ctx: WorkspaceContext = Depends(
        require_workspace_roles(
            WorkspaceRole.ADMIN,
            WorkspaceRole.REVIEWER,
            WorkspaceRole.ANALYST,
        )
    ),
    db: Session = Depends(get_db),
    index_dispatcher: IndexTaskDispatcher = Depends(get_index_task_dispatcher),
) -> DocumentIndexResponse:
    """Enqueue or retry asynchronous chunking & embedding for a completed document version."""
    _load_workspace_version(
        db,
        workspace_id=ctx.workspace.id,
        document_id=document_id,
        version_id=version_id,
    )
    settings = get_settings()
    try:
        version = enqueue_document_index(
            db,
            workspace_id=ctx.workspace.id,
            document_version_id=version_id,
            actor_user_id=ctx.user.id,
            request_id=get_request_id(request),
            ip_addr=get_client_ip(request),
            task_dispatcher=index_dispatcher,
            allow_reindex=True,
            stale_minutes=settings.stale_processing_minutes,
        )
    except LifecycleError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.error_code, "message": exc.message},
        ) from exc

    return DocumentIndexResponse(version=_to_version_status(version))


@router.get(
    "/{document_id}/versions/{version_id}/chunks",
    response_model=DocumentChunkListResponse,
)
def list_version_chunks(
    document_id: UUID,
    version_id: UUID,
    page: Optional[int] = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(get_workspace_context),
    db: Session = Depends(get_db),
) -> DocumentChunkListResponse:
    """List paginated retrieval chunks and source evidence links for an authorized version."""
    _load_workspace_version(
        db,
        workspace_id=ctx.workspace.id,
        document_id=document_id,
        version_id=version_id,
    )
    filters = [
        DocumentChunk.workspace_id == ctx.workspace.id,
        DocumentChunk.document_version_id == version_id,
    ]
    if page is not None:
        filters.append(DocumentChunk.page_start <= page)
        filters.append(DocumentChunk.page_end >= page)

    total = db.execute(select(func.count(DocumentChunk.id)).where(*filters)).scalar_one() or 0
    rows = (
        db.execute(
            select(DocumentChunk)
            .where(*filters)
            .order_by(DocumentChunk.chunk_index.asc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return DocumentChunkListResponse(
        items=[
            DocumentChunkResponse(
                id=ch.id,
                chunk_index=ch.chunk_index,
                text=ch.text,
                token_estimate=ch.token_estimate,
                page_start=ch.page_start,
                page_end=ch.page_end,
                section_path=ch.section_path,
                source_block_ids=list(ch.source_block_ids_json or []),
                primary_bbox=ch.primary_bbox_json,
                char_start=ch.char_start,
                char_end=ch.char_end,
                embedding_model=ch.embedding_model,
                embedding_dim=ch.embedding_dim,
                has_embedding=ch.embedding is not None,
            )
            for ch in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{document_id}/versions/{version_id}/extract",
    response_model=DocumentExtractionResponse,
)
def extract_version_intelligence(
    document_id: UUID,
    version_id: UUID,
    request: Request,
    ctx: WorkspaceContext = Depends(get_workspace_context),
    db: Session = Depends(get_db),
    llm_provider: LLMProvider = Depends(get_llm_provider),
) -> DocumentExtractionResponse:
    """
    Extract verified structured document intelligence (title, type, organizations,
    people, dates, monetary values, topics, and section summaries) with source
    quotes strictly from existing parsed document content.
    """
    try:
        return extract_document_intelligence(
            db,
            workspace=ctx.workspace,
            document_id=document_id,
            version_id=version_id,
            actor_user_id=ctx.user.id,
            request_id=get_request_id(request),
            ip_addr=get_client_ip(request),
            llm_provider=llm_provider,
        )
    except ExtractionLifecycleError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.error_code, "message": exc.message},
        ) from exc
    except LLMUnavailableError as exc:
        http_status = (
            status.HTTP_409_CONFLICT
            if exc.error_code == "LLM_BLOCKED_LOCAL_ONLY"
            else status.HTTP_503_SERVICE_UNAVAILABLE
        )
        raise HTTPException(
            status_code=http_status,
            detail={"code": exc.error_code, "message": exc.detail_safe},
        ) from exc
    except LLMError as exc:
        http_status = (
            status.HTTP_503_SERVICE_UNAVAILABLE
            if exc.retryable
            else status.HTTP_502_BAD_GATEWAY
        )
        raise HTTPException(
            status_code=http_status,
            detail={"code": exc.error_code, "message": exc.detail_safe},
        ) from exc


@router.post(
    "/{document_id}/versions/{version_id}/contract-analysis",
    response_model=ContractAnalysisResponse,
)
def analyze_version_contract(
    document_id: UUID,
    version_id: UUID,
    request: Request,
    ctx: WorkspaceContext = Depends(get_workspace_context),
    db: Session = Depends(get_db),
    llm_provider: LLMProvider = Depends(get_llm_provider),
) -> ContractAnalysisResponse:
    """
    Analyze an already-parsed document version for contract clauses, obligations,
    deadlines, termination/renewal conditions, and potential risks with verified
    verbatim source quotes. Does not constitute legal advice.
    """
    try:
        return analyze_workspace_contract(
            db,
            workspace=ctx.workspace,
            document_id=document_id,
            version_id=version_id,
            actor_user_id=ctx.user.id,
            request_id=get_request_id(request),
            ip_addr=get_client_ip(request),
            llm_provider=llm_provider,
        )
    except ExtractionLifecycleError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.error_code, "message": exc.message},
        ) from exc
    except LLMUnavailableError as exc:
        http_status = (
            status.HTTP_409_CONFLICT
            if exc.error_code == "LLM_BLOCKED_LOCAL_ONLY"
            else status.HTTP_503_SERVICE_UNAVAILABLE
        )
        raise HTTPException(
            status_code=http_status,
            detail={"code": exc.error_code, "message": exc.detail_safe},
        ) from exc
    except LLMError as exc:
        http_status = (
            status.HTTP_503_SERVICE_UNAVAILABLE
            if exc.retryable
            else status.HTTP_502_BAD_GATEWAY
        )
        raise HTTPException(
            status_code=http_status,
            detail={"code": exc.error_code, "message": exc.detail_safe},
        ) from exc


@router.get("/{document_id}/versions/{version_id}/file")
def stream_version_file(
    document_id: UUID,
    version_id: UUID,
    request: Request,
    ctx: WorkspaceContext = Depends(get_workspace_context),
    db: Session = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> StreamingResponse:
    """
    Stream original document bytes through an authorized API proxy.
    Never exposes SeaweedFS endpoints, credentials, or raw object URLs.
    """
    version = db.execute(
        select(DocumentVersion)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            DocumentVersion.id == version_id,
            DocumentVersion.document_id == document_id,
            DocumentVersion.workspace_id == ctx.workspace.id,
            Document.workspace_id == ctx.workspace.id,
            Document.status != DocumentStatus.DELETED.value,
        )
    ).scalar_one_or_none()
    if version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document version not found.",
        )

    try:
        chunk_iter = storage.iter_object_chunks(
            workspace_id=ctx.workspace.id,
            object_key=version.storage_key,
        )
        # Force initial access/auth check before sending HTTP 200 streaming headers.
        first_chunk = next(chunk_iter, None)
    except StorageAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Stored file not found.") from exc
    except Exception as exc:
        logger.error(
            "Document streaming read failed",
            extra={
                "workspace_id": str(ctx.workspace.id),
                "request_id": get_request_id(request),
                "error_type": type(exc).__name__,
                "event": "document.storage_read_failed",
            },
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Document storage is temporarily unavailable.",
        ) from exc

    record_audit_event(
        db,
        action="document.file_downloaded",
        resource_type="document_version",
        resource_id=str(version.id),
        workspace_id=ctx.workspace.id,
        actor_user_id=ctx.user.id,
        request_id=get_request_id(request),
        ip_addr=get_client_ip(request),
        metadata={"version_number": version.version_number, "byte_size": version.byte_size},
        commit=True,
    )

    safe_name = _SAFE_DOWNLOAD_RE.sub("_", Path(version.original_filename).name)[:120] or "document"

    def _body():
        if first_chunk is not None:
            yield first_chunk
        yield from chunk_iter

    return StreamingResponse(
        _body(),
        media_type=version.mime_type,
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.get(
    "/{document_id}/versions/{version_id}/download-url",
    response_model=PresignedDownloadResponse,
)
def get_version_download_url(
    document_id: UUID,
    version_id: UUID,
    request: Request,
    ctx: WorkspaceContext = Depends(get_workspace_context),
    db: Session = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> PresignedDownloadResponse:
    version = db.execute(
        select(DocumentVersion)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            DocumentVersion.id == version_id,
            DocumentVersion.document_id == document_id,
            DocumentVersion.workspace_id == ctx.workspace.id,
            Document.workspace_id == ctx.workspace.id,
            Document.status != DocumentStatus.DELETED.value,
        )
    ).scalar_one_or_none()
    if version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document version not found.",
        )

    try:
        download_url, expires_in = storage.generate_presigned_get_url(
            workspace_id=ctx.workspace.id,
            object_key=version.storage_key,
            download_filename=version.original_filename,
        )
    except StorageAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    record_audit_event(
        db,
        action="document.download_url_issued",
        resource_type="document_version",
        resource_id=str(version.id),
        workspace_id=ctx.workspace.id,
        actor_user_id=ctx.user.id,
        request_id=get_request_id(request),
        ip_addr=get_client_ip(request),
        metadata={"expires_in_seconds": expires_in, "version_number": version.version_number},
    )
    db.commit()

    return PresignedDownloadResponse(
        document_id=document_id,
        version_id=version_id,
        download_url=download_url,
        expires_in=expires_in,
    )


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def soft_delete_document(
    document_id: UUID,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_roles(WorkspaceRole.ADMIN)),
    db: Session = Depends(get_db),
) -> None:
    doc = db.execute(
        select(Document).where(
            Document.id == document_id,
            Document.workspace_id == ctx.workspace.id,
            Document.status != DocumentStatus.DELETED.value,
        )
    ).scalar_one_or_none()
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found.",
        )

    doc.status = DocumentStatus.DELETED.value
    record_audit_event(
        db,
        action="document.deleted",
        resource_type="document",
        resource_id=str(doc.id),
        workspace_id=ctx.workspace.id,
        actor_user_id=ctx.user.id,
        request_id=get_request_id(request),
        ip_addr=get_client_ip(request),
        metadata={"status": DocumentStatus.DELETED.value},
    )
    db.commit()
