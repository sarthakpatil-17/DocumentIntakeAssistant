import logging
from functools import lru_cache

from fastapi import APIRouter, Depends, HTTPException

from app.core.config import get_settings
from app.models.chat import ChatRequest, ChatResponse
from app.services.conversation import ConversationEngine
from app.services.document_generator import DocumentGenerator
from app.services.llm_service import LLMProvider, create_llm_provider
from app.services.session_manager import SessionManager
from app.services.state_manager import StateManager


logger = logging.getLogger(__name__)

# Temporary legacy Personal Wishes intake route (preserved under /api/legacy/chat).
router = APIRouter(prefix="/api/legacy/chat", tags=["legacy-intake"])

session_manager = SessionManager()
state_manager = StateManager()
conversation_engine = ConversationEngine()
document_generator = DocumentGenerator()


@lru_cache(maxsize=1)
def _cached_llm_provider() -> LLMProvider:
    return create_llm_provider(get_settings())


def get_llm_provider() -> LLMProvider:
    """Resolve the LLM provider lazily so startup/imports never require unused keys."""
    return _cached_llm_provider()


def clear_llm_provider_cache() -> None:
    """Clear cached LLM provider instance (useful for tests)."""
    _cached_llm_provider.cache_clear()


@router.post("", response_model=ChatResponse)
def chat(
    request: ChatRequest,
    llm_provider: LLMProvider = Depends(get_llm_provider),
) -> ChatResponse:
    """
    Process one user message and return the updated intake state.

    Structured WishesState is the source of truth.
    LLM output is validated before state updates are applied.
    """

    # 1. Validate incoming message
    if not request.message.strip():
        raise HTTPException(
            status_code=400,
            detail="Message cannot be empty.",
        )

    # 2. Create or retrieve session
    if request.session_id is None:
        session_id = session_manager.create_session()
    else:
        session_id = request.session_id
        try:
            session_manager.get_session(session_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="Session not found.",
            ) from exc

    # 3. Store user message
    session_manager.add_message(session_id, "user", request.message)
    session = session_manager.get_session(session_id)

    # 4. Extract structured information using configured LLM provider
    try:
        extraction = llm_provider.extract(request.message)
    except Exception as exc:
        logger.error(
            "LLM processing error",
            extra={
                "session_id": session_id,
                "error_type": type(exc).__name__,
            },
        )
        raise HTTPException(
            status_code=502,
            detail=(
                "The AI service is temporarily unavailable. "
                "Please try again."
            ),
        ) from exc

    # 5. Validate LLM response
    try:
        validated_extraction = LLMProvider.validate_response(
            extraction.model_dump()
        )
    except ValueError as exc:
        logger.error(
            "LLM validation error",
            extra={
                "session_id": session_id,
                "error_type": type(exc).__name__,
            },
        )
        raise HTTPException(
            status_code=502,
            detail=(
                "The AI service returned an invalid response. "
                "Please try again."
            ),
        ) from exc

    # 6. Handle clarification or apply validated updates
    if validated_extraction.needs_clarification:
        assistant_message = (
            validated_extraction.clarification_question
            or "Could you please clarify that?"
        )
    else:
        session.state = state_manager.apply_updates(
            session.state,
            validated_extraction.updates,
        )
        next_question = conversation_engine.get_next_question(session.state)
        assistant_message = (
            next_question
            if next_question is not None
            else (
                "Thank you. I have collected the available "
                "information for your Personal Wishes Document."
            )
        )

    # 7. Store assistant response and regenerate document from structured state
    session_manager.add_message(session_id, "assistant", assistant_message)
    document = document_generator.generate(session.state)

    return ChatResponse(
        session_id=session_id,
        assistant_message=assistant_message,
        state=session.state,
        document=document,
    )
