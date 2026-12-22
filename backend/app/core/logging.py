import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any


# Explicit allowlist of non-sensitive structured metadata keys permitted in logs.
# Arbitrary `extra` keys are intentionally dropped so credentials, user messages,
# document contents, emails, tokens, and PII can never be serialized accidentally.
ALLOWED_LOG_FIELDS: frozenset[str] = frozenset(
    {
        "app_env",
        "llm_provider",
        "llm_model",
        "session_id",
        "request_id",
        "workspace_id",
        "user_id",
        "action",
        "resource_type",
        "resource_id",
        "role",
        "error_type",
        "status_code",
        "duration_ms",
        "method",
        "path",
        "event",
        "ocr_engine",
        "error_code",
    }
)


class JsonFormatter(logging.Formatter):
    """Compact structured JSON log formatter restricted to allowlisted metadata."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        for field in ALLOWED_LOG_FIELDS:
            if field in record.__dict__:
                payload[field] = record.__dict__[field]

        if record.exc_info and record.exc_info[0] is not None:
            payload["exception_type"] = record.exc_info[0].__name__

        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Configure root logger once for structured JSON output to stdout."""
    root_logger = logging.getLogger()
    resolved_level = getattr(logging, level.upper(), logging.INFO)
    root_logger.setLevel(resolved_level)

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    root_logger.handlers.clear()
    root_logger.addHandler(handler)
