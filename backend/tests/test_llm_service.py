from app.services.llm_service import MockLLMProvider


def test_multiple_specific_gifts():
    provider = MockLLMProvider()

    result = provider.extract(
        "I want to give my laptop to my sister and my watch to my brother."
    )

    assert result.needs_clarification is False

    assert result.updates.specific_gifts == [
        "my laptop to my sister",
        "my watch to my brother",
    ]

    assert result.updates.additional_wishes is None


def test_single_specific_gift():
    provider = MockLLMProvider()

    result = provider.extract(
        "I want to give my car to my son."
    )

    assert result.updates.specific_gifts == [
        "my car to my son"
    ]

    assert result.updates.additional_wishes is None


def test_explicit_gift_list():
    provider = MockLLMProvider()

    result = provider.extract(
        "Specific gifts include my laptop to my sister, "
        "my watch to my brother."
    )

    assert result.updates.specific_gifts == [
        "my laptop to my sister",
        "my watch to my brother",
    ]


def test_gifts_do_not_corrupt_other_fields():
    provider = MockLLMProvider()

    result = provider.extract(
        "My name is Sarthak Patil. "
        "My home address is Pune. "
        "I want this document to cover my assets worldwide. "
        "I have no children. "
        "My executor is Rahul who is my brother. "
        "I want to give my laptop to my sister and my watch to my brother."
    )

    updates = result.updates

    assert updates.full_name == "Sarthak Patil"

    assert updates.home_address == "Pune"

    assert updates.covers_worldwide_assets is True

    assert updates.has_children is False

    assert updates.children == []

    assert updates.executor.name == "Rahul"

    assert updates.executor.relationship == "my brother"

    assert updates.specific_gifts == [
        "my laptop to my sister",
        "my watch to my brother",
    ]

    assert updates.additional_wishes is None