from pathlib import Path
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import (
    WorkspaceContext,
    get_client_ip,
    get_request_id,
    get_storage_service,
    get_workspace_context,
    require_workspace_roles,
)
from app.core.config import get_settings
from app.core.database import get_db
from app.db.models import Document, DocumentStatus, DocumentVersion, UploadStatus, WorkspaceRole
from app.schemas.document import (
    DocumentCreateRequest,
    DocumentCreateResponse,
    DocumentListResponse,
    DocumentResponse,
    DocumentVersionResponse,
    PresignedDownloadResponse,
)
from app.services.audit import record_audit_event
from app.services.storage import (
    StorageAccessError,
    StorageService,
    build_workspace_object_key,
    validate_upload_file_metadata,
)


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


@router.get("", response_model=DocumentListResponse)
def list_documents(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(get_workspace_context),
    db: Session = Depends(get_db),
) -> DocumentListResponse:
    base_filter = (
        Document.workspace_id == ctx.workspace.id,
        Document.status != DocumentStatus.DELETED.value,
    )
    total = db.execute(select(func.count(Document.id)).where(*base_filter)).scalar_one() or 0
    items = (
        db.execute(
            select(Document)
            .options(selectinload(Document.versions))
            .where(*base_filter)
            .order_by(Document.updated_at.desc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return DocumentListResponse(
        items=[DocumentResponse.model_validate(doc) for doc in items],
        total=total,
        limit=limit,
        offset=offset,
    )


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
