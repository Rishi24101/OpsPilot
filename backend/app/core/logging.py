"""
OpsPilot – Structured JSON Logging & Secret Redaction
=====================================================
Uses ``structlog`` + Python stdlib ``LoggerFactory`` for structured,
context-aware JSON logging across FastAPI requests and background tasks.

Every emitted log record includes:
  - ``timestamp`` (ISO-8601 UTC)
  - ``level`` (severity)
  - ``logger`` (module logger name)
  - ``message`` (log event message)
  - ``request_id`` / ``correlation_id`` (bound via CorrelationIDMiddleware)

Security
--------
A dedicated redaction processor scrubs sensitive dictionary keys (passwords,
password hashes, JWTs, secrets, API keys, authorization headers) and masks
embedded Bearer tokens or database DSN passwords before log emission.
"""

from __future__ import annotations

import logging
import re
import sys
from typing import Any

import structlog

_REDACTED = "[REDACTED]"

_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "plain_password",
        "password_hash",
        "hashed_password",
        "token",
        "access_token",
        "refresh_token",
        "authorization",
        "cookie",
        "secret",
        "jwt_secret_key",
        "api_key",
        "x_api_key",
        "database_url",
        "test_database_url",
        "migration_database_url",
        "redis_url",
    }
)

_BEARER_RE = re.compile(
    r"(Bearer\s+)[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+", re.IGNORECASE
)
_DSN_PASS_RE = re.compile(r"(://[^:\s]+:)([^@\s]+)(@)")


def _sanitize_value(value: Any, *, key_name: str | None = None) -> Any:
    """Recursively redact sensitive keys and credential patterns."""
    if key_name is not None and key_name.strip().lower() in _SENSITIVE_KEYS:
        return _REDACTED

    if isinstance(value, dict):
        return {k: _sanitize_value(v, key_name=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item) for item in value]
    if isinstance(value, str):
        cleaned = _BEARER_RE.sub(r"\1[REDACTED]", value)
        cleaned = _DSN_PASS_RE.sub(r"\1[REDACTED]\3", cleaned)
        return cleaned
    return value


def redact_sensitive_data(
    _logger: Any,
    _method_name: str,
    event_dict: structlog.types.EventDict,
) -> dict[str, Any]:
    """Structlog processor redacting passwords, JWTs, secrets, and DSN credentials."""
    return {key: _sanitize_value(value, key_name=str(key)) for key, value in event_dict.items()}


def configure_logging(
    log_level: str = "INFO",
    is_development: bool = True,
    *,
    json_logs: bool = True,
) -> None:
    """
    Configure structlog and stdlib root logger.

    Emits structured JSON lines by default across environments so log aggregators
    (Loki/CloudWatch) and tests parse ``timestamp``, ``level``, ``logger``,
    ``request_id``, ``correlation_id``, and ``message`` consistently.
    """
    numeric_level: int = logging.getLevelName(log_level)
    if not isinstance(numeric_level, int):
        numeric_level = logging.INFO

    shared_processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        redact_sensitive_data,
        structlog.processors.EventRenamer("message"),
    ]

    if json_logs or not is_development:
        renderer: structlog.types.Processor = structlog.processors.JSONRenderer()
        processors = shared_processors + [
            structlog.processors.format_exc_info,
            renderer,
        ]
    else:
        processors = shared_processors + [
            structlog.dev.ConsoleRenderer(colors=True),
        ]

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=False,
    )

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=numeric_level,
        force=True,
    )

    if is_development and numeric_level >= logging.INFO:
        logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
        logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
        logging.getLogger("celery").setLevel(logging.WARNING)
