from app.models.state import Executor, WishesState
from app.services.conversation import ConversationEngine


def test_asks_for_full_name_first():
    engine = ConversationEngine()

    state = WishesState()

    assert engine.get_next_question(state) == "What is your full name?"


def test_asks_for_address_after_name():
    engine = ConversationEngine()

    state = WishesState(
        full_name="Sarthak Patil"
    )

    assert engine.get_next_question(state) == "What is your home address?"


def test_asks_for_worldwide_assets_after_address():
    engine = ConversationEngine()

    state = WishesState(
        full_name="Sarthak Patil",
        home_address="Pune",
    )

    assert (
        engine.get_next_question(state)
        == "Should this document cover your assets worldwide?"
    )


def test_asks_about_children():
    engine = ConversationEngine()

    state = WishesState(
        full_name="Sarthak Patil",
        home_address="Pune",
        covers_worldwide_assets=True,
    )

    assert engine.get_next_question(state) == "Do you have any children?"


def test_asks_for_children_names():
    engine = ConversationEngine()

    state = WishesState(
        full_name="Sarthak Patil",
        home_address="Pune",
        covers_worldwide_assets=True,
        has_children=True,
    )

    assert (
        engine.get_next_question(state)
        == "What are the names of your children?"
    )


def test_does_not_ask_children_names_when_no_children():
    engine = ConversationEngine()

    state = WishesState(
        full_name="Sarthak Patil",
        home_address="Pune",
        covers_worldwide_assets=True,
        has_children=False,
    )

    assert (
        engine.get_next_question(state)
        == "Who would you like to name as your executor?"
    )


def test_asks_for_executor_name():
    engine = ConversationEngine()

    state = WishesState(
        full_name="Sarthak Patil",
        home_address="Pune",
        covers_worldwide_assets=True,
        has_children=False,
    )

    assert (
        engine.get_next_question(state)
        == "Who would you like to name as your executor?"
    )


def test_asks_for_executor_relationship():
    engine = ConversationEngine()

    state = WishesState(
        full_name="Sarthak Patil",
        home_address="Pune",
        covers_worldwide_assets=True,
        has_children=False,
        executor=Executor(
            name="Rahul"
        ),
    )

    assert (
        engine.get_next_question(state)
        == "What is your relationship to your executor?"
    )


def test_asks_for_specific_gifts():
    engine = ConversationEngine()

    state = WishesState(
        full_name="Sarthak Patil",
        home_address="Pune",
        covers_worldwide_assets=True,
        has_children=False,
        executor=Executor(
            name="Rahul",
            relationship="my brother",
        ),
    )

    assert (
        engine.get_next_question(state)
        == "Do you have any specific gifts you would like to include?"
    )


def test_asks_for_additional_wishes():
    engine = ConversationEngine()

    state = WishesState(
        full_name="Sarthak Patil",
        home_address="Pune",
        covers_worldwide_assets=True,
        has_children=False,
        executor=Executor(
            name="Rahul",
            relationship="my brother",
        ),
        specific_gifts=[
            "my laptop to my sister"
        ],
    )

    assert (
        engine.get_next_question(state)
        == "Do you have any additional wishes you would like to include?"
    )


def test_complete_state_returns_none():
    engine = ConversationEngine()

    state = WishesState(
        full_name="Sarthak Patil",
        home_address="Pune",
        covers_worldwide_assets=True,
        has_children=False,
        executor=Executor(
            name="Rahul",
            relationship="my brother",
        ),
        specific_gifts=[
            "my laptop to my sister"
        ],
        additional_wishes="I want my family to stay together.",
    )

    assert engine.get_next_question(state) is None


def test_is_complete_returns_false_when_information_missing():
    engine = ConversationEngine()

    state = WishesState(
        full_name="Sarthak Patil"
    )

    assert engine.is_complete(state) is False


def test_is_complete_returns_true_when_all_information_present():
    engine = ConversationEngine()

    state = WishesState(
        full_name="Sarthak Patil",
        home_address="Pune",
        covers_worldwide_assets=True,
        has_children=False,
        executor=Executor(
            name="Rahul",
            relationship="my brother",
        ),
        specific_gifts=[
            "my laptop to my sister"
        ],
        additional_wishes="I want my family to stay together.",
    )

    assert engine.is_complete(state) is True