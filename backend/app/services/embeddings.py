from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import hashlib
import math
import re
import time
from typing import Any, Optional

from app.core.config import Settings, get_settings


DEFAULT_EMBEDDING_BATCH_SIZE = 32
MAX_EMBEDDING_BATCH_SIZE = 64
TRANSIENT_HTTP_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
PERMANENT_AUTH_STATUS_CODES = frozenset({401, 403})
PERMANENT_CLIENT_STATUS_CODES = frozenset({400, 404, 422})


class EmbeddingError(Exception):
    """Base typed, sanitized exception for embedding operations."""

    def __init__(
        self,
        error_code: str,
        detail_safe: str,
        *,
        retryable: bool = False,
    ) -> None:
        super().__init__(detail_safe)
        self.error_code = error_code
        self.detail_safe = detail_safe[:500]
        self.retryable = retryable


class EmbeddingUnavailableError(EmbeddingError):
    """Raised when embeddings cannot be generated due to policy or configuration."""


@dataclass(frozen=True)
class EmbeddingResult:
    """Validated, L2-normalized embedding batch paired with model metadata."""

    vectors: list[list[float]]
    provider: str
    model: str
    dimension: int


def validate_and_normalize_vector(raw_values: Sequence[Any], expected_dim: int) -> list[float]:
    """
    Validate exact dimensionality, finite numeric entries, and non-zero norm,
    then return an L2-normalized list of Python floats.
    """
    if expected_dim <= 0:
        raise EmbeddingError("EMBEDDING_INVALID_VECTOR", "Expected embedding dimension must be positive.")

    if len(raw_values) != expected_dim:
        raise EmbeddingError(
            "EMBEDDING_DIMENSION_MISMATCH",
            f"Expected {expected_dim}-dimensional embedding, received {len(raw_values)}.",
        )

    floats: list[float] = []
    sum_sq = 0.0
    for val in raw_values:
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise EmbeddingError(
                "EMBEDDING_INVALID_VECTOR",
                "Embedding vector contains a non-numeric value.",
            )
        fval = float(val)
        if not math.isfinite(fval):
            raise EmbeddingError(
                "EMBEDDING_INVALID_VECTOR",
                "Embedding vector contains a non-finite value.",
            )
        floats.append(fval)
        sum_sq += fval * fval

    norm = math.sqrt(sum_sq)
    if norm == 0.0 or not math.isfinite(norm):
        raise EmbeddingError(
            "EMBEDDING_ZERO_VECTOR",
            "Embedding vector has zero or invalid L2 norm.",
        )

    return [x / norm for x in floats]


def assert_cloud_embeddings_allowed(
    workspace_or_policy: Any,
    *,
    provider_name: str,
) -> None:
    """
    Hard-block cloud Gemini embedding calls for `local_only` workspaces.
    Never silently falls back to mock embeddings.
    """
    policy = str(getattr(workspace_or_policy, "data_residency_policy", workspace_or_policy)).strip().lower()
    if policy == "local_only" and provider_name == "gemini":
        raise EmbeddingUnavailableError(
            "EMBEDDING_BLOCKED_LOCAL_ONLY",
            "Cloud embeddings are disabled for local-only workspaces.",
            retryable=False,
        )


