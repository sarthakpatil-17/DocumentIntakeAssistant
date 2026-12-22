from dataclasses import dataclass
from difflib import SequenceMatcher
import re
from typing import Literal, Optional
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
from app.schemas.comparison import (
    ClassifiedChangeResponse,
    ComparedDocumentRef,
    ComparisonMetadata,
    ComparisonStats,
    DiffPromptItem,
    DocumentComparisonResponse,
    LLMDocumentComparisonOutput,
    TextDiffItem,
)
from app.schemas.extraction import ExtractionEvidence
from app.services.audit import record_audit_event
from app.services.document_extraction import (
    MIN_CONTENT_NON_WS_CHARS,
    SUPPORTED_EXTRACTION_MIME_TYPES,
    ExtractionLifecycleError,
    _normalize_whitespace,
)
from app.services.llm_service import LLMError, LLMProvider, assert_cloud_llm_allowed


MAX_DIFF_CHARS_PER_BATCH = 14_000
MAX_DIFF_BATCHES = 5
MAX_DIFF_ITEMS_RETURNED = 200
MAX_IMPORTANT_CHANGES = 50
MODIFIED_SIMILARITY_THRESHOLD = 0.42
CROSS_SECTION_SIMILARITY_THRESHOLD = 0.52

_IMPACT_ORDER = {"high": 0, "medium": 1, "low": 2}

_DIFF_SIGNAL_RE = re.compile(
    r"(?:\$|₹|€|£|\b(?:usd|inr|eur|gbp|party|parties|effective|expir|deadline|due|terminat|notice|renew|auto-renew|confidential|liabilit|indemnif|intellectual\s+property|copyright|ownership|license|dispute|arbitrat|governing\s+law|jurisdiction|payment|invoice|fee|obligation|shall|must)\b|\d{4}-\d{2}-\d{2}|\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b)",
    re.IGNORECASE,
)

_SMART_TRANS = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u00a0": " ",
    }
)


@dataclass(frozen=True)
class _ComparisonUnit:
    order: int
    text: str
    canonical: str
    section_canonical: str
    chunk_id: Optional[UUID]
    source_block_ids: list[str]
    page_start: Optional[int]
    page_end: Optional[int]
    section_path: Optional[str]
    bbox_json: Optional[dict[str, float]]


def _canonical_text(value: str) -> str:
    """Normalize purely cosmetic formatting differences (case, quotes, dashes, whitespace)."""
    normalized = (value or "").translate(_SMART_TRANS).lower()
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized


def _unit_to_evidence(unit: _ComparisonUnit, source_id: str, quote: Optional[str] = None) -> ExtractionEvidence:
    snippet = quote if quote is not None else unit.text[:320]
    return ExtractionEvidence(
        source_id=source_id,
        quote=snippet,
        chunk_id=unit.chunk_id,
        source_block_ids=list(unit.source_block_ids),
        page_start=unit.page_start,
        page_end=unit.page_end,
        section_path=unit.section_path,
        bbox_json=unit.bbox_json,
    )


def _load_comparison_units(
    db: Session,
    *,
    workspace_id: UUID,
    version_id: UUID,
) -> tuple[list[_ComparisonUnit], Literal["blocks", "chunks", "none"]]:
    """
    Load parsed comparison units from existing DB records only.
    Prefers `document_blocks` for paragraph-level precision; falls back to
    `document_chunks` (with embeddings deferred) if blocks are absent.
    """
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
    if blocks:
        units: list[_ComparisonUnit] = []
        for idx, blk in enumerate(blocks):
            text = (blk.text or "").strip()
            if not text:
                continue
            units.append(
                _ComparisonUnit(
                    order=idx,
                    text=text,
                    canonical=_canonical_text(text),
                    section_canonical=_canonical_text(blk.section_path or ""),
                    chunk_id=None,
                    source_block_ids=[str(blk.id)],
                    page_start=blk.page_number,
                    page_end=blk.page_number,
                    section_path=blk.section_path,
                    bbox_json=blk.bbox_json,
                )
            )
        return units, "blocks"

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
        units = []
        for idx, ch in enumerate(chunks):
            text = (ch.text or "").strip()
            if not text:
                continue
            units.append(
                _ComparisonUnit(
                    order=idx,
                    text=text,
                    canonical=_canonical_text(text),
                    section_canonical=_canonical_text(ch.section_path or ""),
                    chunk_id=ch.id,
                    source_block_ids=list(ch.source_block_ids_json or []),
                    page_start=ch.page_start,
                    page_end=ch.page_end,
                    section_path=ch.section_path,
                    bbox_json=ch.primary_bbox_json,
                )
            )
        return units, "chunks"

    return [], "none"


