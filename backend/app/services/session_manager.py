from uuid import uuid4

from app.models.llm import WishesUpdates
from app.models.state import WishesState


class Session:
    """Stores state and conversation history for one intake session."""

    def __init__(self) -> None:
        self.state = WishesState()
        self.messages: list[dict[str, str]] = []


class SessionManager:
    """Manages in-memory intake sessions."""

    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}

    def create_session(self) -> str:
        """Create a new intake session and return its ID."""

        session_id = str(uuid4())

        self._sessions[session_id] = Session()

        return session_id

    def get_session(self, session_id: str) -> Session:
        """
        Return an existing session.

        Raises:
            KeyError: If the session does not exist.
        """

        if session_id not in self._sessions:
            raise KeyError(f"Session not found: {session_id}")

        return self._sessions[session_id]

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
    ) -> None:
        """Add a user or assistant message to the session history."""

        if role not in {"user", "assistant"}:
            raise ValueError(
                "role must be either 'user' or 'assistant'"
            )

        if not content.strip():
            raise ValueError(
                "message content cannot be empty"
            )

        session = self.get_session(session_id)

        session.messages.append(
            {
                "role": role,
                "content": content,
            }
        )

    def get_messages(
        self,
        session_id: str,
    ) -> list[dict[str, str]]:
        """Return a copy of the conversation history."""

        session = self.get_session(session_id)

        return list(session.messages)

    def get_state(
        self,
        session_id: str,
    ) -> WishesState:
        """Return the structured state for a session."""

        session = self.get_session(session_id)

        return session.state

    def update_state(
        self,
        session_id: str,
        updates: WishesUpdates,
    ) -> WishesState:
        """
        Apply validated updates directly to the session state.

        The API will normally use StateManager before calling this method.
        """

        session = self.get_session(session_id)

        if updates.full_name is not None:
            session.state.full_name = updates.full_name

        if updates.home_address is not None:
            session.state.home_address = updates.home_address

        if updates.covers_worldwide_assets is not None:
            session.state.covers_worldwide_assets = (
                updates.covers_worldwide_assets
            )

        if updates.has_children is not None:
            session.state.has_children = updates.has_children

        if updates.children is not None:
            session.state.children = list(updates.children)

        if updates.executor is not None:
            if updates.executor.name is not None:
                session.state.executor.name = updates.executor.name

            if updates.executor.relationship is not None:
                session.state.executor.relationship = (
                    updates.executor.relationship
                )

        if updates.specific_gifts is not None:
            session.state.specific_gifts = list(
                updates.specific_gifts
            )

        if updates.additional_wishes is not None:
            session.state.additional_wishes = (
                updates.additional_wishes
            )

        return session.state