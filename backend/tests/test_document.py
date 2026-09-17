from app.models.state import Executor, WishesState
from app.services.document_generator import DocumentGenerator


def test_generate_complete_document():
    generator = DocumentGenerator()

    state = WishesState(
        full_name="Sarthak Patil",
        home_address="Pune",
        covers_worldwide_assets=True,
        has_children=True,
        children=["Aarav", "Ananya"],
        executor=Executor(
            name="Rahul",
            relationship="my brother",
        ),
        specific_gifts=[
            "my laptop to my sister",
            "my watch to my brother",
        ],
        additional_wishes="I want my family to stay together.",
    )

    document = generator.generate(state)

    assert "# FICTIONAL PERSONAL WISHES DOCUMENT" in document
    assert "**NOT LEGAL ADVICE**" in document
    assert "**Full Name:** Sarthak Patil" in document
    assert "**Home Address:** Pune" in document
    assert "**Covers Worldwide Assets:** Yes" in document
    assert "**Has Children:** Yes" in document
    assert "- Aarav" in document
    assert "- Ananya" in document
    assert "**Name:** Rahul" in document
    assert "**Relationship:** my brother" in document
    assert "- my laptop to my sister" in document
    assert "- my watch to my brother" in document
    assert "I want my family to stay together." in document


def test_unknown_values_are_not_invented():
    generator = DocumentGenerator()

    state = WishesState()

    document = generator.generate(state)

    assert "**Full Name:** Not yet provided" in document
    assert "**Home Address:** Not yet provided" in document

    assert (
        "**Covers Worldwide Assets:** Not yet confirmed"
        in document
    )

    assert (
        "**Has Children:** Not yet confirmed"
        in document
    )

    assert "**Name:** Not yet provided" in document
    assert "**Relationship:** Not yet provided" in document

    # None means the user has not answered the specific-gifts question.
    assert "_Not yet provided_" in document


def test_no_children_is_displayed_correctly():
    generator = DocumentGenerator()

    state = WishesState(
        full_name="Sarthak Patil",
        home_address="Pune",
        covers_worldwide_assets=False,
        has_children=False,
        executor=Executor(
            name="Rahul",
            relationship="my brother",
        ),
        specific_gifts=[],
        additional_wishes=None,
    )

    document = generator.generate(state)

    assert "**Has Children:** No" in document
    assert "**Children:** None" in document


def test_unknown_children_are_not_displayed_as_none():
    generator = DocumentGenerator()

    state = WishesState(
        has_children=None,
        children=[],
    )

    document = generator.generate(state)

    assert (
        "**Has Children:** Not yet confirmed"
        in document
    )

    assert "**Children:** Not yet provided" in document


def test_no_specific_gifts_are_displayed_as_none_specified():
    generator = DocumentGenerator()

    state = WishesState(
        specific_gifts=[],
    )

    document = generator.generate(state)

    assert "## Specific Gifts" in document
    assert "_None specified_" in document
    assert "_Not yet provided_" not in document


def test_unknown_specific_gifts_are_displayed_as_not_yet_provided():
    generator = DocumentGenerator()

    state = WishesState(
        specific_gifts=None,
    )

    document = generator.generate(state)

    assert "## Specific Gifts" in document
    assert "_Not yet provided_" in document
    assert "_None specified_" not in document


def test_document_uses_latest_state():
    generator = DocumentGenerator()

    state = WishesState(
        full_name="Sarthak Patil"
    )

    first_document = generator.generate(state)

    state.full_name = "Sarthak Rajesh Patil"

    second_document = generator.generate(state)

    assert "Sarthak Patil" in first_document
    assert "Sarthak Rajesh Patil" in second_document