def _similarity(a: _ComparisonUnit, b: _ComparisonUnit) -> float:
    if a.canonical == b.canonical:
        return 1.0
    if not a.canonical or not b.canonical:
        return 0.0
    # Bound comparison length for speed on huge paragraphs while keeping accuracy.
    return SequenceMatcher(None, a.canonical[:2500], b.canonical[:2500]).ratio()


def _compute_deterministic_diffs(
    left_units: list[_ComparisonUnit],
    right_units: list[_ComparisonUnit],
) -> tuple[list[TextDiffItem], ComparisonStats, dict[str, tuple[_ComparisonUnit | None, _ComparisonUnit | None]]]:
    """
    Deterministically match left (Document A) and right (Document B) units:
    1. Exact raw match -> unchanged.
    2. Exact canonical match (whitespace/case/smart-quotes/dashes) -> formatting_only.
    3. Best 1-to-1 section-aware similarity match -> modified.
    4. Unmatched left -> removed; unmatched right -> added.
    """
    matched_left: set[int] = set()
    matched_right: set[int] = set()
    unchanged_count = 0
    formatting_items: list[tuple[int, int, _ComparisonUnit, _ComparisonUnit]] = []

    # Index right units by exact canonical text (FIFO queues handle repeated paragraphs).
    right_by_canonical: dict[str, list[int]] = {}
    for r_idx, ru in enumerate(right_units):
        right_by_canonical.setdefault(ru.canonical, []).append(r_idx)

    # Pass 1: exact raw match first.
    for l_idx, lu in enumerate(left_units):
        candidates = right_by_canonical.get(lu.canonical)
        if not candidates:
            continue
        exact_pos = next((pos for pos, ri in enumerate(candidates) if right_units[ri].text == lu.text), None)
        if exact_pos is not None:
            r_idx = candidates.pop(exact_pos)
            matched_left.add(l_idx)
            matched_right.add(r_idx)
            unchanged_count += 1

    # Pass 2: canonical match (differs only in formatting: whitespace, case, smart quotes/dashes).
    for l_idx, lu in enumerate(left_units):
        if l_idx in matched_left:
            continue
        candidates = right_by_canonical.get(lu.canonical)
        if not candidates:
            continue
        r_idx = candidates.pop(0)
        matched_left.add(l_idx)
        matched_right.add(r_idx)
        formatting_items.append((l_idx, r_idx, lu, right_units[r_idx]))

    # Pass 3: similarity pairing for remaining unmatched units (preferring matching sections).
    unmatched_left = [i for i in range(len(left_units)) if i not in matched_left]
    unmatched_right = [i for i in range(len(right_units)) if i not in matched_right]

    candidate_pairs: list[tuple[float, int, int]] = []
    # Cap quadratic similarity work safely on massive documents.
    if len(unmatched_left) * len(unmatched_right) <= 40_000:
        for l_idx in unmatched_left:
            lu = left_units[l_idx]
            for r_idx in unmatched_right:
                ru = right_units[r_idx]
                same_section = bool(lu.section_canonical and lu.section_canonical == ru.section_canonical)
                sim = _similarity(lu, ru)
                threshold = MODIFIED_SIMILARITY_THRESHOLD if same_section else CROSS_SECTION_SIMILARITY_THRESHOLD
                if sim >= threshold:
                    boost = 0.08 if same_section else 0.0
                    candidate_pairs.append((sim + boost, l_idx, r_idx))
    else:
        # Fast positional + same-section pairing for very large documents.
        right_by_section: dict[str, list[int]] = {}
        for r_idx in unmatched_right:
            right_by_section.setdefault(right_units[r_idx].section_canonical, []).append(r_idx)
        for l_idx in unmatched_left:
            lu = left_units[l_idx]
            for r_idx in right_by_section.get(lu.section_canonical, [])[:20]:
                sim = _similarity(lu, right_units[r_idx])
                if sim >= MODIFIED_SIMILARITY_THRESHOLD:
                    candidate_pairs.append((sim + 0.08, l_idx, r_idx))

    candidate_pairs.sort(key=lambda item: (-item[0], item[1], item[2]))
    modified_pairs: list[tuple[int, int, float]] = []
    for _score, l_idx, r_idx in candidate_pairs:
        if l_idx in matched_left or r_idx in matched_right:
            continue
        matched_left.add(l_idx)
        matched_right.add(r_idx)
        actual_sim = _similarity(left_units[l_idx], right_units[r_idx])
        modified_pairs.append((l_idx, r_idx, actual_sim))

    # Build ordered diff records.
    ordered_events: list[tuple[int, int, str, Optional[float], Optional[_ComparisonUnit], Optional[_ComparisonUnit]]] = []
    for l_idx, r_idx, sim in modified_pairs:
        ordered_events.append((l_idx, r_idx, "modified", round(sim, 4), left_units[l_idx], right_units[r_idx]))
    for l_idx, lu in enumerate(left_units):
        if l_idx not in matched_left:
            ordered_events.append((l_idx, 10**9, "removed", None, lu, None))
    for r_idx, ru in enumerate(right_units):
        if r_idx not in matched_right:
            ordered_events.append((10**9, r_idx, "added", None, None, ru))
    for l_idx, r_idx, lu, ru in formatting_items:
        ordered_events.append((l_idx, r_idx, "formatting_only", 1.0, lu, ru))

    ordered_events.sort(key=lambda item: (item[0], item[1]))

    diffs: list[TextDiffItem] = []
    unit_map: dict[str, tuple[_ComparisonUnit | None, _ComparisonUnit | None]] = {}
    added_count = 0
    removed_count = 0
    modified_count = 0
    formatting_only_count = 0

    for idx, (_lo, _ro, ctype, sim, lu, ru) in enumerate(ordered_events, start=1):
        diff_id = f"D{idx}"
        if ctype == "added":
            added_count += 1
        elif ctype == "removed":
            removed_count += 1
        elif ctype == "modified":
            modified_count += 1
        else:
            formatting_only_count += 1

        if len(diffs) < MAX_DIFF_ITEMS_RETURNED:
            unit_map[diff_id] = (lu, ru)
            diffs.append(
                TextDiffItem(
                    diff_id=diff_id,
                    change_type=ctype,  # type: ignore[arg-type]
                    similarity=sim,
                    source_text=lu.text if lu is not None else None,
                    target_text=ru.text if ru is not None else None,
                    source_evidence=_unit_to_evidence(lu, f"{diff_id}:A") if lu is not None else None,
                    target_evidence=_unit_to_evidence(ru, f"{diff_id}:B") if ru is not None else None,
                )
            )

    stats = ComparisonStats(
        added_count=added_count,
        removed_count=removed_count,
        modified_count=modified_count,
        formatting_only_count=formatting_only_count,
        unchanged_count=unchanged_count,
    )
    return diffs, stats, unit_map


