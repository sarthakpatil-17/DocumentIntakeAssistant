import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.api.chat import clear_llm_provider_cache, get_llm_provider
from app.core.config import Settings, clear_settings_cache
from app.core.logging import JsonFormatter
from app.main import create_app
from app.models.llm import WishesUpdates
from app.services.llm_service import MockLLMProvider, create_llm_provider
from app.services.session_manager import SessionManager


@pytest.fixture(autouse=True)
def _reset_caches(monkeypatch):
    clear_settings_cache()
    clear_llm_provider_cache()
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    yield
    clear_settings_cache()
    clear_llm_provider_cache()


def test_default_settings_without_env_uses_mock_provider():
    settings = Settings(_env_file=None)
    assert settings.llm_provider == "mock"
    assert settings.gemini_api_key is None
    assert isinstance(create_llm_provider(settings), MockLLMProvider)


def test_create_llm_provider_mock_without_api_key():
    settings = Settings(_env_file=None, llm_provider="mock", gemini_api_key=None)
    provider = create_llm_provider(settings)
    assert isinstance(provider, MockLLMProvider)


def test_create_llm_provider_gemini_requires_api_key():
    settings = Settings(_env_file=None, llm_provider="gemini", gemini_api_key=None)
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        create_llm_provider(settings)


def test_default_llm_model_is_configurable_baseline():
    settings = Settings(_env_file=None)
    assert settings.llm_model == "gemini-3.5-flash-lite"

    override = Settings(_env_file=None, llm_model="gemini-2.5-pro")
    assert override.llm_model == "gemini-2.5-pro"


def test_json_formatter_allowlists_extra_fields():
    formatter = JsonFormatter()
    record = logging.LogRecord(
        name="app.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Structured event",
        args=(),
        exc_info=None,
    )
    record.session_id = "sess-123"
    record.error_type = "ValueError"
    record.api_key = "should-not-appear"
    record.user_message = "sensitive user text"
    record.document = "sensitive contract body"
    record.password = "super-secret"
    record.arbitrary_field = "drop-me"

    payload = json.loads(formatter.format(record))
    assert payload["session_id"] == "sess-123"
    assert payload["error_type"] == "ValueError"
    for blocked in (
        "api_key",
        "user_message",
        "document",
        "password",
        "arbitrary_field",
    ):
        assert blocked not in payload


def test_health_endpoint_without_gemini_key_or_llm_provider():
    app = create_app()
    client = TestClient(app)

    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "healthy"
    assert body["llm_provider"] == "mock"
    assert "gemini_api_key" not in str(body).lower()


def test_legacy_chat_endpoint_flow_with_default_mock_provider():
    app = create_app()
    client = TestClient(app)

    # Empty message -> 400
    empty_res = client.post("/api/legacy/chat", json={"message": "   "})
    assert empty_res.status_code == 400

    # Unknown session -> 404
    missing_res = client.post(
        "/api/legacy/chat",
        json={"session_id": "non-existent", "message": "Hello"},
    )
    assert missing_res.status_code == 404

    # Valid message -> 200 with updated state & generated document
    res = client.post(
        "/api/legacy/chat",
        json={"message": "My name is Sarthak Patil."},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["session_id"]
    assert data["state"]["full_name"] == "Sarthak Patil"
    assert "Sarthak Patil" in data["document"]
    assert data["assistant_message"] == "What is your home address?"


def test_get_llm_provider_defaults_to_mock_when_env_unset():
    provider = get_llm_provider()
    assert isinstance(provider, MockLLMProvider)


def test_session_manager_update_state_preserves_has_additional_wishes():
    manager = SessionManager()
    session_id = manager.create_session()
    state = manager.update_state(
        session_id,
        WishesUpdates(has_additional_wishes=False, additional_wishes=None),
    )
    assert state.has_additional_wishes is False
    assert state.additional_wishes is None
