from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Internal source unit fed to the LLM extractor
# ---------------------------------------------------------------------------


class ExtractionSourceUnit(BaseModel):
    """Bounded parsed excerpt supplied to the LLM with authoritative metadata."""

    source_id: str
    chunk_id: Optional[UUID] = None
    source_block_ids: list[str] = Field(default_factory=list)
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    section_path: Optional[str] = None
    bbox_json: Optional[dict[str, float]] = None
    text: str


# ---------------------------------------------------------------------------
# Gemini / LLM-facing structured output schema (kept flat & clean for JSON mode)
# ---------------------------------------------------------------------------


class LLMEvidenceRef(BaseModel):
    source_id: str
    quote: str


class LLMExtractedField(BaseModel):
    value: Optional[str] = None
    evidence: Optional[LLMEvidenceRef] = None


class LLMExtractedEntity(BaseModel):
    name: str
    entity_type: Literal["organization", "person"]
    role_or_context: Optional[str] = None
    evidence: LLMEvidenceRef


class LLMExtractedDate(BaseModel):
    date_text: str
    normalized_date: Optional[str] = None
    label: str
    evidence: LLMEvidenceRef


class LLMExtractedMoney(BaseModel):
    amount_text: str
    currency: Optional[str] = None
    context: str
    evidence: LLMEvidenceRef


class LLMExtractedTopic(BaseModel):
    term: str
    category: Literal["topic", "key_term"] = "topic"
    evidence: LLMEvidenceRef


class LLMExtractedSectionSummary(BaseModel):
    section_title: str
    summary: str
    evidence: LLMEvidenceRef


class LLMDocumentExtractionOutput(BaseModel):
    document_title: Optional[LLMExtractedField] = None
    document_type: Optional[LLMExtractedField] = None
    organizations: list[LLMExtractedEntity] = Field(default_factory=list)
    people: list[LLMExtractedEntity] = Field(default_factory=list)
    dates: list[LLMExtractedDate] = Field(default_factory=list)
    monetary_values: list[LLMExtractedMoney] = Field(default_factory=list)
    key_topics: list[LLMExtractedTopic] = Field(default_factory=list)
    sections: list[LLMExtractedSectionSummary] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Verified API response schema
# ---------------------------------------------------------------------------


class ExtractionEvidence(BaseModel):
    source_id: str
    quote: str
    chunk_id: Optional[UUID] = None
    source_block_ids: list[str] = Field(default_factory=list)
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    section_path: Optional[str] = None
    bbox_json: Optional[dict[str, float]] = None


class ExtractedFieldResponse(BaseModel):
    value: Optional[str] = None
    found: bool = False
    evidence: Optional[ExtractionEvidence] = None


class ExtractedEntityResponse(BaseModel):
    name: str
    entity_type: Literal["organization", "person"]
    role_or_context: Optional[str] = None
    evidence: ExtractionEvidence


class ExtractedDateResponse(BaseModel):
    date_text: str
    normalized_date: Optional[str] = None
    label: str
    evidence: ExtractionEvidence


class ExtractedMoneyResponse(BaseModel):
    amount_text: str
    currency: Optional[str] = None
    context: str
    evidence: ExtractionEvidence


class ExtractedTopicResponse(BaseModel):
    term: str
    category: Literal["topic", "key_term"] = "topic"
    evidence: ExtractionEvidence


class ExtractedSectionSummaryResponse(BaseModel):
    section_title: str
    summary: str
    evidence: ExtractionEvidence


class ExtractionMetadata(BaseModel):
    source_origin: Literal["chunks", "blocks", "none"] = "none"
    total_source_units: int = 0
    source_units_processed: int = 0
    batches_processed: int = 0
    truncated: bool = False
    rejected_evidence_count: int = 0


class DocumentExtractionResponse(BaseModel):
    document_id: UUID
    document_version_id: UUID
    version_number: int
    source_document_title: str
    source_document_type: str
    sufficient_content: bool = True
    message: Optional[str] = None
    document_title: ExtractedFieldResponse = Field(default_factory=ExtractedFieldResponse)
    document_type: ExtractedFieldResponse = Field(default_factory=ExtractedFieldResponse)
    organizations: list[ExtractedEntityResponse] = Field(default_factory=list)
    people: list[ExtractedEntityResponse] = Field(default_factory=list)
    dates: list[ExtractedDateResponse] = Field(default_factory=list)
    monetary_values: list[ExtractedMoneyResponse] = Field(default_factory=list)
    key_topics: list[ExtractedTopicResponse] = Field(default_factory=list)
    sections: list[ExtractedSectionSummaryResponse] = Field(default_factory=list)
    llm_provider: str
    llm_model: str
    metadata: ExtractionMetadata = Field(default_factory=ExtractionMetadata)
    disclaimer: str = (
        "Extracted fields are generated from parsed document content with verified source quotes "
        "for informational review and do not constitute legal advice."
    )
