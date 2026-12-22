import pytest

from app.core.rate_limit import auth_rate_limiter


@pytest.fixture(autouse=True)
def _reset_auth_rate_limiter():
    """Isolate in-memory rate-limit counters across test functions."""
    auth_rate_limiter.reset()
    yield
    auth_rate_limiter.reset()
