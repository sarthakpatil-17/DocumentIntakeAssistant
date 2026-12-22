from collections import deque
import logging
import threading
import time
from typing import Optional

from app.core.config import get_settings


logger = logging.getLogger(__name__)

_WINDOW_SECONDS = 60
_MAX_IN_MEMORY_KEYS = 10_000


class AuthRateLimiter:
    """
    Fixed-window rate limiter for sensitive auth endpoints.

    Uses atomic Redis INCR/EXPIRE when REDIS_URL is configured and reachable;
    falls back safely to a bounded thread-safe in-memory window otherwise.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._memory_buckets: dict[str, deque[float]] = {}
        self._redis_url: Optional[str] = None
        self._redis_client = None

    def _get_redis_client(self, redis_url: str):
        if not redis_url:
            return None
        with self._lock:
            if self._redis_client is None or self._redis_url != redis_url:
                if self._redis_client is not None:
                    try:
                        self._redis_client.close()
                    except Exception:
                        pass
                import redis as redis_lib

                self._redis_url = redis_url
                self._redis_client = redis_lib.from_url(
                    redis_url,
                    socket_connect_timeout=1,
                    socket_timeout=1,
                )
            return self._redis_client

    def _check_memory(self, key: str, *, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            if len(self._memory_buckets) > _MAX_IN_MEMORY_KEYS:
                # Evict expired keys first, then oldest entry if still full.
                expired = [k for k, q in self._memory_buckets.items() if not q or q[-1] <= cutoff]
                for k in expired:
                    self._memory_buckets.pop(k, None)
                if len(self._memory_buckets) > _MAX_IN_MEMORY_KEYS:
                    oldest_key = next(iter(self._memory_buckets))
                    self._memory_buckets.pop(oldest_key, None)

            bucket = self._memory_buckets.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= limit:
                retry_after = max(1, int(window_seconds - (now - bucket[0])) + 1)
                return False, retry_after

            bucket.append(now)
            return True, 0

    def check(self, scope: str, identifier: str, *, limit: int, window_seconds: int = _WINDOW_SECONDS) -> tuple[bool, int]:
        settings = get_settings()
        if not settings.auth_rate_limit_enabled:
            return True, 0

        safe_id = (identifier or "unknown")[:128]
        redis_key = f"documind:rl:{scope}:{safe_id}"

        if settings.redis_url:
            try:
                client = self._get_redis_client(settings.redis_url)
                if client is not None:
                    pipe = client.pipeline()
                    pipe.incr(redis_key)
                    pipe.ttl(redis_key)
                    count, ttl = pipe.execute()
                    if ttl is None or int(ttl) < 0:
                        client.expire(redis_key, window_seconds)
                        ttl = window_seconds
                    if int(count) > limit:
                        return False, max(1, int(ttl))
                    return True, 0
            except Exception as exc:
                logger.warning(
                    "Rate limiter Redis backend unavailable; using in-memory fallback",
                    extra={"error_type": type(exc).__name__, "event": "rate_limit.redis_fallback"},
                )

        return self._check_memory(redis_key, limit=limit, window_seconds=window_seconds)

    def reset(self) -> None:
        """Clear in-memory buckets (useful in tests)."""
        with self._lock:
            self._memory_buckets.clear()

    def close(self) -> None:
        with self._lock:
            if self._redis_client is not None:
                try:
                    self._redis_client.close()
                except Exception:
                    pass
                self._redis_client = None
                self._redis_url = None


auth_rate_limiter = AuthRateLimiter()
