from collections.abc import Sequence
import re
from typing import Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from app.db.models import (
    Document,
    DocumentBlock,
    DocumentChunk,
    DocumentStatus,
    DocumentVersion,
    ProcessingStatus,
    Workspace,
)
from app.schemas.extraction import (
    DocumentExtractionResponse,
    ExtractedDateResponse,
    ExtractedEntityResponse,
    ExtractedFieldResponse,
    ExtractedMoneyResponse,
    ExtractedSectionSummaryResponse,
    ExtractedTopicResponse,
    ExtractionEvidence,
    ExtractionMetadata,
    ExtractionSourceUnit,
    LLMDocumentExtractionOutput,
    LLMEvidenceRef,
)
from app.services.audit import record_audit_event
from app.services.llm_service import LLMError, LLMProvider, assert_cloud_llm_allowed


SUPPORTED_EXTRACTION_MIME_TYPES = frozenset(
    {
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
)

MIN_CONTENT_NON_WS_CHARS = 20
MAX_CHARS_PER_BATCH = 14_000
MAX_BATCHES_PER_DOCUMENT = 6
MAX_BLOCK_WINDOW_CHARS = 1_800
MAX_ITEMS_PER_CATEGORY = 30

_HIGH_SIGNAL_RE = re.compile(
    r"(?:\$|₹|€|£|\b(?:usd|inr|eur|gbp|deadline|effective|expir|due|date|party|agreement|handover|summary|education|experience|salary|fee|budget|payment|price|amount|cost|total|revenue|contract)\b|\d{4}-\d{2}-\d{2}|\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b)",
    re.IGNORECASE,
)


class ExtractionLifecycleError(Exception):
    """Typed HTTP-mappable error for document extraction preconditions."""

    def __init__(self, status_code: int, error_code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message


def _normalize_whitespace(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().lower()


def _load_source_units(
    db: Session,
    *,
    workspace_id: UUID,
    version_id: UUID,
) -> tuple[list[ExtractionSourceUnit], str]:
    """
    Load parsed text units from existing DB records only (never re-parses files).
    Prefers `document_chunks` when available (deferring embeddings); falls back
    to grouping `document_blocks` for parsed-but-unindexed documents.
    """
    chunks = (
        db.execute(
            select(DocumentChunk)
            .options(defer(DocumentChunk.embedding))
            .where(
                DocumentChunk.workspace_id == workspace_id,
                DocumentChunk.document_version_id == version_id,
            )
            .order_by(DocumentChunk.chunk_index.asc())
        )
        .scalars()
        .all()
    )
    if chunks:
        units: list[ExtractionSourceUnit] = []
        for idx, ch in enumerate(chunks, start=1):
            text = (ch.text or "").strip()
            if not text:
                continue
            units.append(
                ExtractionSourceUnit(
                    source_id=f"C{idx}",
                    chunk_id=ch.id,
                    source_block_ids=list(ch.source_block_ids_json or []),
                    page_start=ch.page_start,
                    page_end=ch.page_end,
                    section_path=ch.section_path,
                    bbox_json=ch.primary_bbox_json,
                    text=text,
                )
            )
        return units, "chunks"

    blocks = (
        db.execute(
            select(DocumentBlock)
            .where(
                DocumentBlock.workspace_id == workspace_id,
                DocumentBlock.document_version_id == version_id,
            )
            .order_by(DocumentBlock.block_order.asc())
        )
        .scalars()
        .all()
    )
    if not blocks:
        return [], "none"

    units = []
    buf_texts: list[str] = []
    buf_ids: list[str] = []
    buf_pages: list[int] = []
    buf_section: Optional[str] = None
    buf_bbox: Optional[dict[str, float]] = None
    buf_len = 0

    def _flush() -> None:
        nonlocal buf_texts, buf_ids, buf_pages, buf_section, buf_bbox, buf_len
        if not buf_texts:
            return
        units.append(
            ExtractionSourceUnit(
                source_id=f"C{len(units) + 1}",
                chunk_id=None,
                source_block_ids=list(buf_ids),
                page_start=min(buf_pages) if buf_pages else None,
                page_end=max(buf_pages) if buf_pages else None,
                section_path=buf_section,
                bbox_json=buf_bbox,
                text="\n".join(buf_texts),
            )
        )
        buf_texts = []
        buf_ids = []
        buf_pages = []
        buf_section = None
        buf_bbox = None
        buf_len = 0

    for blk in blocks:
        text = (blk.text or "").strip()
        if not text:
            continue
        if buf_texts and buf_len + len(text) + 1 > MAX_BLOCK_WINDOW_CHARS:
            _flush()
        buf_texts.append(text)
        buf_ids.append(str(blk.id))
        if blk.page_number is not None:
            buf_pages.append(blk.page_number)
        if buf_section is None and blk.section_path:
            buf_section = blk.section_path
        if buf_bbox is None and blk.bbox_json:
            buf_bbox = blk.bbox_json
        buf_len += len(text) + 1

    _flush()
    return units, "blocks"


def _build_batches(
    units: Sequence[ExtractionSourceUnit],
    *,
    max_chars_per_batch: int = MAX_CHARS_PER_BATCH,
    max_batches: int = MAX_BATCHES_PER_DOCUMENT,
    signal_pattern: Optional[re.Pattern[str]] = None,
) -> tuple[list[list[ExtractionSourceUnit]], bool]:
    """
    Partition source units into bounded character batches.
    For long documents exceeding `max_batches`, always keeps the opening and
    closing batches and selects the highest-signal / evenly spread interior batches.
    """
    if not units:
        return [], False

    active_signal_re = signal_pattern or _HIGH_SIGNAL_RE

    batches: list[list[ExtractionSourceUnit]] = []
    cur: list[ExtractionSourceUnit] = []
    cur_chars = 0

    for unit in units:
        unit_len = len(unit.text)
        # If a single unit exceeds the batch cap, slice text cleanly while keeping metadata.
        if unit_len > max_chars_per_batch:
            if cur:
                batches.append(cur)
                cur = []
                cur_chars = 0
            clipped = unit.model_copy(update={"text": unit.text[:max_chars_per_batch]})
            batches.append([clipped])
            continue

        if cur and cur_chars + unit_len > max_chars_per_batch:
            batches.append(cur)
            cur = []
            cur_chars = 0
        cur.append(unit)
        cur_chars += unit_len

    if cur:
        batches.append(cur)

    if len(batches) <= max_batches:
        return batches, False

    if max_batches <= 1:
        return [batches[0]], True

    if max_batches == 2:
        return [batches[0], batches[-1]], True

    # Always include opening (index 0) and closing (last) batches.
    chosen_indices: set[int] = {0, len(batches) - 1}
    interior_budget = max_batches - 2
    interior_indices = list(range(1, len(batches) - 1))

    # Score interior batches by presence of structured signals (dates, money, key terms).
    scored_interior = sorted(
        interior_indices,
        key=lambda idx: (
            -sum(len(active_signal_re.findall(u.text)) for u in batches[idx]),
            idx,
        ),
    )
    for idx in scored_interior[:interior_budget]:
        chosen_indices.add(idx)

    selected = [batches[i] for i in sorted(chosen_indices)]
    return selected, True


def _verify_evidence(
    ref: Optional[LLMEvidenceRef],
    source_map: dict[str, ExtractionSourceUnit],
) -> Optional[ExtractionEvidence]:
    """
    Validate that an LLM-supplied evidence ref points to a real source unit and
    that its quote appears verbatim (whitespace-normalized) inside that source's
    parsed text or section path.
    """
    if ref is None:
        return None
    normalized_id = (ref.source_id or "").strip().upper()
    quote = (ref.quote or "").strip()
    if not normalized_id or not quote:
        return None

    unit = source_map.get(normalized_id)
    if unit is None:
        return None

    norm_quote = _normalize_whitespace(quote)
    if not norm_quote:
        return None

    haystack = _normalize_whitespace(f"{unit.section_path or ''} {unit.text}")
    if norm_quote not in haystack:
        return None

    return ExtractionEvidence(
        source_id=unit.source_id,
        quote=quote,
        chunk_id=unit.chunk_id,
        source_block_ids=list(unit.source_block_ids),
        page_start=unit.page_start,
        page_end=unit.page_end,
        section_path=unit.section_path,
        bbox_json=unit.bbox_json,
    )


def _merge_and_verify_batch_output(
    raw: LLMDocumentExtractionOutput,
    source_map: dict[str, ExtractionSourceUnit],
    *,
    acc_title: Optional[ExtractedFieldResponse],
    acc_doc_type: Optional[ExtractedFieldResponse],
    organizations: dict[str, ExtractedEntityResponse],
    people: dict[str, ExtractedEntityResponse],
    dates: dict[str, ExtractedDateResponse],
    monetary_values: dict[str, ExtractedMoneyResponse],
    key_topics: dict[str, ExtractedTopicResponse],
    sections: dict[str, ExtractedSectionSummaryResponse],
) -> tuple[Optional[ExtractedFieldResponse], Optional[ExtractedFieldResponse], int]:
    """Verify every extracted fact and quote, deduplicating across batches."""
    rejected = 0

    if raw.document_title and raw.document_title.value and raw.document_title.value.strip():
        ev = _verify_evidence(raw.document_title.evidence, source_map)
        if ev is not None:
            if acc_title is None:
                acc_title = ExtractedFieldResponse(
                    value=raw.document_title.value.strip(),
                    found=True,
                    evidence=ev,
                )
        else:
            rejected += 1

    if raw.document_type and raw.document_type.value and raw.document_type.value.strip():
        ev = _verify_evidence(raw.document_type.evidence, source_map)
        if ev is not None:
            if acc_doc_type is None:
                acc_doc_type = ExtractedFieldResponse(
                    value=raw.document_type.value.strip(),
                    found=True,
                    evidence=ev,
                )
        else:
            rejected += 1

    for org in raw.organizations:
        name = (org.name or "").strip()
        if not name:
            continue
        ev = _verify_evidence(org.evidence, source_map)
        if ev is None:
            rejected += 1
            continue
        key = _normalize_whitespace(name)
        if key not in organizations and len(organizations) < MAX_ITEMS_PER_CATEGORY:
            organizations[key] = ExtractedEntityResponse(
                name=name,
                entity_type="organization",
                role_or_context=org.role_or_context.strip() if org.role_or_context and org.role_or_context.strip() else None,
                evidence=ev,
            )

    for person in raw.people:
        name = (person.name or "").strip()
        if not name:
            continue
        ev = _verify_evidence(person.evidence, source_map)
        if ev is None:
            rejected += 1
            continue
        key = _normalize_whitespace(name)
        if key not in people and len(people) < MAX_ITEMS_PER_CATEGORY:
            people[key] = ExtractedEntityResponse(
                name=name,
                entity_type="person",
                role_or_context=person.role_or_context.strip() if person.role_or_context and person.role_or_context.strip() else None,
                evidence=ev,
            )

    for dt in raw.dates:
        date_text = (dt.date_text or "").strip()
        label = (dt.label or "").strip() or "Date"
        if not date_text:
            continue
        ev = _verify_evidence(dt.evidence, source_map)
        if ev is None:
            rejected += 1
            continue
        normalized_iso = (
            dt.normalized_date.strip()
            if dt.normalized_date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", dt.normalized_date.strip())
            else None
        )
        key = f"{_normalize_whitespace(label)}::{_normalize_whitespace(date_text)}"
        if key not in dates and len(dates) < MAX_ITEMS_PER_CATEGORY:
            dates[key] = ExtractedDateResponse(
                date_text=date_text,
                normalized_date=normalized_iso,
                label=label,
                evidence=ev,
            )

    for mv in raw.monetary_values:
        amount_text = (mv.amount_text or "").strip()
        context = (mv.context or "").strip() or "Amount"
        if not amount_text:
            continue
        ev = _verify_evidence(mv.evidence, source_map)
        if ev is None:
            rejected += 1
            continue
        currency = mv.currency.strip().upper() if mv.currency and mv.currency.strip() else None
        key = f"{_normalize_whitespace(amount_text)}::{_normalize_whitespace(context)}"
        if key not in monetary_values and len(monetary_values) < MAX_ITEMS_PER_CATEGORY:
            monetary_values[key] = ExtractedMoneyResponse(
                amount_text=amount_text,
                currency=currency,
                context=context,
                evidence=ev,
            )

    for tp in raw.key_topics:
        term = (tp.term or "").strip()
        if not term:
            continue
        ev = _verify_evidence(tp.evidence, source_map)
        if ev is None:
            rejected += 1
            continue
        key = _normalize_whitespace(term)
        if key not in key_topics and len(key_topics) < MAX_ITEMS_PER_CATEGORY:
            key_topics[key] = ExtractedTopicResponse(
                term=term,
                category=tp.category,
                evidence=ev,
            )

    for sec in raw.sections:
        sec_title = (sec.section_title or "").strip()
        summary = (sec.summary or "").strip()
        if not sec_title or not summary:
            continue
        ev = _verify_evidence(sec.evidence, source_map)
        if ev is None:
            rejected += 1
            continue
        key = _normalize_whitespace(sec_title)
        if key not in sections and len(sections) < MAX_ITEMS_PER_CATEGORY:
            sections[key] = ExtractedSectionSummaryResponse(
                section_title=sec_title,
                summary=summary,
                evidence=ev,
            )

    return acc_title, acc_doc_type, rejected


def extract_document_intelligence(
    db: Session,
    *,
    workspace: Workspace,
    document_id: UUID,
    version_id: UUID,
    actor_user_id: Optional[UUID],
    request_id: Optional[str],
    ip_addr: Optional[str],
    llm_provider: LLMProvider,
) -> DocumentExtractionResponse:
    """
    Extract verified structured information from an already-parsed document version.

    - Enforces workspace isolation, soft-delete check, format validation, and
      data-residency policy before any LLM call.
    - Reads existing parsed `document_chunks` (falling back to `document_blocks`).
    - Batches long documents safely within a bounded token/call budget.
    - Verifies every extracted source quote against the original parsed text.
    - Never logs extracted values, quotes, or document content.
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
            f"Structured extraction is not supported for MIME type '{version.mime_type}'.",
        )

    if version.processing_status != ProcessingStatus.COMPLETED.value:
        raise ExtractionLifecycleError(
            409,
            "DOCUMENT_NOT_READY",
            f"Structured extraction is unavailable while processing_status is '{version.processing_status}'.",
        )

    # Hard-block cloud LLM calls for local_only workspaces before any inference.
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
            action="document.extraction_executed",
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
                "entity_count": 0,
                "date_count": 0,
                "money_count": 0,
                "topic_count": 0,
                "section_count": 0,
            },
            commit=True,
        )
        return DocumentExtractionResponse(
            document_id=doc.id,
            document_version_id=version.id,
            version_number=version.version_number,
            source_document_title=doc.title,
            source_document_type=doc.document_type,
            sufficient_content=False,
            message="Insufficient parsed content to extract structured information.",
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

    batches, truncated = _build_batches(units)

    acc_title: Optional[ExtractedFieldResponse] = None
    acc_doc_type: Optional[ExtractedFieldResponse] = None
    organizations: dict[str, ExtractedEntityResponse] = {}
    people: dict[str, ExtractedEntityResponse] = {}
    dates: dict[str, ExtractedDateResponse] = {}
    monetary_values: dict[str, ExtractedMoneyResponse] = {}
    key_topics: dict[str, ExtractedTopicResponse] = {}
    sections: dict[str, ExtractedSectionSummaryResponse] = {}
    rejected_total = 0
    processed_units = 0

    for batch in batches:
        processed_units += len(batch)
        source_map = {u.source_id.upper(): u for u in batch}
        try:
            raw_output = llm_provider.extract_document_intelligence(
                evidence=batch,
                document_title=doc.title,
                document_type_hint=doc.document_type,
            )
            validated = (
                raw_output
                if isinstance(raw_output, LLMDocumentExtractionOutput)
                else LLMDocumentExtractionOutput.model_validate(raw_output)
            )
        except LLMError:
            raise
        except Exception as exc:
            raise LLMError(
                "LLM_INVALID_RESPONSE",
                "Invalid structured extraction response from LLM.",
                retryable=False,
            ) from exc

        acc_title, acc_doc_type, batch_rejected = _merge_and_verify_batch_output(
            validated,
            source_map,
            acc_title=acc_title,
            acc_doc_type=acc_doc_type,
            organizations=organizations,
            people=people,
            dates=dates,
            monetary_values=monetary_values,
            key_topics=key_topics,
            sections=sections,
        )
        rejected_total += batch_rejected

    title_field = acc_title or ExtractedFieldResponse(value=None, found=False, evidence=None)
    doc_type_field = acc_doc_type or ExtractedFieldResponse(value=None, found=False, evidence=None)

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
        action="document.extraction_executed",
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
            "entity_count": len(organizations) + len(people),
            "date_count": len(dates),
            "money_count": len(monetary_values),
            "topic_count": len(key_topics),
            "section_count": len(sections),
        },
        commit=True,
    )

    return DocumentExtractionResponse(
        document_id=doc.id,
        document_version_id=version.id,
        version_number=version.version_number,
        source_document_title=doc.title,
        source_document_type=doc.document_type,
        sufficient_content=True,
        document_title=title_field,
        document_type=doc_type_field,
        organizations=list(organizations.values()),
        people=list(people.values()),
        dates=list(dates.values()),
        monetary_values=list(monetary_values.values()),
        key_topics=list(key_topics.values()),
        sections=list(sections.values()),
        llm_provider=llm_provider.provider_name,
        llm_model=llm_provider.model_name,
        metadata=metadata,
    )
