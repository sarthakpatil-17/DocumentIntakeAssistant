from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.api.deps import (
    WorkspaceContext,
    get_client_ip,
    get_embedding_provider,
    get_request_id,
    get_workspace_context,
)
from app.core.database import get_db
from app.schemas.document import SearchRequest, SearchResponse
from app.services.embeddings import (
    EmbeddingError,
    EmbeddingProvider,
    EmbeddingUnavailableError,
)
from app.services.semantic_search import search_workspace_chunks


router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["search"])


@router.post("/search", response_model=SearchResponse)
def semantic_search(
    payload: SearchRequest,
    request: Request,
    ctx: WorkspaceContext = Depends(get_workspace_context),
    db: Session = Depends(get_db),
    embedding_provider: EmbeddingProvider = Depends(get_embedding_provider),
) -> SearchResponse:
    """
    Search indexed chunks strictly inside the authorized workspace using hybrid
    semantic + full-text keyword retrieval (Reciprocal Rank Fusion).
    Returns ranked evidence snippets with relevance metadata and source links.
    """
    try:
        return search_workspace_chunks(
            db,
            workspace=ctx.workspace,
            actor_user_id=ctx.user.id,
            request_id=get_request_id(request),
            ip_addr=get_client_ip(request),
            embedding_provider=embedding_provider,
            query=payload.query,
            top_k=payload.top_k,
            document_ids=payload.document_ids,
            document_types=list(payload.document_types) if payload.document_types else None,
            min_score=payload.min_score,
            search_mode=payload.search_mode,
        )
    except EmbeddingUnavailableError as exc:
        http_status = (
            status.HTTP_409_CONFLICT
            if exc.error_code == "EMBEDDING_BLOCKED_LOCAL_ONLY"
            else status.HTTP_503_SERVICE_UNAVAILABLE
        )
        raise HTTPException(
            status_code=http_status,
            detail={"code": exc.error_code, "message": exc.detail_safe},
        ) from exc
    except EmbeddingError as exc:
        http_status = (
            status.HTTP_503_SERVICE_UNAVAILABLE
            if exc.retryable
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(
            status_code=http_status,
            detail={"code": exc.error_code, "message": exc.detail_safe},
        ) from exc
