import pytest

from app.models.llm import WishesUpdates
from app.models.state import Executor
from app.services.session_manager import SessionManager


def test_create_and_get_session():
    manager = SessionManager()

    session_id = manager.create_session()

    session = manager.get_session(session_id)

    assert session is not None
    assert session.state.full_name is None
    assert session.messages == []


def test_created_sessions_are_unique():
    manager = SessionManager()

    first_id = manager.create_session()
    second_id = manager.create_session()

    assert first_id != second_id


def test_missing_session_raises_error():
    manager = SessionManager()

    with pytest.raises(KeyError):
        manager.get_session("invalid-session-id")


def test_add_user_message():
    manager = SessionManager()

    session_id = manager.create_session()

    manager.add_message(
        session_id,
        "user",
        "My name is Sarthak Patil.",
    )

    messages = manager.get_messages(session_id)

    assert messages == [
        {
            "role": "user",
            "content": "My name is Sarthak Patil.",
        }
    ]


def test_add_assistant_message():
    manager = SessionManager()

    session_id = manager.create_session()

    manager.add_message(
        session_id,
        "assistant",
        "What is your full name?",
    )

    messages = manager.get_messages(session_id)

    assert messages[0]["role"] == "assistant"
    assert messages[0]["content"] == "What is your full name?"


def test_invalid_message_role_is_rejected():
    manager = SessionManager()

    session_id = manager.create_session()

    with pytest.raises(ValueError):
        manager.add_message(
            session_id,
            "system",
            "Invalid message.",
        )


def test_empty_message_is_rejected():
    manager = SessionManager()

    session_id = manager.create_session()

    with pytest.raises(ValueError):
        manager.add_message(
            session_id,
            "user",
            "   ",
        )


def test_update_session_state():
    manager = SessionManager()

    session_id = manager.create_session()

    updates = WishesUpdates(
        full_name="Sarthak Patil",
        home_address="Pune",
    )

    state = manager.update_state(
        session_id,
        updates,
    )

    assert state.full_name == "Sarthak Patil"
    assert state.home_address == "Pune"


def test_update_executor():
    manager = SessionManager()

    session_id = manager.create_session()

    updates = WishesUpdates(
        executor=Executor(
            name="Rahul",
            relationship="my brother",
        )
    )

    state = manager.update_state(
        session_id,
        updates,
    )

    assert state.executor.name == "Rahul"
    assert state.executor.relationship == "my brother"


def test_sessions_are_isolated():
    manager = SessionManager()

    first_id = manager.create_session()
    second_id = manager.create_session()

    manager.add_message(
        first_id,
        "user",
        "My name is Sarthak.",
    )

    manager.update_state(
        first_id,
        WishesUpdates(
            full_name="Sarthak"
        ),
    )

    first_session = manager.get_session(first_id)
    second_session = manager.get_session(second_id)

    assert first_session.state.full_name == "Sarthak"
    assert second_session.state.full_name is None

    assert len(first_session.messages) == 1
    assert len(second_session.messages) == 0