from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.extraction import ExtractionEvidence


DiffChangeType = Literal["added", "removed", "modified", "formatting_only"]
ComparisonImpact = Literal["low", "medium", "high"]
ComparisonCategory = Literal[
    "content",
    "date_deadline",
    "monetary_payment",
    "parties_responsibilities",
    "obligations",
    "confidentiality",
    "termination",
    "renewal",
    "liability",
    "indemnification",
    "intellectual_property",
    "dispute_governing_law",
    "other",
]


# ---------------------------------------------------------------------------
# Request schema
# ---------------------------------------------------------------------------


class DocumentComparisonRequest(BaseModel):
    source_document_id: UUID
    source_version_id: UUID
    target_document_id: UUID
    target_version_id: UUID


# ---------------------------------------------------------------------------
# Internal diff unit fed to the LLM classifier
# ---------------------------------------------------------------------------


class DiffPromptItem(BaseModel):
    diff_id: str
    change_type: Literal["added", "removed", "modified"]
    source_section: Optional[str] = None
    source_page: Optional[int] = None
    source_text: Optional[str] = None
    target_section: Optional[str] = None
    target_page: Optional[int] = None
    target_text: Optional[str] = None


# ---------------------------------------------------------------------------
# LLM-facing structured schema
# ---------------------------------------------------------------------------


class LLMClassifiedChange(BaseModel):
    diff_id: str
    category: ComparisonCategory = "content"
    impact: ComparisonImpact = "medium"
    title: str
    explanation: str
    source_quote: Optional[str] = None
    target_quote: Optional[str] = None


class LLMDocumentComparisonOutput(BaseModel):
    summary: str = ""
    changes: list[LLMClassifiedChange] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# API response schema
# ---------------------------------------------------------------------------


class ComparedDocumentRef(BaseModel):
    document_id: UUID
    version_id: UUID
    version_number: int
    title: str
    original_filename: str
    document_type: str


class ComparisonStats(BaseModel):
    added_count: int = 0
    removed_count: int = 0
    modified_count: int = 0
    formatting_only_count: int = 0
    unchanged_count: int = 0


class TextDiffItem(BaseModel):
    diff_id: str
    change_type: DiffChangeType
    similarity: Optional[float] = None
    source_text: Optional[str] = None
    target_text: Optional[str] = None
    source_evidence: Optional[ExtractionEvidence] = None
    target_evidence: Optional[ExtractionEvidence] = None


class ClassifiedChangeResponse(BaseModel):
    diff_id: str
    change_type: Literal["added", "removed", "modified"]
    category: ComparisonCategory
    impact: ComparisonImpact
    title: str
    explanation: str
    source_evidence: Optional[ExtractionEvidence] = None
    target_evidence: Optional[ExtractionEvidence] = None


class ComparisonMetadata(BaseModel):
    source_origin: Literal["blocks", "chunks", "none"] = "none"
    target_origin: Literal["blocks", "chunks", "none"] = "none"
    total_substantive_diffs: int = 0
    diff_items_analyzed: int = 0
    batches_processed: int = 0
    truncated: bool = False
    rejected_evidence_count: int = 0
    llm_called: bool = False


class DocumentComparisonResponse(BaseModel):
    source: ComparedDocumentRef
    target: ComparedDocumentRef
    same_document: bool = False
    sufficient_content: bool = True
    identical: bool = False
    formatting_only_differences: bool = False
    message: Optional[str] = None
    summary: Optional[str] = None
    stats: ComparisonStats = Field(default_factory=ComparisonStats)
    diffs: list[TextDiffItem] = Field(default_factory=list)
    important_changes: list[ClassifiedChangeResponse] = Field(default_factory=list)
    llm_provider: str
    llm_model: str
    metadata: ComparisonMetadata = Field(default_factory=ComparisonMetadata)
    disclaimer: str = (
        "Document comparison highlights textual and clause differences for informational review "
        "only and does not constitute legal advice."
    )
