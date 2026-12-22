from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.extraction import (
    ExtractionEvidence,
    ExtractionMetadata,
    LLMEvidenceRef,
)


ContractClauseType = Literal[
    "payment",
    "confidentiality",
    "termination",
    "renewal",
    "liability",
    "indemnification",
    "intellectual_property",
    "dispute_resolution",
    "governing_law",
    "other",
]

CORE_CLAUSE_TYPES: tuple[ContractClauseType, ...] = (
    "payment",
    "confidentiality",
    "termination",
    "renewal",
    "liability",
    "indemnification",
    "intellectual_property",
    "dispute_resolution",
    "governing_law",
)

RiskSeverity = Literal["low", "medium", "high"]
ClauseStatus = Literal["found", "not_found_in_document", "not_located_in_sample"]


# ---------------------------------------------------------------------------
# LLM-facing structured schema
# ---------------------------------------------------------------------------


class LLMContractTextField(BaseModel):
    value: Optional[str] = None
    evidence: Optional[LLMEvidenceRef] = None


class LLMContractDateField(BaseModel):
    date_text: Optional[str] = None
    normalized_date: Optional[str] = None
    evidence: Optional[LLMEvidenceRef] = None


class LLMContractParty(BaseModel):
    name: str
    role: Optional[str] = None
    evidence: LLMEvidenceRef


class LLMContractObligation(BaseModel):
    party: str
    obligation: str
    deadline_or_timing: Optional[str] = None
    evidence: LLMEvidenceRef


class LLMContractDeadline(BaseModel):
    title: str
    date_or_timing: str
    party: Optional[str] = None
    evidence: LLMEvidenceRef


class LLMContractClause(BaseModel):
    clause_type: ContractClauseType = "other"
    title: str
    summary: str
    notice_period: Optional[str] = None
    auto_renewal: Optional[bool] = None
    evidence: LLMEvidenceRef


class LLMContractRisk(BaseModel):
    title: str
    category: str
    severity: RiskSeverity = "medium"
    explanation: str
    relevant_clause: Optional[str] = None
    clause_present: bool = True
    evidence: Optional[LLMEvidenceRef] = None


class LLMContractAnalysisOutput(BaseModel):
    contract_type: Optional[LLMContractTextField] = None
    parties: list[LLMContractParty] = Field(default_factory=list)
    effective_date: Optional[LLMContractDateField] = None
    expiry_date: Optional[LLMContractDateField] = None
    obligations: list[LLMContractObligation] = Field(default_factory=list)
    deadlines: list[LLMContractDeadline] = Field(default_factory=list)
    clauses: list[LLMContractClause] = Field(default_factory=list)
    risks: list[LLMContractRisk] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Verified API response schema
# ---------------------------------------------------------------------------


class ContractFieldResponse(BaseModel):
    value: Optional[str] = None
    status: ClauseStatus = "not_found_in_document"
    evidence: Optional[ExtractionEvidence] = None


class ContractDateResponse(BaseModel):
    date_text: Optional[str] = None
    normalized_date: Optional[str] = None
    status: ClauseStatus = "not_found_in_document"
    evidence: Optional[ExtractionEvidence] = None


class ContractPartyResponse(BaseModel):
    name: str
    role: Optional[str] = None
    evidence: ExtractionEvidence


class ContractObligationResponse(BaseModel):
    party: str
    obligation: str
    deadline_or_timing: Optional[str] = None
    evidence: ExtractionEvidence


class ContractDeadlineResponse(BaseModel):
    title: str
    date_or_timing: str
    party: Optional[str] = None
    evidence: ExtractionEvidence


class ContractClauseResponse(BaseModel):
    clause_type: ContractClauseType
    title: str
    summary: str
    notice_period: Optional[str] = None
    auto_renewal: Optional[bool] = None
    evidence: ExtractionEvidence


class ClauseCoverageItem(BaseModel):
    clause_type: ContractClauseType
    status: ClauseStatus
    count: int = 0


class ContractRiskResponse(BaseModel):
    title: str
    category: str
    severity: RiskSeverity
    explanation: str
    relevant_clause: Optional[str] = None
    clause_present: bool = True
    evidence: Optional[ExtractionEvidence] = None


class ContractAnalysisResponse(BaseModel):
    document_id: UUID
    document_version_id: UUID
    version_number: int
    source_document_title: str
    source_document_type: str
    sufficient_content: bool = True
    message: Optional[str] = None
    contract_type: ContractFieldResponse = Field(default_factory=ContractFieldResponse)
    parties: list[ContractPartyResponse] = Field(default_factory=list)
    effective_date: ContractDateResponse = Field(default_factory=ContractDateResponse)
    expiry_date: ContractDateResponse = Field(default_factory=ContractDateResponse)
    obligations: list[ContractObligationResponse] = Field(default_factory=list)
    deadlines: list[ContractDeadlineResponse] = Field(default_factory=list)
    clauses: list[ContractClauseResponse] = Field(default_factory=list)
    clause_coverage: list[ClauseCoverageItem] = Field(default_factory=list)
    risks: list[ContractRiskResponse] = Field(default_factory=list)
    llm_provider: str
    llm_model: str
    metadata: ExtractionMetadata = Field(default_factory=ExtractionMetadata)
    disclaimer: str = (
        "This contract analysis is generated for informational review only and does not "
        "constitute legal advice. Verify all findings and omitted clauses with qualified legal counsel."
    )
