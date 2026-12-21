from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


DocumentTypeLiteral = Literal[
    "nda",
    "msa",
    "employment",
    "commercial_lease",
    "generic_contract",
    "unknown",
]


class DocumentCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    document_type: DocumentTypeLiteral = "unknown"
    original_filename: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(min_length=1, max_length=120)
    byte_size: int = Field(gt=0)
    sha256_hash: Optional[str] = Field(default=None, min_length=64, max_length=64)


class DocumentVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    document_id: UUID
    version_number: int
    original_filename: str
    mime_type: str
    byte_size: int
    sha256_hash: Optional[str] = None
    storage_key: str
    upload_status: str
    created_by: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    title: str
    document_type: str
    status: str
    current_version_id: Optional[UUID] = None
    created_by: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime
    versions: list[DocumentVersionResponse] = Field(default_factory=list)


class DocumentCreateResponse(BaseModel):
    document: DocumentResponse
    version: DocumentVersionResponse
    upload_url: str
    upload_url_expires_in: int


class DocumentListResponse(BaseModel):
    items: list[DocumentResponse]
    total: int
    limit: int
    offset: int


class PresignedDownloadResponse(BaseModel):
    document_id: UUID
    version_id: UUID
    download_url: str
    expires_in: int
