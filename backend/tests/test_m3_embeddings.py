import math
from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.services.embeddings import (
    EmbeddingError,
    EmbeddingUnavailableError,
    GeminiEmbeddingProvider,
    MockEmbeddingProvider,
    assert_cloud_embeddings_allowed,
    create_embedding_provider,
    validate_and_normalize_vector,
)


def _l2_norm(vec: list[float]) -> float:
    return math.sqrt(sum(v * v for v in vec))


def _fake_response(vectors: list[list[float]]):
    return SimpleNamespace(embeddings=[SimpleNamespace(values=v) for v in vectors])


class _FakeApiError(Exception):
    def __init__(self, code: int, message: str = "api error") -> None:
        super().__init__(message)
        self.code = code


class _FakeGenaiModels:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[dict] = []

    def embed_content(self, *, model, contents, config):
        self.calls.append(
            {
                "model": model,
                "contents": list(contents),
                "task_type": config.task_type,
                "output_dimensionality": config.output_dimensionality,
            }
        )
        return self._handler(model, list(contents), config)


def _fake_client(handler):
    models = _FakeGenaiModels(handler)
    return SimpleNamespace(models=models), models


def test_validate_and_normalize_vector_rules():
    # Unnormalized 768-dim vector -> normalized to unit length
    raw = [2.0] * 768
    normed = validate_and_normalize_vector(raw, 768)
    assert len(normed) == 768
    assert abs(_l2_norm(normed) - 1.0) < 1e-6

    # Wrong dimension rejected
    with pytest.raises(EmbeddingError) as dim_exc:
        validate_and_normalize_vector([1.0] * 10, 768)
    assert dim_exc.value.error_code == "EMBEDDING_DIMENSION_MISMATCH"

    # Non-finite values rejected
    bad_nan = [1.0] * 767 + [float("nan")]
    with pytest.raises(EmbeddingError) as nan_exc:
        validate_and_normalize_vector(bad_nan, 768)
    assert nan_exc.value.error_code == "EMBEDDING_INVALID_VECTOR"

    bad_inf = [1.0] * 767 + [float("inf")]
    with pytest.raises(EmbeddingError):
        validate_and_normalize_vector(bad_inf, 768)

    # Boolean rejected
    bad_bool = [1.0] * 767 + [True]
    with pytest.raises(EmbeddingError):
        validate_and_normalize_vector(bad_bool, 768)

    # Zero vector rejected
    with pytest.raises(EmbeddingError) as zero_exc:
        validate_and_normalize_vector([0.0] * 768, 768)
    assert zero_exc.value.error_code == "EMBEDDING_ZERO_VECTOR"


def test_gemini_provider_batching_task_types_and_normalization():
    settings = Settings(
        _env_file=None,
        embedding_provider="gemini",
        embedding_model="gemini-embedding-001",
        embedding_dimension=768,
        gemini_api_key="dummy-test-key-never-sent",
    )
    # Return intentionally unnormalized vectors (raw norm >> 1) to prove L2 normalization runs.
    client, models = _fake_client(
        lambda _m, contents, _cfg: _fake_response([[3.0 + i] * 768 for i in range(len(contents))])
    )
    provider = GeminiEmbeddingProvider(settings, client=client, batch_size=32)

    texts = [f"clause {i}" for i in range(70)]
    doc_result = provider.embed_documents(texts)
    assert doc_result.provider == "gemini"
    assert doc_result.model == "gemini-embedding-001"
    assert doc_result.dimension == 768
    assert len(doc_result.vectors) == 70
    assert [len(c["contents"]) for c in models.calls] == [32, 32, 6]
    assert all(c["task_type"] == "RETRIEVAL_DOCUMENT" for c in models.calls)
    assert all(c["output_dimensionality"] == 768 for c in models.calls)
    assert all(len(v) == 768 and abs(_l2_norm(v) - 1.0) < 1e-6 for v in doc_result.vectors)

    q_result = provider.embed_query("What is the termination notice period?")
    assert len(q_result.vectors) == 1
    assert len(q_result.vectors[0]) == 768
    assert abs(_l2_norm(q_result.vectors[0]) - 1.0) < 1e-6
    assert models.calls[-1]["task_type"] == "RETRIEVAL_QUERY"
    assert models.calls[-1]["output_dimensionality"] == 768


