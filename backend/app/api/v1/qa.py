from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.api.deps import (
    WorkspaceContext,
    get_client_ip,
    get_embedding_provider,
    get_llm_provider,
    get_request_id,
    get_workspace_context,
)
from app.core.database import get_db
from app.schemas.qa import QuestionRequest, QuestionResponse
from app.services.embeddings import (
    EmbeddingError,
    EmbeddingProvider,
    EmbeddingUnavailableError,
)
from app.services.llm_service import (
    LLMError,
    LLMProvider,
    LLMUnavailableError,
)
from app.services.qa import answer_workspace_question


router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["qa"])


@router.post("/qa", response_model=QuestionResponse)
def workspace_qa(
    payload: QuestionRequest,
    request: Request,
    ctx: WorkspaceContext = Depends(get_workspace_context),
    db: Session = Depends(get_db),
    embedding_provider: EmbeddingProvider = Depends(get_embedding_provider),
    llm_provider: LLMProvider = Depends(get_llm_provider),
) -> QuestionResponse:
    """
    Answer a natural-language question strictly from indexed document evidence
    within the authorized workspace.
    """
    try:
        return answer_workspace_question(
            db,
            workspace=ctx.workspace,
            actor_user_id=ctx.user.id,
            request_id=get_request_id(request),
            ip_addr=get_client_ip(request),
            embedding_provider=embedding_provider,
            llm_provider=llm_provider,
            question=payload.question,
            top_k=payload.top_k,
            document_ids=payload.document_ids,
            document_types=list(payload.document_types) if payload.document_types else None,
            min_score=payload.min_score,
        )
    except LLMUnavailableError as exc:
        http_status = (
            status.HTTP_409_CONFLICT
            if exc.error_code == "LLM_BLOCKED_LOCAL_ONLY"
            else status.HTTP_503_SERVICE_UNAVAILABLE
        )
        raise HTTPException(
            status_code=http_status,
            detail={"code": exc.error_code, "message": exc.detail_safe},
        ) from exc
    except LLMError as exc:
        if exc.retryable:
            http_status = status.HTTP_503_SERVICE_UNAVAILABLE
        elif exc.error_code == "LLM_EMPTY_QUESTION":
            http_status = status.HTTP_400_BAD_REQUEST
        else:
            http_status = status.HTTP_502_BAD_GATEWAY
        raise HTTPException(
            status_code=http_status,
            detail={"code": exc.error_code, "message": exc.detail_safe},
        ) from exc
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
