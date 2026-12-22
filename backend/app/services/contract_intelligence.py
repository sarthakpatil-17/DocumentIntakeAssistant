import re
from typing import Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    Document,
    DocumentStatus,
    DocumentVersion,
    ProcessingStatus,
    Workspace,
)
from app.schemas.contract import (
    CORE_CLAUSE_TYPES,
    ClauseCoverageItem,
    ClauseStatus,
    ContractAnalysisResponse,
    ContractClauseResponse,
    ContractDateResponse,
    ContractDeadlineResponse,
    ContractFieldResponse,
    ContractObligationResponse,
    ContractPartyResponse,
    ContractRiskResponse,
    LLMContractAnalysisOutput,
)
from app.schemas.extraction import ExtractionMetadata, ExtractionSourceUnit
from app.services.audit import record_audit_event
from app.services.document_extraction import (
    MIN_CONTENT_NON_WS_CHARS,
    SUPPORTED_EXTRACTION_MIME_TYPES,
    ExtractionLifecycleError,
    _build_batches,
    _load_source_units,
    _normalize_whitespace,
    _verify_evidence,
)
from app.services.llm_service import LLMError, LLMProvider, assert_cloud_llm_allowed


MAX_CONTRACT_ITEMS_PER_CATEGORY = 30

_CONTRACT_SIGNAL_RE = re.compile(
    r"(?:\$|₹|€|£|\b(?:usd|inr|eur|gbp|party|parties|agreement|contract|effective|expir|term|terminat|notice|renew|auto-renew|confidential|nda|liabilit|indemnif|intellectual\s+property|copyright|ownership|license|dispute|arbitrat|governing\s+law|jurisdiction|payment|invoice|fee|deadline|obligation|breach|remedy)\b|\d{4}-\d{2}-\d{2}|\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b)",
    re.IGNORECASE,
)

_SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}

_MISSING_CLAUSE_GUIDANCE: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "confidentiality",
        "No confidentiality clause located",
        "missing_confidentiality",
        "medium",
        "No confidentiality provision was detected in the parsed contract text. Verify whether confidentiality is addressed in a separate NDA or addendum.",
    ),
    (
        "dispute_resolution",
        "No dispute resolution clause located",
        "missing_dispute_resolution",
        "low",
        "No dispute resolution provision was detected in the parsed contract text. Confirm with legal counsel whether escalation, mediation, arbitration, or court venue terms are needed.",
    ),
    (
        "governing_law",
        "No governing law clause located",
        "missing_governing_law",
        "low",
        "No governing law provision was detected in the parsed contract text. Confirm which jurisdiction applies with legal counsel.",
    ),
)


def _normalize_iso(val: Optional[str]) -> Optional[str]:
    if not val:
        return None
    stripped = val.strip()
    return stripped if re.fullmatch(r"\d{4}-\d{2}-\d{2}", stripped) else None


