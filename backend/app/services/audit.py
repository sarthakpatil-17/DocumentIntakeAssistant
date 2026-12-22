from typing import Any, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from app.db.models import AuditLog


# Strict allowlist for audit metadata keys.
# Never store passwords, tokens, document contents, or sensitive PII in audit events.
ALLOWED_AUDIT_METADATA_KEYS: frozenset[str] = frozenset(
    {
        "previous_role",
        "new_role",
        "target_user_id",
        "reason",
        "mime_type",
        "byte_size",
        "version_number",
        "document_type",
        "data_residency_policy",
        "default_llm_provider",
        "fields_updated",
        "revoked_family",
        "expires_in_seconds",
        "status",
        "processing_status",
        "page_count",
        "ocr_used",
        "ocr_engine",
        "error_code",
        "attempt_number",
        "parse_duration_ms",
        "indexing_status",
        "chunk_count",
        "embedding_model",
        "embedding_dim",
        "embedding_provider",
        "top_k",
        "result_count",
        "search_mode",
        "semantic_result_count",
        "keyword_result_count",
        "hybrid_match_count",
        "keyword_fallback_used",
        "rrf_k",
        "llm_provider",
        "llm_model",
        "sufficient_evidence",
        "citation_count",
        "sufficient_content",
        "batches_processed",
        "truncated",
        "rejected_evidence_count",
        "entity_count",
        "date_count",
        "money_count",
        "topic_count",
        "section_count",
        "clause_count",
        "obligation_count",
        "risk_count",
        "high_risk_count",
        "identical",
        "added_count",
        "removed_count",
        "modified_count",
        "formatting_only_count",
    }
)


def sanitize_audit_metadata(metadata: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not metadata:
        return {}
    return {
        key: value
        for key, value in metadata.items()
        if key in ALLOWED_AUDIT_METADATA_KEYS
    }


def record_audit_event(
    db: Session,
    *,
    action: str,
    resource_type: str,
    resource_id: Optional[str] = None,
    workspace_id: Optional[UUID] = None,
    actor_user_id: Optional[UUID] = None,
    request_id: Optional[str] = None,
    ip_addr: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    commit: bool = False,
) -> AuditLog:
    """Append an immutable audit log record with allowlisted non-sensitive metadata."""
    event = AuditLog(
        workspace_id=workspace_id,
        actor_user_id=actor_user_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id is not None else None,
        request_id=request_id,
        ip_addr=ip_addr,
        metadata_json=sanitize_audit_metadata(metadata),
    )
    db.add(event)
    if commit:
        db.commit()
        db.refresh(event)
    return event
