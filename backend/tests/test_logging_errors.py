"""
OpsPilot – Structured Logging, Secret Redaction & RFC 7807 Error Tests
=======================================================================
Verifies:
  - Log records contain timestamp, level, logger, request_id, correlation_id, message
  - Sensitive fields (passwords, JWTs, secrets, DSNs) are redacted automatically
  - CorrelationIDMiddleware propagates X-Request-ID and X-Correlation-ID headers
  - Production error responses omit internal stack traces and follow RFC 7807
"""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi import APIRouter, FastAPI

from app.core.exceptions import DatabaseError, register_exception_handlers
from app.core.logging import configure_logging, redact_sensitive_data
from app.middleware.correlation import CorrelationIDMiddleware


class TestLoggingAndSecretRedaction:
    """Verify structlog JSON formatting and credential scrubbing."""

    def test_redaction_processor_scrubs_keys_tokens_and_dsns(self) -> None:
        raw_event = {
            "event": "auth attempt",
            "password": "MySecretPassword123!",
            "password_hash": "$argon2id$secret",
            "access_token": "eyJhbGciOi.payload.sig",
            "nested": {
                "jwt_secret_key": "super-secret-key",
                "safe_field": "ok",
            },
            "header_echo": "Bearer eyJhbGciOi.abc123.sig456",
            "dsn_echo": "postgresql+asyncpg://opspilot:super_secret_pw@db:5432/opspilot",
        }
        cleaned = redact_sensitive_data(None, "info", raw_event)

        assert cleaned["password"] == "[REDACTED]"
        assert cleaned["password_hash"] == "[REDACTED]"
        assert cleaned["access_token"] == "[REDACTED]"
        assert cleaned["nested"]["jwt_secret_key"] == "[REDACTED]"
        assert cleaned["nested"]["safe_field"] == "ok"
        assert "eyJhbGciOi.abc123.sig456" not in cleaned["header_echo"]
        assert "super_secret_pw" not in cleaned["dsn_echo"]

    def test_json_logging_outputs_required_structured_fields(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        configure_logging(log_level="INFO", is_development=True, json_logs=True)
        test_app = FastAPI()
        test_app.add_middleware(CorrelationIDMiddleware)

        @test_app.get("/ping")
        async def ping() -> dict[str, str]:
            return {"ok": "true"}

        import asyncio

        async def _call() -> httpx.Response:
            transport = httpx.ASGITransport(app=test_app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.get(
                    "/ping",
                    headers={"X-Request-ID": "req-123", "X-Correlation-ID": "corr-456"},
                )

        res = asyncio.run(_call())
        assert res.headers["X-Request-ID"] == "req-123"
        assert res.headers["X-Correlation-ID"] == "corr-456"

        captured = capsys.readouterr().out.strip().splitlines()
        parsed_logs = [json.loads(line) for line in captured if line.startswith("{")]
        assert any(
            entry.get("request_id") == "req-123"
            and entry.get("correlation_id") == "corr-456"
            and entry.get("level") == "info"
            and "timestamp" in entry
            and "logger" in entry
            and "message" in entry
            for entry in parsed_logs
        )


class TestRFC7807ErrorHandling:
    """Verify consistent Problem Details payloads and production stack-trace hiding."""

    async def test_production_errors_suppress_internal_details(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("APP_ENV", "production")
        from app.core.config import get_settings

        get_settings.cache_clear()

        err_app = FastAPI()
        register_exception_handlers(err_app)
        router = APIRouter()

        @router.get("/db-boom")
        async def db_boom() -> None:
            raise DatabaseError("raw internal postgres detail: secret_host:5432")

        @router.get("/crash")
        async def crash() -> None:
            raise RuntimeError("sensitive internal stack trace info")

        err_app.include_router(router)
        transport = httpx.ASGITransport(app=err_app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r1 = await client.get("/db-boom")
            assert r1.status_code == 500
            b1 = r1.json()
            assert b1["status"] == 500
            assert b1["title"] == "Database Error"
            assert "secret_host" not in b1["detail"]

            r2 = await client.get("/crash")
            assert r2.status_code == 500
            b2 = r2.json()
            assert b2["title"] == "Internal Server Error"
            assert "Traceback" not in b2["detail"]
            assert "sensitive internal" not in b2["detail"]