def _merge_contract_batch(
    raw: LLMContractAnalysisOutput,
    source_map: dict[str, ExtractionSourceUnit],
    *,
    acc_contract_type: Optional[ContractFieldResponse],
    acc_effective_date: Optional[ContractDateResponse],
    acc_expiry_date: Optional[ContractDateResponse],
    parties: dict[str, ContractPartyResponse],
    obligations: dict[str, ContractObligationResponse],
    deadlines: dict[str, ContractDeadlineResponse],
    clauses: dict[str, ContractClauseResponse],
    quote_backed_risks: dict[str, ContractRiskResponse],
) -> tuple[
    Optional[ContractFieldResponse],
    Optional[ContractDateResponse],
    Optional[ContractDateResponse],
    int,
]:
    rejected = 0

    if raw.contract_type and raw.contract_type.value and raw.contract_type.value.strip():
        ev = _verify_evidence(raw.contract_type.evidence, source_map)
        if ev is not None:
            if acc_contract_type is None:
                acc_contract_type = ContractFieldResponse(
                    value=raw.contract_type.value.strip(),
                    status="found",
                    evidence=ev,
                )
        else:
            rejected += 1

    if raw.effective_date and raw.effective_date.date_text and raw.effective_date.date_text.strip():
        ev = _verify_evidence(raw.effective_date.evidence, source_map)
        if ev is not None:
            if acc_effective_date is None:
                acc_effective_date = ContractDateResponse(
                    date_text=raw.effective_date.date_text.strip(),
                    normalized_date=_normalize_iso(raw.effective_date.normalized_date),
                    status="found",
                    evidence=ev,
                )
        else:
            rejected += 1

    if raw.expiry_date and raw.expiry_date.date_text and raw.expiry_date.date_text.strip():
        ev = _verify_evidence(raw.expiry_date.evidence, source_map)
        if ev is not None:
            if acc_expiry_date is None:
                acc_expiry_date = ContractDateResponse(
                    date_text=raw.expiry_date.date_text.strip(),
                    normalized_date=_normalize_iso(raw.expiry_date.normalized_date),
                    status="found",
                    evidence=ev,
                )
        else:
            rejected += 1

    for party in raw.parties:
        name = (party.name or "").strip()
        if not name:
            continue
        ev = _verify_evidence(party.evidence, source_map)
        if ev is None:
            rejected += 1
            continue
        key = _normalize_whitespace(name)
        if key not in parties and len(parties) < MAX_CONTRACT_ITEMS_PER_CATEGORY:
            parties[key] = ContractPartyResponse(
                name=name,
                role=party.role.strip() if party.role and party.role.strip() else None,
                evidence=ev,
            )

    for ob in raw.obligations:
        party = (ob.party or "").strip()
        text = (ob.obligation or "").strip()
        if not party or not text:
            continue
        ev = _verify_evidence(ob.evidence, source_map)
        if ev is None:
            rejected += 1
            continue
        key = f"{_normalize_whitespace(party)}::{_normalize_whitespace(text)}"
        if key not in obligations and len(obligations) < MAX_CONTRACT_ITEMS_PER_CATEGORY:
            obligations[key] = ContractObligationResponse(
                party=party,
                obligation=text,
                deadline_or_timing=(
                    ob.deadline_or_timing.strip()
                    if ob.deadline_or_timing and ob.deadline_or_timing.strip()
                    else None
                ),
                evidence=ev,
            )

    for dl in raw.deadlines:
        title = (dl.title or "").strip()
        timing = (dl.date_or_timing or "").strip()
        if not title or not timing:
            continue
        ev = _verify_evidence(dl.evidence, source_map)
        if ev is None:
            rejected += 1
            continue
        key = f"{_normalize_whitespace(title)}::{_normalize_whitespace(timing)}"
        if key not in deadlines and len(deadlines) < MAX_CONTRACT_ITEMS_PER_CATEGORY:
            deadlines[key] = ContractDeadlineResponse(
                title=title,
                date_or_timing=timing,
                party=dl.party.strip() if dl.party and dl.party.strip() else None,
                evidence=ev,
            )

    for cl in raw.clauses:
        title = (cl.title or "").strip()
        summary = (cl.summary or "").strip()
        if not title or not summary:
            continue
        ev = _verify_evidence(cl.evidence, source_map)
        if ev is None:
            rejected += 1
            continue
        key = f"{cl.clause_type}::{_normalize_whitespace(title)}"
        if key not in clauses and len(clauses) < MAX_CONTRACT_ITEMS_PER_CATEGORY:
            clauses[key] = ContractClauseResponse(
                clause_type=cl.clause_type,
                title=title,
                summary=summary,
                notice_period=(
                    cl.notice_period.strip()
                    if cl.notice_period and cl.notice_period.strip()
                    else None
                ),
                auto_renewal=cl.auto_renewal,
                evidence=ev,
            )

    for rk in raw.risks:
        title = (rk.title or "").strip()
        category = (rk.category or "").strip() or "general"
        explanation = (rk.explanation or "").strip()
        if not title or not explanation:
            continue
        # Only accept quote-backed risks from individual batches; missing-clause
        # risks are computed deterministically ONLY after checking full coverage.
        if not rk.clause_present:
            continue
        ev = _verify_evidence(rk.evidence, source_map)
        if ev is None:
            rejected += 1
            continue
        key = f"{_normalize_whitespace(category)}::{_normalize_whitespace(title)}"
        if key not in quote_backed_risks and len(quote_backed_risks) < MAX_CONTRACT_ITEMS_PER_CATEGORY:
            quote_backed_risks[key] = ContractRiskResponse(
                title=title,
                category=category,
                severity=rk.severity,
                explanation=explanation,
                relevant_clause=(
                    rk.relevant_clause.strip()
                    if rk.relevant_clause and rk.relevant_clause.strip()
                    else None
                ),
                clause_present=True,
                evidence=ev,
            )

    return acc_contract_type, acc_effective_date, acc_expiry_date, rejected


