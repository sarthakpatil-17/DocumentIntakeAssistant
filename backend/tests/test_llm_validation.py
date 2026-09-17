import pytest

from app.models.llm import LLMExtractionResponse
from app.services.llm_service import LLMProvider, MockLLMProvider


def test_valid_llm_response_is_accepted():
    raw_response = {
        "updates": {
            "full_name": "Sarthak Patil",
            "home_address": None,
            "covers_worldwide_assets": None,
            "has_children": None,
            "children": None,
            "executor": None,
            "specific_gifts": None,
            "has_additional_wishes": None,
            "additional_wishes": None,
        },
        "needs_clarification": False,
        "clarification_question": None,
    }

    result = LLMProvider.validate_response(raw_response)

    assert isinstance(result, LLMExtractionResponse)
    assert result.updates.full_name == "Sarthak Patil"


def test_malformed_llm_response_is_rejected():
    raw_response = {
        "updates": {
            "full_name": "Sarthak Patil",
        }
    }

    with pytest.raises(ValueError, match="Invalid LLM response format"):
        LLMProvider.validate_response(raw_response)


def test_wrong_field_type_is_rejected():
    raw_response = {
        "updates": {
            "full_name": "Sarthak Patil",
            "covers_worldwide_assets": "definitely",
        },
        "needs_clarification": False,
        "clarification_question": None,
    }

    with pytest.raises(ValueError, match="Invalid LLM response format"):
        LLMProvider.validate_response(raw_response)


def test_invalid_children_type_is_rejected():
    raw_response = {
        "updates": {
            "full_name": "Sarthak Patil",
            "children": "Rahul and Priya",
        },
        "needs_clarification": False,
        "clarification_question": None,
    }

    with pytest.raises(ValueError, match="Invalid LLM response format"):
        LLMProvider.validate_response(raw_response)


def test_clarification_response_is_validated():
    raw_response = {
        "updates": {},
        "needs_clarification": True,
        "clarification_question": (
            "Could you clarify whether you have children?"
        ),
    }

    result = LLMProvider.validate_response(raw_response)

    assert result.needs_clarification is True
    assert (
        result.clarification_question
        == "Could you clarify whether you have children?"
    )


def test_mock_provider_returns_valid_response():
    provider = MockLLMProvider()

    result = provider.extract("My name is Sarthak Patil.")

    validated = LLMProvider.validate_response(result.model_dump())

    assert validated.updates.full_name == "Sarthak Patil"
    assert validated.needs_clarification is False