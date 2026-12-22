import re
from typing import Optional
from uuid import UUID

from sqlalchemy.orm import Session

from app.db.models import Workspace
from app.prompts.qa import INSUFFICIENT_EVIDENCE_MESSAGE
from app.schemas.document import SearchResultItem
from app.schemas.qa import (
    EvidenceItem,
    LLMQuestionAnswerOutput,
    QACitation,
    QuestionResponse,
)
from app.services.audit import record_audit_event
from app.services.embeddings import EmbeddingProvider
from app.services.llm_service import (
    LLMError,
    LLMProvider,
    assert_cloud_llm_allowed,
)
from app.services.semantic_search import search_workspace_chunks


def _normalize_whitespace(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().lower()


def _build_evidence_items(
    results: list[SearchResultItem],
) -> tuple[list[EvidenceItem], dict[str, SearchResultItem]]:
    items: list[EvidenceItem] = []
    source_map: dict[str, SearchResultItem] = {}
    for idx, res in enumerate(results, start=1):
        source_id = f"S{idx}"
        source_map[source_id] = res
        items.append(
            EvidenceItem(
                source_id=source_id,
                chunk_id=res.chunk_id,
                document_id=res.document_id,
                document_title=res.document_title,
                document_type=res.document_type,
                document_version_id=res.document_version_id,
                version_number=res.version_number,
                page_start=res.page_start,
                page_end=res.page_end,
                section_path=res.section_path,
                text=res.text,
            )
        )
    return items, source_map


def _map_grounded_citations(
    raw_output: LLMQuestionAnswerOutput,
    source_map: dict[str, SearchResultItem],
) -> tuple[bool, str, list[QACitation]]:
    """
    Strictly map LLM-produced citations back to actual retrieved chunks.

    - Drops unknown/hallucinated source IDs.
    - Deduplicates repeated source references.
    - Keeps quotes only when they match the retrieved chunk text (whitespace-normalized).
    - Fails closed to insufficient evidence if no valid citations remain.
    """
    if not raw_output.sufficient_evidence:
        answer = (raw_output.answer or "").strip() or INSUFFICIENT_EVIDENCE_MESSAGE
        return False, answer, []

    mapped: list[QACitation] = []
    seen_source_ids: set[str] = set()

    for cit in raw_output.citations:
        normalized_id = (cit.source_id or "").strip().upper()
        if not normalized_id or normalized_id in seen_source_ids:
            continue
        source = source_map.get(normalized_id)
        if source is None:
            continue
        seen_source_ids.add(normalized_id)

        verified_quote: Optional[str] = None
        if cit.quote and cit.quote.strip():
            candidate = cit.quote.strip()
            if _normalize_whitespace(candidate) in _normalize_whitespace(source.text):
                verified_quote = candidate

        mapped.append(
            QACitation(
                citation_id=normalized_id,
                chunk_id=source.chunk_id,
                document_id=source.document_id,
                document_title=source.document_title,
                document_type=source.document_type,
                document_version_id=source.document_version_id,
                version_number=source.version_number,
                page_start=source.page_start,
                page_end=source.page_end,
                section_path=source.section_path,
                source_block_ids=list(source.source_block_ids),
                bbox_json=source.bbox_json,
                claim=cit.claim.strip() if cit.claim and cit.claim.strip() else None,
                quote=verified_quote,
            )
        )

    if not mapped:
        return False, INSUFFICIENT_EVIDENCE_MESSAGE, []

    answer = (raw_output.answer or "").strip() or INSUFFICIENT_EVIDENCE_MESSAGE
    return True, answer, mapped


def answer_workspace_question(
    db: Session,
    *,
    workspace: Workspace,
    actor_user_id: Optional[UUID],
    request_id: Optional[str],
    ip_addr: Optional[str],
    embedding_provider: EmbeddingProvider,
    llm_provider: LLMProvider,
    question: str,
    top_k: int = 6,
    document_ids: Optional[list[UUID]] = None,
    document_types: Optional[list[str]] = None,
    min_score: Optional[float] = None,
) -> QuestionResponse:
    """
    Answer a workspace-scoped question strictly from M3 semantic search evidence.

    - Enforces local-only residency policy before any embedding or LLM call.
    - Reuses `search_workspace_chunks` for workspace isolation, active/current
      document version filtering, and embedding compatibility checks.
    - Passes only retrieved evidence to the configured LLM provider.
    - Validates and maps all citations to actual retrieved chunks.
    - Never logs question text, answer text, or document content.
    """
    cleaned_question = (question or "").strip()
    if not cleaned_question:
        raise LLMError("LLM_EMPTY_QUESTION", "Question cannot be empty.")

    # Hard-block cloud LLM calls for local_only workspaces before retrieval or inference.
    assert_cloud_llm_allowed(
        workspace.data_residency_policy,
        provider_name=llm_provider.provider_name,
    )

    search_response = search_workspace_chunks(
        db,
        workspace=workspace,
        actor_user_id=actor_user_id,
        request_id=request_id,
        ip_addr=ip_addr,
        embedding_provider=embedding_provider,
        query=cleaned_question,
        top_k=top_k,
        document_ids=document_ids,
        document_types=document_types,
        min_score=min_score,
    )

    if not search_response.results:
        record_audit_event(
            db,
            action="document.qa_answered",
            resource_type="workspace",
            resource_id=str(workspace.id),
            workspace_id=workspace.id,
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip_addr=ip_addr,
            metadata={
                "top_k": top_k,
                "result_count": 0,
                "citation_count": 0,
                "sufficient_evidence": False,
                "llm_provider": llm_provider.provider_name,
                "llm_model": llm_provider.model_name,
                "embedding_provider": search_response.embedding_provider,
                "embedding_model": search_response.embedding_model,
                "embedding_dim": search_response.embedding_dim,
            },
            commit=True,
        )
        return QuestionResponse(
            answer=INSUFFICIENT_EVIDENCE_MESSAGE,
            sufficient_evidence=False,
            citations=[],
            sources=[],
            llm_provider=llm_provider.provider_name,
            llm_model=llm_provider.model_name,
            embedding_provider=search_response.embedding_provider,
            embedding_model=search_response.embedding_model,
            embedding_dim=search_response.embedding_dim,
        )

    evidence_items, source_map = _build_evidence_items(search_response.results)

    try:
        raw_output = llm_provider.generate_grounded_answer(
            question=cleaned_question,
            evidence=evidence_items,
        )
        validated_output = (
            raw_output
            if isinstance(raw_output, LLMQuestionAnswerOutput)
            else LLMQuestionAnswerOutput.model_validate(raw_output)
        )
    except LLMError:
        raise
    except Exception as exc:
        raise LLMError(
            "LLM_API_ERROR",
            "LLM request failed.",
            retryable=False,
        ) from exc

    sufficient, answer, citations = _map_grounded_citations(validated_output, source_map)

    record_audit_event(
        db,
        action="document.qa_answered",
        resource_type="workspace",
        resource_id=str(workspace.id),
        workspace_id=workspace.id,
        actor_user_id=actor_user_id,
        request_id=request_id,
        ip_addr=ip_addr,
        metadata={
            "top_k": top_k,
            "result_count": len(search_response.results),
            "citation_count": len(citations),
            "sufficient_evidence": sufficient,
            "llm_provider": llm_provider.provider_name,
            "llm_model": llm_provider.model_name,
            "embedding_provider": search_response.embedding_provider,
            "embedding_model": search_response.embedding_model,
            "embedding_dim": search_response.embedding_dim,
        },
        commit=True,
    )

    return QuestionResponse(
        answer=answer,
        sufficient_evidence=sufficient,
        citations=citations,
        sources=search_response.results,
        llm_provider=llm_provider.provider_name,
        llm_model=llm_provider.model_name,
        embedding_provider=search_response.embedding_provider,
        embedding_model=search_response.embedding_model,
        embedding_dim=search_response.embedding_dim,
    )