def _build_missing_status(truncated: bool) -> ClauseStatus:
    return "not_located_in_sample" if truncated else "not_found_in_document"


def analyze_workspace_contract(
    db: Session,
    *,
    workspace: Workspace,
    document_id: UUID,
    version_id: UUID,
    actor_user_id: Optional[UUID],
    request_id: Optional[str],
    ip_addr: Optional[str],
    llm_provider: LLMProvider,
) -> ContractAnalysisResponse:
    """
    Analyze an already-parsed document version for contract clauses, obligations,
    deadlines, and potential risks with verbatim quote verification.

    - Reuses M6.1 parsed source loading, bounded batching, and quote verification.
    - Explicitly distinguishes clauses absent from the full parsed text versus
      clauses not located within a truncated long-document sample.
    - Emits missing-clause risk flags ONLY when the entire parsed document was analyzed.
    """
    row = db.execute(
        select(Document, DocumentVersion)
        .join(DocumentVersion, DocumentVersion.document_id == Document.id)
        .where(
            Document.id == document_id,
            Document.workspace_id == workspace.id,
            Document.status != DocumentStatus.DELETED.value,
            DocumentVersion.id == version_id,
            DocumentVersion.workspace_id == workspace.id,
        )
    ).first()
    if row is None:
        raise ExtractionLifecycleError(
            404,
            "DOCUMENT_VERSION_NOT_FOUND",
            "Document version not found.",
        )

    doc, version = row

    if version.mime_type not in SUPPORTED_EXTRACTION_MIME_TYPES:
        raise ExtractionLifecycleError(
            422,
            "EXTRACTION_UNSUPPORTED_FORMAT",
            f"Contract analysis is not supported for MIME type '{version.mime_type}'.",
        )

    if version.processing_status != ProcessingStatus.COMPLETED.value:
        raise ExtractionLifecycleError(
            409,
            "DOCUMENT_NOT_READY",
            f"Contract analysis is unavailable while processing_status is '{version.processing_status}'.",
        )

    assert_cloud_llm_allowed(
        workspace.data_residency_policy,
        provider_name=llm_provider.provider_name,
    )

    units, source_origin = _load_source_units(
        db,
        workspace_id=workspace.id,
        version_id=version.id,
    )
    total_non_ws = sum(len("".join(u.text.split())) for u in units)

    if not units or total_non_ws < MIN_CONTENT_NON_WS_CHARS:
        record_audit_event(
            db,
            action="document.contract_analyzed",
            resource_type="document_version",
            resource_id=str(version.id),
            workspace_id=workspace.id,
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip_addr=ip_addr,
            metadata={
                "llm_provider": llm_provider.provider_name,
                "llm_model": llm_provider.model_name,
                "sufficient_content": False,
                "batches_processed": 0,
                "truncated": False,
                "rejected_evidence_count": 0,
                "clause_count": 0,
                "obligation_count": 0,
                "risk_count": 0,
                "high_risk_count": 0,
            },
            commit=True,
        )
        return ContractAnalysisResponse(
            document_id=doc.id,
            document_version_id=version.id,
            version_number=version.version_number,
            source_document_title=doc.title,
            source_document_type=doc.document_type,
            sufficient_content=False,
            message="Insufficient parsed content to perform contract analysis.",
            llm_provider=llm_provider.provider_name,
            llm_model=llm_provider.model_name,
            metadata=ExtractionMetadata(
                source_origin=source_origin,  # type: ignore[arg-type]
                total_source_units=len(units),
                source_units_processed=0,
                batches_processed=0,
                truncated=False,
                rejected_evidence_count=0,
            ),
        )

    batches, truncated = _build_batches(units, signal_pattern=_CONTRACT_SIGNAL_RE)

    acc_contract_type: Optional[ContractFieldResponse] = None
    acc_effective_date: Optional[ContractDateResponse] = None
    acc_expiry_date: Optional[ContractDateResponse] = None
    parties: dict[str, ContractPartyResponse] = {}
    obligations: dict[str, ContractObligationResponse] = {}
    deadlines: dict[str, ContractDeadlineResponse] = {}
    clauses: dict[str, ContractClauseResponse] = {}
    quote_backed_risks: dict[str, ContractRiskResponse] = {}
    rejected_total = 0
    processed_units = 0

    for batch in batches:
        processed_units += len(batch)
        source_map = {u.source_id.upper(): u for u in batch}
        try:
            raw_output = llm_provider.analyze_contract(
                evidence=batch,
                document_title=doc.title,
                document_type_hint=doc.document_type,
            )
            validated = (
                raw_output
                if isinstance(raw_output, LLMContractAnalysisOutput)
                else LLMContractAnalysisOutput.model_validate(raw_output)
            )
        except LLMError:
            raise
        except Exception as exc:
            raise LLMError(
                "LLM_INVALID_RESPONSE",
                "Invalid contract analysis response from LLM.",
                retryable=False,
            ) from exc

        acc_contract_type, acc_effective_date, acc_expiry_date, batch_rejected = (
            _merge_contract_batch(
                validated,
                source_map,
                acc_contract_type=acc_contract_type,
                acc_effective_date=acc_effective_date,
                acc_expiry_date=acc_expiry_date,
                parties=parties,
                obligations=obligations,
                deadlines=deadlines,
                clauses=clauses,
                quote_backed_risks=quote_backed_risks,
            )
        )
        rejected_total += batch_rejected

    missing_status = _build_missing_status(truncated)
    contract_type_field = acc_contract_type or ContractFieldResponse(
        value=None, status=missing_status, evidence=None
    )
    effective_date_field = acc_effective_date or ContractDateResponse(
        date_text=None, normalized_date=None, status=missing_status, evidence=None
    )
    expiry_date_field = acc_expiry_date or ContractDateResponse(
        date_text=None, normalized_date=None, status=missing_status, evidence=None
    )

    clause_list = list(clauses.values())
    counts_by_type: dict[str, int] = {}
    for cl in clause_list:
        counts_by_type[cl.clause_type] = counts_by_type.get(cl.clause_type, 0) + 1

    clause_coverage = [
        ClauseCoverageItem(
            clause_type=ctype,
            status="found" if counts_by_type.get(ctype, 0) > 0 else missing_status,
            count=counts_by_type.get(ctype, 0),
        )
        for ctype in CORE_CLAUSE_TYPES
    ]

    final_risks = list(quote_backed_risks.values())
    # Emit deterministic missing-clause review flags ONLY when the entire document was analyzed
    # so we never claim a clause is absent from a truncated long-document sample.
    if not truncated:
        for ctype, title, category, severity, explanation in _MISSING_CLAUSE_GUIDANCE:
            if counts_by_type.get(ctype, 0) == 0:
                already_flagged = any(
                    r.category.lower() == category for r in final_risks
                )
                if not already_flagged:
                    final_risks.append(
                        ContractRiskResponse(
                            title=title,
                            category=category,
                            severity=severity,  # type: ignore[arg-type]
                            explanation=explanation,
                            relevant_clause=ctype.replace("_", " ").title(),
                            clause_present=False,
                            evidence=None,
                        )
                    )

    final_risks.sort(key=lambda r: (_SEVERITY_ORDER.get(r.severity, 9), r.title.lower()))

    metadata = ExtractionMetadata(
        source_origin=source_origin,  # type: ignore[arg-type]
        total_source_units=len(units),
        source_units_processed=processed_units,
        batches_processed=len(batches),
        truncated=truncated,
        rejected_evidence_count=rejected_total,
    )

    record_audit_event(
        db,
        action="document.contract_analyzed",
        resource_type="document_version",
        resource_id=str(version.id),
        workspace_id=workspace.id,
        actor_user_id=actor_user_id,
        request_id=request_id,
        ip_addr=ip_addr,
        metadata={
            "llm_provider": llm_provider.provider_name,
            "llm_model": llm_provider.model_name,
            "sufficient_content": True,
            "batches_processed": len(batches),
            "truncated": truncated,
            "rejected_evidence_count": rejected_total,
            "clause_count": len(clause_list),
            "obligation_count": len(obligations),
            "risk_count": len(final_risks),
            "high_risk_count": sum(1 for r in final_risks if r.severity == "high"),
        },
        commit=True,
    )

    return ContractAnalysisResponse(
        document_id=doc.id,
        document_version_id=version.id,
        version_number=version.version_number,
        source_document_title=doc.title,
        source_document_type=doc.document_type,
        sufficient_content=True,
        contract_type=contract_type_field,
        parties=list(parties.values()),
        effective_date=effective_date_field,
        expiry_date=expiry_date_field,
        obligations=list(obligations.values()),
        deadlines=list(deadlines.values()),
        clauses=clause_list,
        clause_coverage=clause_coverage,
        risks=final_risks,
        llm_provider=llm_provider.provider_name,
        llm_model=llm_provider.model_name,
        metadata=metadata,
    )