def test_gemini_provider_retries_transient_429_and_5xx_only():
    settings = Settings(_env_file=None, embedding_provider="gemini", gemini_api_key="dummy")
    sleeps: list[float] = []
    attempts = {"count": 0}

    def _flaky_handler(_m, contents, _cfg):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise _FakeApiError(429, "rate limited")
        if attempts["count"] == 2:
            raise _FakeApiError(503, "temporarily unavailable")
        return _fake_response([[1.5] * 768 for _ in contents])

    client, _ = _fake_client(_flaky_handler)
    provider = GeminiEmbeddingProvider(
        settings,
        client=client,
        max_retries=2,
        base_backoff_seconds=1.0,
        sleep_fn=sleeps.append,
    )
    res = provider.embed_documents(["hello"])
    assert len(res.vectors) == 1
    assert attempts["count"] == 3
    assert sleeps == [1.0, 2.0]

    # Exhausted transient retries raise retryable EmbeddingError
    always_503, _ = _fake_client(lambda *_args: (_ for _ in ()).throw(_FakeApiError(503)))
    provider_fail = GeminiEmbeddingProvider(
        settings, client=always_503, max_retries=2, sleep_fn=lambda _: None
    )
    with pytest.raises(EmbeddingError) as exc_info:
        provider_fail.embed_documents(["hello"])
    assert exc_info.value.error_code == "EMBEDDING_TRANSIENT_FAILURE"
    assert exc_info.value.retryable is True


@pytest.mark.parametrize("status_code,expected_code", [(401, "EMBEDDING_AUTH_ERROR"), (403, "EMBEDDING_AUTH_ERROR"), (400, "EMBEDDING_REQUEST_INVALID")])
def test_gemini_provider_does_not_retry_permanent_errors(status_code, expected_code):
    settings = Settings(_env_file=None, embedding_provider="gemini", gemini_api_key="dummy")
    attempts = {"count": 0}

    def _perm_fail(_m, _c, _cfg):
        attempts["count"] += 1
        raise _FakeApiError(status_code, "permanent failure")

    client, _ = _fake_client(_perm_fail)
    provider = GeminiEmbeddingProvider(
        settings, client=client, max_retries=2, sleep_fn=lambda _: None
    )
    with pytest.raises(EmbeddingError) as exc_info:
        provider.embed_documents(["test"])
    assert exc_info.value.error_code == expected_code
    assert exc_info.value.retryable is False
    assert attempts["count"] == 1


def test_gemini_provider_missing_key_raises_without_mock_fallback():
    settings = Settings(_env_file=None, embedding_provider="gemini", gemini_api_key=None)
    provider = create_embedding_provider(settings)
    assert isinstance(provider, GeminiEmbeddingProvider)
    with pytest.raises(EmbeddingUnavailableError) as exc_info:
        provider.embed_query("test query")
    assert exc_info.value.error_code == "EMBEDDING_NOT_CONFIGURED"


def test_local_only_residency_guard_hard_blocks_gemini():
    ws_local = SimpleNamespace(data_residency_policy="local_only")
    ws_cloud = SimpleNamespace(data_residency_policy="cloud_allowed")

    with pytest.raises(EmbeddingUnavailableError) as exc_info:
        assert_cloud_embeddings_allowed(ws_local, provider_name="gemini")
    assert exc_info.value.error_code == "EMBEDDING_BLOCKED_LOCAL_ONLY"
    assert exc_info.value.retryable is False

    # String policy also works
    with pytest.raises(EmbeddingUnavailableError) as exc_info2:
        assert_cloud_embeddings_allowed("local_only", provider_name="gemini")
    assert exc_info2.value.error_code == "EMBEDDING_BLOCKED_LOCAL_ONLY"

    # cloud_allowed permits gemini; local_only permits offline mock provider
    assert_cloud_embeddings_allowed(ws_cloud, provider_name="gemini")
    assert_cloud_embeddings_allowed(ws_local, provider_name="mock")


def test_mock_provider_is_deterministic_normalized_and_768_dim():
    p1 = MockEmbeddingProvider(dimension=768)
    p2 = MockEmbeddingProvider(dimension=768)

    r1 = p1.embed_documents(["Indemnification clause", "Governing law"])
    r2 = p2.embed_documents(["Indemnification clause", "Governing law"])
    assert r1 == r2
    assert r1.provider == "mock"
    assert r1.dimension == 768
    assert all(len(v) == 768 and abs(_l2_norm(v) - 1.0) < 1e-6 for v in r1.vectors)

    q = p1.embed_query("Indemnification clause")
    assert len(q.vectors[0]) == 768
    assert abs(_l2_norm(q.vectors[0]) - 1.0) < 1e-6

    with pytest.raises(EmbeddingError) as empty_exc:
        p1.embed_query("   ")
    assert empty_exc.value.error_code == "EMBEDDING_EMPTY_QUERY"
