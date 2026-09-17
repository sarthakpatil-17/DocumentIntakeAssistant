from fastapi import APIRouter, HTTPException

from app.models.chat import ChatRequest, ChatResponse
from app.services.conversation import ConversationEngine
from app.services.document_generator import DocumentGenerator
from app.services.llm_service import GeminiLLMProvider, LLMProvider
from app.services.session_manager import SessionManager
from app.services.state_manager import StateManager


router = APIRouter(prefix="/chat", tags=["chat"])


session_manager = SessionManager()
llm_provider = GeminiLLMProvider()
state_manager = StateManager()
conversation_engine = ConversationEngine()
document_generator = DocumentGenerator()


@router.post("", response_model=ChatResponse)
def chat(request: ChatRequest) -> ChatResponse:
    """
    Process one user message and return the updated intake state.

    Structured WishesState is the source of truth.
    LLM output is validated before state updates are applied.
    """

    # ---------------------------------------------------------
    # 1. Validate incoming message
    # ---------------------------------------------------------
    if not request.message.strip():
        raise HTTPException(
            status_code=400,
            detail="Message cannot be empty.",
        )

    # ---------------------------------------------------------
    # 2. Create or retrieve session
    # ---------------------------------------------------------
    if request.session_id is None:
        session_id = session_manager.create_session()

    else:
        session_id = request.session_id

        try:
            session_manager.get_session(session_id)

        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="Session not found.",
            )

    # ---------------------------------------------------------
    # 3. Store user message
    # ---------------------------------------------------------
    session_manager.add_message(
        session_id,
        "user",
        request.message,
    )

    session = session_manager.get_session(session_id)

    # ---------------------------------------------------------
    # 4. Extract structured information using LLM
    # ---------------------------------------------------------
    try:
        extraction = llm_provider.extract(
            request.message
        )

    except Exception as exc:
        # Log the provider error for developers.
        # Do not expose API keys or provider details to users.
        print(
            f"LLM processing error: "
            f"{type(exc).__name__}: {exc}"
        )

        raise HTTPException(
            status_code=502,
            detail=(
                "The AI service is temporarily unavailable. "
                "Please try again."
            ),
        ) from exc

    # ---------------------------------------------------------
    # 5. Validate LLM response
    # ---------------------------------------------------------
    try:
        validated_extraction = (
            LLMProvider.validate_response(
                extraction.model_dump()
            )
        )

    except ValueError as exc:
        print(
            f"LLM validation error: "
            f"{type(exc).__name__}: {exc}"
        )

        raise HTTPException(
            status_code=502,
            detail=(
                "The AI service returned an invalid response. "
                "Please try again."
            ),
        ) from exc

    # ---------------------------------------------------------
    # 6. Handle clarification
    # ---------------------------------------------------------
    if validated_extraction.needs_clarification:

        assistant_message = (
            validated_extraction.clarification_question
            or "Could you please clarify that?"
        )

    # ---------------------------------------------------------
    # 7. Apply validated updates
    # ---------------------------------------------------------
    else:

        session.state = state_manager.apply_updates(
            session.state,
            validated_extraction.updates,
        )

        # -----------------------------------------------------
        # 8. Determine next missing information
        # -----------------------------------------------------
        next_question = (
            conversation_engine.get_next_question(
                session.state
            )
        )

        if next_question is not None:
            assistant_message = next_question

        else:
            assistant_message = (
                "Thank you. I have collected the available "
                "information for your Personal Wishes Document."
            )

    # ---------------------------------------------------------
    # 9. Store assistant response
    # ---------------------------------------------------------
    session_manager.add_message(
        session_id,
        "assistant",
        assistant_message,
    )

    # ---------------------------------------------------------
    # 10. Generate document from structured state
    # ---------------------------------------------------------
    document = document_generator.generate(
        session.state
    )

    # ---------------------------------------------------------
    # 11. Return response
    # ---------------------------------------------------------
    return ChatResponse(
        session_id=session_id,
        assistant_message=assistant_message,
        state=session.state,
        document=document,
    )