def _build_diff_batches(
    diffs: list[TextDiffItem],
    *,
    max_chars_per_batch: int = MAX_DIFF_CHARS_PER_BATCH,
    max_batches: int = MAX_DIFF_BATCHES,
) -> tuple[list[list[DiffPromptItem]], bool]:
    """Select substantive diffs (never formatting-only) into bounded LLM batches."""
    substantive = [d for d in diffs if d.change_type in ("added", "removed", "modified")]
    if not substantive:
        return [], False

    prompt_items: list[DiffPromptItem] = []
    for d in substantive:
        src_txt = d.source_text[:3000] if d.source_text else None
        tgt_txt = d.target_text[:3000] if d.target_text else None
        prompt_items.append(
            DiffPromptItem(
                diff_id=d.diff_id,
                change_type=d.change_type,  # type: ignore[arg-type]
                source_section=d.source_evidence.section_path if d.source_evidence else None,
                source_page=d.source_evidence.page_start if d.source_evidence else None,
                source_text=src_txt,
                target_section=d.target_evidence.section_path if d.target_evidence else None,
                target_page=d.target_evidence.page_start if d.target_evidence else None,
                target_text=tgt_txt,
            )
        )

    batches: list[list[DiffPromptItem]] = []
    cur: list[DiffPromptItem] = []
    cur_chars = 0

    for item in prompt_items:
        item_len = len(item.source_text or "") + len(item.target_text or "") + 120
        if cur and cur_chars + item_len > max_chars_per_batch:
            batches.append(cur)
            cur = []
            cur_chars = 0
        cur.append(item)
        cur_chars += item_len
    if cur:
        batches.append(cur)

    if len(batches) <= max_batches:
        return batches, False

    # Prioritize batches carrying contract/date/money/obligation signals.
    scored = sorted(
        range(len(batches)),
        key=lambda idx: (
            -sum(
                len(_DIFF_SIGNAL_RE.findall(f"{it.source_text or ''} {it.target_text or ''}"))
                for it in batches[idx]
            ),
            idx,
        ),
    )
    selected_indices = sorted(scored[:max_batches])
    return [batches[i] for i in selected_indices], True


