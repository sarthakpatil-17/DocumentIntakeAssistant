from datetime import datetime
from typing import Any, Literal, Optional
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
    processing_status: str = "uploaded"
    processing_attempts: int = 0
    page_count: Optional[int] = None
    ocr_used: bool = False
    ocr_engine: Optional[str] = None
    parser_name: Optional[str] = None
    parser_version: Optional[str] = None
    parse_summary_json: dict[str, Any] = Field(default_factory=dict)
    parse_duration_ms: Optional[int] = None
    processing_started_at: Optional[datetime] = None
    processing_completed_at: Optional[datetime] = None
    error_code: Optional[str] = None
    error_detail_safe: Optional[str] = None
    indexing_status: str = "not_indexed"
    chunk_count: int = 0
    embedding_model: Optional[str] = None
    embedding_dim: Optional[int] = None
    indexed_at: Optional[datetime] = None
    indexing_error_code: Optional[str] = None
    indexing_error_detail_safe: Optional[str] = None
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


class DocumentUploadResponse(BaseModel):
    """Response for API-proxied multipart upload (no raw SeaweedFS URLs exposed)."""

    document: DocumentResponse
    version: DocumentVersionResponse


class DocumentVersionStatusResponse(BaseModel):
    id: UUID
    document_id: UUID
    workspace_id: UUID
    version_number: int
    upload_status: str
    processing_status: str
    processing_attempts: int
    page_count: Optional[int] = None
    ocr_used: bool = False
    ocr_engine: Optional[str] = None
    parser_name: Optional[str] = None
    parser_version: Optional[str] = None
    parse_summary_json: dict[str, Any] = Field(default_factory=dict)
    parse_duration_ms: Optional[int] = None
    processing_started_at: Optional[datetime] = None
    processing_completed_at: Optional[datetime] = None
    error_code: Optional[str] = None
    error_detail_safe: Optional[str] = None
    indexing_status: str = "not_indexed"
    chunk_count: int = 0
    embedding_model: Optional[str] = None
    embedding_dim: Optional[int] = None
    indexed_at: Optional[datetime] = None
    indexing_error_code: Optional[str] = None
    indexing_error_detail_safe: Optional[str] = None
    updated_at: datetime


class DocumentPageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    page_number: int
    width_pt: Optional[float] = None
    height_pt: Optional[float] = None
    text_content: str
    char_count: int
    ocr_used: bool
    ocr_engine: Optional[str] = None
    ocr_confidence: Optional[float] = None
    has_images: bool


class DocumentBlockResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    page_id: Optional[UUID] = None
    page_number: Optional[int] = None
    block_order: int
    block_type: str
    heading_level: Optional[int] = None
    section_path: Optional[str] = None
    text: str
    table_json: Optional[dict[str, Any]] = None
    char_start: Optional[int] = None
    char_end: Optional[int] = None
    bbox_json: Optional[dict[str, float]] = None


class DocumentParsedContentResponse(BaseModel):
    version: DocumentVersionStatusResponse
    pages: list[DocumentPageResponse]
    blocks: list[DocumentBlockResponse]
    total_blocks: int
    limit: int
    offset: int


class DocumentRetryResponse(BaseModel):
    version: DocumentVersionStatusResponse


class DocumentIndexResponse(BaseModel):
    version: DocumentVersionStatusResponse


class DocumentChunkResponse(BaseModel):
    id: UUID
    chunk_index: int
    text: str
    token_estimate: int
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    section_path: Optional[str] = None
    source_block_ids: list[str] = Field(default_factory=list)
    primary_bbox: Optional[dict[str, float]] = None
    char_start: Optional[int] = None
    char_end: Optional[int] = None
    embedding_model: Optional[str] = None
    embedding_dim: Optional[int] = None
    has_embedding: bool = False


class DocumentChunkListResponse(BaseModel):
    items: list[DocumentChunkResponse]
    total: int
    limit: int
    offset: int


SearchModeLiteral = Literal["hybrid", "semantic", "keyword"]
SearchMatchTypeLiteral = Literal["hybrid", "semantic", "keyword"]


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=8, ge=1, le=20)
    document_ids: Optional[list[UUID]] = None
    document_types: Optional[list[DocumentTypeLiteral]] = None
    min_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    search_mode: SearchModeLiteral = "hybrid"


class SearchResultItem(BaseModel):
    chunk_id: UUID
    score: float = Field(
        ge=0.0,
        le=1.0,
        description="Normalized retrieval relevance score in [0, 1]; not a measure of legal confidence.",
    )
    semantic_score: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Cosine vector similarity in [0, 1] when matched by semantic search.",
    )
    keyword_score: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Normalized full-text keyword score (ts_rank_cd) in [0, 1] when matched by keyword search.",
    )
    rrf_score: Optional[float] = Field(
        default=None,
        ge=0.0,
        description="Raw Reciprocal Rank Fusion score combining semantic and keyword ranks.",
    )
    semantic_rank: Optional[int] = Field(
        default=None,
        ge=1,
        description="1-based rank in semantic retrieval results.",
    )
    keyword_rank: Optional[int] = Field(
        default=None,
        ge=1,
        description="1-based rank in keyword retrieval results.",
    )
    match_type: Optional[SearchMatchTypeLiteral] = Field(
        default=None,
        description="Which retrieval signal(s) matched this chunk: hybrid, semantic, or keyword.",
    )
    text: str
    document_id: UUID
    document_title: str
    document_type: str
    document_version_id: UUID
    version_number: int
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    section_path: Optional[str] = None
    source_block_ids: list[str] = Field(default_factory=list)
    bbox_json: Optional[dict[str, float]] = None


class SearchResponse(BaseModel):
    results: list[SearchResultItem]
    total: int
    embedding_provider: str
    embedding_model: str
    embedding_dim: int
    search_mode: SearchModeLiteral = "hybrid"
    rrf_k: int = 60
    semantic_result_count: int = 0
    keyword_result_count: int = 0
    keyword_fallback_used: bool = False
    score_note: str = (
        "Scores reflect normalized hybrid Reciprocal Rank Fusion (0-1) combining semantic "
        "similarity and keyword ranking, not legal correctness or confidence."
    )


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
