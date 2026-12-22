from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.document import DocumentTypeLiteral, SearchResultItem


class QuestionRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=6, ge=1, le=12)
    document_ids: Optional[list[UUID]] = None
    document_types: Optional[list[DocumentTypeLiteral]] = None
    min_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)


class EvidenceItem(BaseModel):
    """Retrieved evidence unit passed to the LLM provider with a stable citation label."""

    source_id: str
    chunk_id: UUID
    document_id: UUID
    document_title: str
    document_type: str
    document_version_id: UUID
    version_number: int
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    section_path: Optional[str] = None
    text: str


class LLMGeneratedCitation(BaseModel):
    """Structured citation returned by an LLM referencing a supplied source_id."""

    source_id: str
    claim: Optional[str] = None
    quote: Optional[str] = None


class LLMQuestionAnswerOutput(BaseModel):
    """Validation contract for grounded Q&A output returned by an LLM."""

    answer: str
    sufficient_evidence: bool
    citations: list[LLMGeneratedCitation] = Field(default_factory=list)


class QACitation(BaseModel):
    """Grounded citation mapped strictly to an actual retrieved chunk and its metadata."""

    citation_id: str
    chunk_id: UUID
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
    claim: Optional[str] = None
    quote: Optional[str] = None


class QuestionResponse(BaseModel):
    answer: str
    sufficient_evidence: bool
    citations: list[QACitation]
    sources: list[SearchResultItem]
    llm_provider: str
    llm_model: str
    embedding_provider: str
    embedding_model: str
    embedding_dim: int
    disclaimer: str = (
        "This answer is generated solely from retrieved document excerpts for informational "
        "review and does not constitute legal advice."
    )
    score_note: str = (
        "Scores reflect normalized hybrid Reciprocal Rank Fusion (0-1) combining semantic "
        "similarity and keyword ranking, not legal correctness or confidence."
    )