def _verify_quote_in_text(quote: Optional[str], raw_text: Optional[str]) -> Optional[str]:
    if not quote or not raw_text:
        return None
    cleaned = quote.strip()
    if not cleaned:
        return None
    if _normalize_whitespace(cleaned) in _normalize_whitespace(raw_text):
        return cleaned
    return None


def _load_and_validate_doc_version(
    db: Session,
    *,
    workspace_id: UUID,
    document_id: UUID,
    version_id: UUID,
    label: str,
) -> tuple[Document, DocumentVersion]:
    row = db.execute(
        select(Document, DocumentVersion)
        .join(DocumentVersion, DocumentVersion.document_id == Document.id)
        .where(
            Document.id == document_id,
            Document.workspace_id == workspace_id,
            Document.status != DocumentStatus.DELETED.value,
            DocumentVersion.id == version_id,
            DocumentVersion.workspace_id == workspace_id,
        )
    ).first()
    if row is None:
        raise ExtractionLifecycleError(
            404,
            "DOCUMENT_VERSION_NOT_FOUND",
            f"{label} document version not found.",
        )

    doc, ver = row
    if ver.mime_type not in SUPPORTED_EXTRACTION_MIME_TYPES:
        raise ExtractionLifecycleError(
            422,
            "EXTRACTION_UNSUPPORTED_FORMAT",
            f"{label} document MIME type '{ver.mime_type}' is not supported for comparison.",
        )
    if ver.processing_status != ProcessingStatus.COMPLETED.value:
        raise ExtractionLifecycleError(
            409,
            "DOCUMENT_NOT_READY",
            f"{label} document is not ready for comparison (processing_status='{ver.processing_status}').",
        )
    return doc, ver