def _extract_http_status(exc: Exception) -> Optional[int]:
    for attr in ("code", "status_code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
    return None


def _is_transient_error(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    status = _extract_http_status(exc)
    return status in TRANSIENT_HTTP_STATUS_CODES


def _extract_retry_delay_seconds(exc: Exception, *, max_delay_seconds: float = 65.0) -> Optional[float]:
    """Parse provider retry delay hints (e.g. Gemini 429 retryDelay/retry in Ns)."""
    text = str(exc)
    match = re.search(r"(?:retryDelay['\"]?\s*[:=]\s*['\"]?|retry in\s+)(\d+(?:\.\d+)?)s", text, re.IGNORECASE)
    if not match:
        return None
    try:
        delay = float(match.group(1))
    except ValueError:
        return None
    if not math.isfinite(delay) or delay <= 0:
        return None
    return min(delay, max_delay_seconds)


class EmbeddingProvider(ABC):
    """Minimal embedding provider contract."""

    provider_name: str
    model_name: str
    dimension: int

    @abstractmethod
    def embed_documents(self, texts: Sequence[str]) -> EmbeddingResult:
        raise NotImplementedError

    @abstractmethod
    def embed_query(self, text: str) -> EmbeddingResult:
        raise NotImplementedError


class GeminiEmbeddingProvider(EmbeddingProvider):
    """
    Google Gemini embedding adapter using `google-genai`.

    Defaults to verified `gemini-embedding-001` with `output_dimensionality=768`,
    separate `RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY` task types, bounded retries
    for transient 429/5xx errors, and mandatory L2 normalization.
    """

    provider_name = "gemini"

    def __init__(
        self,
        settings: Optional[Settings] = None,
        *,
        client: Any = None,
        batch_size: int = DEFAULT_EMBEDDING_BATCH_SIZE,
        max_retries: int = 2,
        base_backoff_seconds: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if not (1 <= batch_size <= MAX_EMBEDDING_BATCH_SIZE):
            raise ValueError(f"batch_size must be between 1 and {MAX_EMBEDDING_BATCH_SIZE}.")
        cfg = settings or get_settings()
        self.model_name = cfg.embedding_model
        self.dimension = cfg.embedding_dimension
        self.doc_task_type = cfg.embedding_doc_task_type
        self.query_task_type = cfg.embedding_query_task_type
        self.batch_size = batch_size
        self.max_retries = max(0, max_retries)
        self.base_backoff_seconds = max(0.0, base_backoff_seconds)
        self._sleep = sleep_fn
        self._api_key = cfg.gemini_api_key
        self._timeout_ms = int(cfg.gemini_timeout_seconds * 1000)
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._api_key:
            raise EmbeddingUnavailableError(
                "EMBEDDING_NOT_CONFIGURED",
                "GEMINI_API_KEY must be configured to use Gemini embeddings.",
                retryable=False,
            )
        from google import genai
        from google.genai import types

        self._client = genai.Client(
            api_key=self._api_key,
            http_options=types.HttpOptions(timeout=self._timeout_ms),
        )
        return self._client

    def _embed_batch(self, batch: list[str], *, task_type: str) -> list[list[float]]:
        from google.genai import types

        client = self._get_client()
        config = types.EmbedContentConfig(
            task_type=task_type,
            output_dimensionality=self.dimension,
        )

        last_exc: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            try:
                response = client.models.embed_content(
                    model=self.model_name,
                    contents=batch,
                    config=config,
                )
                break
            except Exception as exc:
                last_exc = exc
                status = _extract_http_status(exc)
                if status in PERMANENT_AUTH_STATUS_CODES:
                    raise EmbeddingUnavailableError(
                        "EMBEDDING_AUTH_ERROR",
                        "Gemini embedding authentication failed. Verify API credentials.",
                        retryable=False,
                    ) from exc
                if status in PERMANENT_CLIENT_STATUS_CODES:
                    raise EmbeddingError(
                        "EMBEDDING_REQUEST_INVALID",
                        "Gemini embedding request was rejected as invalid.",
                        retryable=False,
                    ) from exc
                if _is_transient_error(exc) and attempt < self.max_retries:
                    delay = self.base_backoff_seconds * (2 ** attempt)
                    hinted = _extract_retry_delay_seconds(exc) if status == 429 else None
                    self._sleep(max(delay, hinted) if hinted is not None else delay)
                    continue
                if _is_transient_error(exc):
                    raise EmbeddingError(
                        "EMBEDDING_TRANSIENT_FAILURE",
                        "Gemini embedding service is temporarily unavailable. Please retry.",
                        retryable=True,
                    ) from exc
                raise EmbeddingError(
                    "EMBEDDING_API_ERROR",
                    "Gemini embedding request failed.",
                    retryable=False,
                ) from exc
        else:
            raise EmbeddingError(
                "EMBEDDING_TRANSIENT_FAILURE",
                "Gemini embedding service is temporarily unavailable. Please retry.",
                retryable=True,
            ) from last_exc

        embeddings = getattr(response, "embeddings", None)
        if not embeddings or len(embeddings) != len(batch):
            received = len(embeddings) if embeddings is not None else 0
            raise EmbeddingError(
                "EMBEDDING_INVALID_RESPONSE",
                f"Expected {len(batch)} embeddings from Gemini, received {received}.",
                retryable=False,
            )

        return [
            validate_and_normalize_vector(emb.values, self.dimension)
            for emb in embeddings
        ]

    def _embed_all(self, texts: Sequence[str], *, task_type: str) -> EmbeddingResult:
        if not texts:
            return EmbeddingResult(
                vectors=[],
                provider=self.provider_name,
                model=self.model_name,
                dimension=self.dimension,
            )

        items = list(texts)
        vectors: list[list[float]] = []
        for offset in range(0, len(items), self.batch_size):
            batch = items[offset : offset + self.batch_size]
            vectors.extend(self._embed_batch(batch, task_type=task_type))

        return EmbeddingResult(
            vectors=vectors,
            provider=self.provider_name,
            model=self.model_name,
            dimension=self.dimension,
        )

    def embed_documents(self, texts: Sequence[str]) -> EmbeddingResult:
        return self._embed_all(texts, task_type=self.doc_task_type)

    def embed_query(self, text: str) -> EmbeddingResult:
        if not (text or "").strip():
            raise EmbeddingError("EMBEDDING_EMPTY_QUERY", "Search query cannot be empty.")
        return self._embed_all([text], task_type=self.query_task_type)


class MockEmbeddingProvider(EmbeddingProvider):
    """
    Deterministic hash-based embedding provider strictly for offline tests/dev.
    Never represents proof of live Gemini availability.
    """

    provider_name = "mock"

    def __init__(
        self,
        *,
        model_name: str = "mock-embedding-v1",
        dimension: int = 768,
    ) -> None:
        if dimension <= 0:
            raise ValueError("dimension must be positive.")
        self.model_name = model_name
        self.dimension = dimension

    def _hash_vector(self, text: str, *, salt: str) -> list[float]:
        # Produce deterministic signed components from SHA-256 counter expansion.
        raw: list[float] = []
        counter = 0
        seed = f"{salt}:{text}".encode("utf-8")
        while len(raw) < self.dimension:
            digest = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
            for idx in range(0, len(digest), 2):
                if len(raw) >= self.dimension:
                    break
                uint16 = int.from_bytes(digest[idx : idx + 2], "big")
                raw.append((uint16 / 32767.5) - 1.0)
            counter += 1
        return validate_and_normalize_vector(raw, self.dimension)

    def embed_documents(self, texts: Sequence[str]) -> EmbeddingResult:
        vectors = [self._hash_vector(t, salt="doc") for t in texts]
        return EmbeddingResult(
            vectors=vectors,
            provider=self.provider_name,
            model=self.model_name,
            dimension=self.dimension,
        )

    def embed_query(self, text: str) -> EmbeddingResult:
        if not (text or "").strip():
            raise EmbeddingError("EMBEDDING_EMPTY_QUERY", "Search query cannot be empty.")
        return EmbeddingResult(
            vectors=[self._hash_vector(text, salt="query")],
            provider=self.provider_name,
            model=self.model_name,
            dimension=self.dimension,
        )


def create_embedding_provider(settings: Optional[Settings] = None) -> EmbeddingProvider:
    """Create the configured embedding provider without silent cloud-to-mock fallback."""
    cfg = settings or get_settings()
    if cfg.embedding_provider == "gemini":
        return GeminiEmbeddingProvider(cfg)
    return MockEmbeddingProvider(dimension=cfg.embedding_dimension)