def compare_workspace_documents(
    db: Session,
    *,
    workspace: Workspace,
    source_document_id: UUID,
    source_version_id: UUID,
    target_document_id: UUID,
    target_version_id: UUID,
    actor_user_id: Optional[UUID],
    request_id: Optional[str],
    ip_addr: Optional[str],
    llm_provider: LLMProvider,
) -> DocumentComparisonResponse:
    """
    Compare two parsed documents or two versions of the same document within a workspace.

    - Enforces workspace isolation, soft-delete check, format & readiness checks,
      and `local_only` residency policy before any Gemini call.
    - Uses deterministic section/text diffing first; skips LLM calls entirely for
      identical or formatting-only differences.
    - Sends only bounded batches of substantive diffs to Gemini and verifies every
      returned source/target quote verbatim against original parsed text.
    """
    src_doc, src_ver = _load_and_validate_doc_version(
        db,
        workspace_id=workspace.id,
        document_id=source_document_id,
        version_id=source_version_id,
        label="Source",
    )
    tgt_doc, tgt_ver = _load_and_validate_doc_version(
        db,
        workspace_id=workspace.id,
        document_id=target_document_id,
        version_id=target_version_id,
        label="Target",
    )

    assert_cloud_llm_allowed(
        workspace.data_residency_policy,
        provider_name=llm_provider.provider_name,
    )

    src_ref = ComparedDocumentRef(
        document_id=src_doc.id,
        version_id=src_ver.id,
        version_number=src_ver.version_number,
        title=src_doc.title,
        original_filename=src_ver.original_filename,
        document_type=src_doc.document_type,
    )
    tgt_ref = ComparedDocumentRef(
        document_id=tgt_doc.id,
        version_id=tgt_ver.id,
        version_number=tgt_ver.version_number,
        title=tgt_doc.title,
        original_filename=tgt_ver.original_filename,
        document_type=tgt_doc.document_type,
    )
    same_doc = src_doc.id == tgt_doc.id

    src_units, src_origin = _load_comparison_units(
        db, workspace_id=workspace.id, version_id=src_ver.id
    )
    tgt_units, tgt_origin = _load_comparison_units(
        db, workspace_id=workspace.id, version_id=tgt_ver.id
    )

    src_chars = sum(len("".join(u.text.split())) for u in src_units)
    tgt_chars = sum(len("".join(u.text.split())) for u in tgt_units)
    if src_chars < MIN_CONTENT_NON_WS_CHARS or tgt_chars < MIN_CONTENT_NON_WS_CHARS:
        record_audit_event(
            db,
            action="document.comparison_executed",
            resource_type="workspace",
            resource_id=str(workspace.id),
            workspace_id=workspace.id,
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip_addr=ip_addr,
            metadata={
                "llm_provider": llm_provider.provider_name,
                "llm_model": llm_provider.model_name,
                "sufficient_content": False,
                "identical": False,
                "added_count": 0,
                "removed_count": 0,
                "modified_count": 0,
                "formatting_only_count": 0,
                "batches_processed": 0,
                "truncated": False,
                "rejected_evidence_count": 0,
            },
            commit=True,
        )
        return DocumentComparisonResponse(
            source=src_ref,
            target=tgt_ref,
            same_document=same_doc,
            sufficient_content=False,
            message="Both documents must have sufficient parsed content to compare.",
            llm_provider=llm_provider.provider_name,
            llm_model=llm_provider.model_name,
            metadata=ComparisonMetadata(
                source_origin=src_origin,
                target_origin=tgt_origin,
            ),
        )

    diffs, stats, unit_map = _compute_deterministic_diffs(src_units, tgt_units)
    substantive_count = stats.added_count + stats.removed_count + stats.modified_count
    is_identical = substantive_count == 0 and stats.formatting_only_count == 0
    is_formatting_only = substantive_count == 0 and stats.formatting_only_count > 0

    if is_identical or is_formatting_only:
        summary_msg = (
            "The two documents have identical parsed content."
            if is_identical
            else f"No substantive content differences detected; found {stats.formatting_only_count} formatting-only difference(s)."
        )
        record_audit_event(
            db,
            action="document.comparison_executed",
            resource_type="workspace",
            resource_id=str(workspace.id),
            workspace_id=workspace.id,
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip_addr=ip_addr,
            metadata={
                "llm_provider": llm_provider.provider_name,
                "llm_model": llm_provider.model_name,
                "sufficient_content": True,
                "identical": is_identical,
                "added_count": 0,
                "removed_count": 0,
                "modified_count": 0,
                "formatting_only_count": stats.formatting_only_count,
                "batches_processed": 0,
                "truncated": False,
                "rejected_evidence_count": 0,
            },
            commit=True,
        )
        return DocumentComparisonResponse(
            source=src_ref,
            target=tgt_ref,
            same_document=same_doc,
            sufficient_content=True,
            identical=is_identical,
            formatting_only_differences=is_formatting_only,
            summary=summary_msg,
            stats=stats,
            diffs=diffs,
            important_changes=[],
            llm_provider=llm_provider.provider_name,
            llm_model=llm_provider.model_name,
            metadata=ComparisonMetadata(
                source_origin=src_origin,
                target_origin=tgt_origin,
                total_substantive_diffs=0,
                diff_items_analyzed=0,
                batches_processed=0,
                truncated=False,
                rejected_evidence_count=0,
                llm_called=False,
            ),
        )

    diff_by_id = {d.diff_id: d for d in diffs}
    batches, truncated = _build_diff_batches(diffs)

    summaries: list[str] = []
    classified_changes: dict[str, ClassifiedChangeResponse] = {}
    rejected_total = 0
    analyzed_items = 0

    for batch in batches:
        analyzed_items += len(batch)
        batch_ids = {item.diff_id for item in batch}
        try:
            raw_output = llm_provider.compare_document_diffs(
                diffs=batch,
                source_title=f"{src_doc.title} (v{src_ver.version_number})",
                target_title=f"{tgt_doc.title} (v{tgt_ver.version_number})",
            )
            validated = (
                raw_output
                if isinstance(raw_output, LLMDocumentComparisonOutput)
                else LLMDocumentComparisonOutput.model_validate(raw_output)
            )
        except LLMError:
            raise
        except Exception as exc:
            raise LLMError(
                "LLM_INVALID_RESPONSE",
                "Invalid document comparison response from LLM.",
                retryable=False,
            ) from exc

        if validated.summary and validated.summary.strip():
            summaries.append(validated.summary.strip())

        for ch in validated.changes:
            did = (ch.diff_id or "").strip().upper()
            if did not in batch_ids:
                rejected_total += 1
                continue
            diff_item = diff_by_id.get(did)
            lu, ru = unit_map.get(did, (None, None))
            if diff_item is None or diff_item.change_type == "formatting_only":
                rejected_total += 1
                continue

            src_ev: Optional[ExtractionEvidence] = None
            tgt_ev: Optional[ExtractionEvidence] = None

            if diff_item.change_type in ("removed", "modified"):
                verified_src = _verify_quote_in_text(ch.source_quote, lu.text if lu else None)
                if verified_src is None or lu is None:
                    rejected_total += 1
                    continue
                src_ev = _unit_to_evidence(lu, f"{did}:A", verified_src)

            if diff_item.change_type in ("added", "modified"):
                verified_tgt = _verify_quote_in_text(ch.target_quote, ru.text if ru else None)
                if verified_tgt is None or ru is None:
                    rejected_total += 1
                    continue
                tgt_ev = _unit_to_evidence(ru, f"{did}:B", verified_tgt)

            key = f"{did}::{ch.category}::{_normalize_whitespace(ch.title)}"
            if key not in classified_changes and len(classified_changes) < MAX_IMPORTANT_CHANGES:
                classified_changes[key] = ClassifiedChangeResponse(
                    diff_id=did,
                    change_type=diff_item.change_type,  # type: ignore[arg-type]
                    category=ch.category,
                    impact=ch.impact,
                    title=ch.title.strip(),
                    explanation=ch.explanation.strip(),
                    source_evidence=src_ev,
                    target_evidence=tgt_ev,
                )

    important_list = sorted(
        classified_changes.values(),
        key=lambda c: (_IMPACT_ORDER.get(c.impact, 9), c.diff_id),
    )

    truncated = truncated or (analyzed_items < substantive_count)
    combined_summary = " ".join(summaries[:2]) if summaries else None
    if truncated and combined_summary:
        combined_summary += (
            f" Note: analyzed {analyzed_items} of {substantive_count} substantive diffs; "
            "review the full deterministic diff list below for remaining items."
        )

    record_audit_event(
        db,
        action="document.comparison_executed",
        resource_type="workspace",
        resource_id=str(workspace.id),
        workspace_id=workspace.id,
        actor_user_id=actor_user_id,
        request_id=request_id,
        ip_addr=ip_addr,
        metadata={
            "llm_provider": llm_provider.provider_name,
            "llm_model": llm_provider.model_name,
            "sufficient_content": True,
            "identical": False,
            "added_count": stats.added_count,
            "removed_count": stats.removed_count,
            "modified_count": stats.modified_count,
            "formatting_only_count": stats.formatting_only_count,
            "batches_processed": len(batches),
            "truncated": truncated,
            "rejected_evidence_count": rejected_total,
        },
        commit=True,
    )

    return DocumentComparisonResponse(
        source=src_ref,
        target=tgt_ref,
        same_document=same_doc,
        sufficient_content=True,
        identical=False,
        formatting_only_differences=False,
        summary=combined_summary,
        stats=stats,
        diffs=diffs,
        important_changes=important_list,
        llm_provider=llm_provider.provider_name,
        llm_model=llm_provider.model_name,
        metadata=ComparisonMetadata(
            source_origin=src_origin,
            target_origin=tgt_origin,
            total_substantive_diffs=substantive_count,
            diff_items_analyzed=analyzed_items,
            batches_processed=len(batches),
            truncated=truncated,
            rejected_evidence_count=rejected_total,
            llm_called=True,
        ),
    )
