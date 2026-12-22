"""
OpsPilot – Step 1 Tests: Application Startup, Configuration, and Health
=========================================================================
Tests verified in this module:
  - Application creates without errors
  - OpenAPI schema is generated and accessible
  - Pydantic Settings validate required fields correctly
  - DATABASE_URL scheme coercion works
  - JWT_ALGORITHM is enforced as HS256 only
  - LOG_LEVEL validation rejects invalid values
  - Production mode enforces minimum JWT secret strength
  - Missing required fields raise ValidationError at startup
  - GET /health returns HTTP 200 with correct payload
  - GET /health/live returns HTTP 200 with 'alive' status
  - GET /health/ready returns HTTP 503 with dependency statuses in Step 1
  - CORS headers are present for allowed origins
  - Unknown routes return HTTP 404 (not 500)
  - App metadata (title, version) is correct in OpenAPI schema

Security tests:
  - Weak JWT secrets rejected in production mode
  - Non-HS256 algorithms rejected unconditionally
  - Invalid database schemes rejected unconditionally
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.main import app
from app.schemas.common import DependencyStatus

# ─────────────────────────────────────────────────────────────────────────────
# Test: Application Startup
# ─────────────────────────────────────────────────────────────────────────────


class TestApplicationStartup:
    """The FastAPI application object initializes without errors."""

    def test_app_object_is_created(self) -> None:
        """Module-level app object exists and is a FastAPI instance."""
        from fastapi import FastAPI

        assert isinstance(app, FastAPI)

    def test_app_title_matches_config(self) -> None:
        """App title comes from APP_NAME setting."""
        assert app.title == "OpsPilot"

    def test_app_version_is_set(self) -> None:
        """App version is set and is a non-empty string."""
        assert app.version
        assert isinstance(app.version, str)

    def test_openapi_schema_accessible(self) -> None:
        """GET /api/v1/openapi.json returns HTTP 200 with valid JSON schema."""
        with TestClient(app) as client:
            response = client.get("/api/v1/openapi.json")
        assert response.status_code == 200
        schema = response.json()
        assert schema["info"]["title"] == "OpsPilot"
        assert schema["info"]["version"] == "0.1.0"

    def test_swagger_ui_accessible(self) -> None:
        """GET /api/v1/docs returns HTTP 200 (Swagger UI)."""
        with TestClient(app) as client:
            response = client.get("/api/v1/docs")
        assert response.status_code == 200

    def test_redoc_accessible(self) -> None:
        """GET /api/v1/redoc returns HTTP 200 (ReDoc UI)."""
        with TestClient(app) as client:
            response = client.get("/api/v1/redoc")
        assert response.status_code == 200


# ─────────────────────────────────────────────────────────────────────────────
# Test: Pydantic Settings Validation
# ─────────────────────────────────────────────────────────────────────────────


class TestSettingsValidation:
    """Settings are loaded, coerced, and validated correctly."""

    def test_settings_load_from_environment(self) -> None:
        """get_settings() returns a valid Settings instance with env vars from conftest."""
        settings = get_settings()
        assert settings.APP_NAME == "OpsPilot"
        assert settings.APP_ENV == "development"
        assert settings.JWT_ALGORITHM == "HS256"
        assert settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES == 15
        assert settings.API_V1_PREFIX == "/api/v1"

    def test_database_url_plain_postgresql_coerced(self) -> None:
        """postgresql:// is automatically upgraded to postgresql+asyncpg://."""
        settings = Settings(
            DATABASE_URL="postgresql://user:pass@localhost:5432/db",
            JWT_SECRET_KEY="a" * 32,
        )
        assert settings.DATABASE_URL.startswith("postgresql+asyncpg://")
        assert "user:pass@localhost:5432/db" in settings.DATABASE_URL

    def test_database_url_asyncpg_accepted_as_is(self) -> None:
        """postgresql+asyncpg:// URLs are accepted without modification."""
        url = "postgresql+asyncpg://user:pass@localhost:5432/db"
        settings = Settings(DATABASE_URL=url, JWT_SECRET_KEY="a" * 32)
        assert url == settings.DATABASE_URL

    def test_database_url_mysql_rejected(self) -> None:
        """Non-PostgreSQL DATABASE_URL raises ValidationError."""
        with pytest.raises(ValidationError, match="DATABASE_URL"):
            Settings(
                DATABASE_URL="mysql://user:pass@localhost:3306/db",
                JWT_SECRET_KEY="a" * 32,
            )

    def test_database_url_sqlite_rejected(self) -> None:
        """SQLite DATABASE_URL is rejected (async PostgreSQL only)."""
        with pytest.raises(ValidationError, match="DATABASE_URL"):
            Settings(
                DATABASE_URL="sqlite:///./test.db",
                JWT_SECRET_KEY="a" * 32,
            )

    def test_jwt_algorithm_rs256_rejected(self) -> None:
        """RS256 JWT_ALGORITHM is rejected per ADR-010 (HS256 only in Phase 01)."""
        with pytest.raises(ValidationError, match="HS256"):
            Settings(
                DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/db",
                JWT_SECRET_KEY="a" * 32,
                JWT_ALGORITHM="RS256",
            )

    def test_jwt_algorithm_es256_rejected(self) -> None:
        """ES256 JWT_ALGORITHM is rejected per ADR-010."""
        with pytest.raises(ValidationError, match="HS256"):
            Settings(
                DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/db",
                JWT_SECRET_KEY="a" * 32,
                JWT_ALGORITHM="ES256",
            )

    def test_log_level_case_insensitive(self) -> None:
        """LOG_LEVEL is normalised to uppercase."""
        settings = Settings(
            DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/db",
            JWT_SECRET_KEY="a" * 32,
            LOG_LEVEL="debug",
        )
        assert settings.LOG_LEVEL == "DEBUG"

    def test_invalid_log_level_rejected(self) -> None:
        """Unrecognised LOG_LEVEL values are rejected."""
        with pytest.raises(ValidationError, match="LOG_LEVEL"):
            Settings(
                DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/db",
                JWT_SECRET_KEY="a" * 32,
                LOG_LEVEL="VERBOSE",
            )

    def test_production_weak_jwt_secret_rejected(self) -> None:
        """Short JWT secrets (< 32 chars) are rejected in production mode."""
        with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
            Settings(
                DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/db",
                JWT_SECRET_KEY="too-short",
                APP_ENV="production",
            )

    def test_production_strong_jwt_secret_accepted(self) -> None:
        """32-character JWT secrets pass the production validation guard."""
        settings = Settings(
            DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/db",
            JWT_SECRET_KEY="a" * 32,
            APP_ENV="production",
        )
        assert settings.APP_ENV == "production"
        assert settings.is_production is True

    def test_missing_database_url_raises(self) -> None:
        """DATABASE_URL is required; omitting it raises ValidationError."""
        env_backup = os.environ.pop("DATABASE_URL", None)
        try:
            with pytest.raises(ValidationError):
                # No DATABASE_URL in kwargs or env → must raise
                Settings(JWT_SECRET_KEY="a" * 32)
        finally:
            if env_backup is not None:
                os.environ["DATABASE_URL"] = env_backup

    def test_missing_jwt_secret_raises(self) -> None:
        """JWT_SECRET_KEY is required; omitting it raises ValidationError."""
        env_backup = os.environ.pop("JWT_SECRET_KEY", None)
        try:
            with pytest.raises(ValidationError):
                Settings(DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/db")
        finally:
            if env_backup is not None:
                os.environ["JWT_SECRET_KEY"] = env_backup

    def test_sync_database_url_property(self) -> None:
        """sync_database_url replaces asyncpg scheme with plain postgresql://."""
        settings = Settings(
            DATABASE_URL="postgresql+asyncpg://user:pass@localhost:5432/db",
            JWT_SECRET_KEY="a" * 32,
        )
        assert settings.sync_database_url.startswith("postgresql://")
        assert "asyncpg" not in settings.sync_database_url

    def test_is_development_property(self) -> None:
        """is_development returns True in development environment."""
        settings = Settings(
            DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/db",
            JWT_SECRET_KEY="a" * 32,
            APP_ENV="development",
        )
        assert settings.is_development is True
        assert settings.is_production is False

    def test_settings_cache_cleared_between_tests(self) -> None:
        """get_settings() cache is cleared between tests via conftest fixture."""
        s1 = get_settings()
        get_settings.cache_clear()
        s2 = get_settings()
        # Both instances should have identical values (same env)
        assert s1.APP_NAME == s2.APP_NAME


# ─────────────────────────────────────────────────────────────────────────────
# Test: Health Endpoints
# ─────────────────────────────────────────────────────────────────────────────


class TestHealthEndpoints:
    """Health check endpoints return correct HTTP status codes and payloads."""

    def test_health_returns_200(self) -> None:
        """GET /health returns HTTP 200."""
        with TestClient(app) as client:
            response = client.get("/health")
        assert response.status_code == 200

    def test_health_response_shape(self) -> None:
        """GET /health response contains all required fields."""
        with TestClient(app) as client:
            response = client.get("/health")
        body = response.json()
        assert body["status"] == "ok"
        assert body["app"] == "OpsPilot"
        assert "version" in body
        assert "environment" in body
        assert "timestamp" in body

    def test_liveness_returns_200(self) -> None:
        """GET /health/live returns HTTP 200."""
        with TestClient(app) as client:
            response = client.get("/health/live")
        assert response.status_code == 200

    def test_liveness_status_is_alive(self) -> None:
        """GET /health/live response status field is 'alive'."""
        with TestClient(app) as client:
            response = client.get("/health/live")
        assert response.json()["status"] == "alive"

    def test_readiness_returns_503_when_dependencies_unavailable(self) -> None:
        """GET /health/ready returns HTTP 503 when PostgreSQL or Redis is unavailable."""
        pg_down = AsyncMock(
            return_value=DependencyStatus(
                name="postgresql",
                status="unavailable",
                detail="PostgreSQL database is unreachable.",
            )
        )
        redis_ok = AsyncMock(return_value=DependencyStatus(name="redis", status="ok"))
        with (
            patch("app.main.check_postgresql_health", pg_down),
            patch("app.main.check_redis_health", redis_ok),
            TestClient(app) as client,
        ):
            response = client.get("/health/ready")
        assert response.status_code == 503
        body = response.json()
        assert body["ready"] is False
        assert body["status"] == "not_ready"

    def test_readiness_returns_200_when_all_dependencies_healthy(self) -> None:
        """GET /health/ready returns HTTP 200 when both PostgreSQL and Redis report ok."""
        pg_ok = AsyncMock(return_value=DependencyStatus(name="postgresql", status="ok"))
        redis_ok = AsyncMock(return_value=DependencyStatus(name="redis", status="ok"))
        with (
            patch("app.main.check_postgresql_health", pg_ok),
            patch("app.main.check_redis_health", redis_ok),
            TestClient(app) as client,
        ):
            response = client.get("/health/ready")
        assert response.status_code == 200
        body = response.json()
        assert body["ready"] is True
        assert body["status"] == "ok"
        assert {d["name"] for d in body["dependencies"]} == {"postgresql", "redis"}

    def test_readiness_response_has_dependencies_list(self) -> None:
        """GET /health/ready response includes a 'dependencies' list."""
        pg_ok = AsyncMock(return_value=DependencyStatus(name="postgresql", status="ok"))
        redis_down = AsyncMock(
            return_value=DependencyStatus(
                name="redis", status="unavailable", detail="Redis is unreachable."
            )
        )
        with (
            patch("app.main.check_postgresql_health", pg_ok),
            patch("app.main.check_redis_health", redis_down),
            TestClient(app) as client,
        ):
            response = client.get("/health/ready")
        assert response.status_code == 503
        body = response.json()
        assert "dependencies" in body
        assert isinstance(body["dependencies"], list)
        dep_names = {d["name"] for d in body["dependencies"]}
        assert "postgresql" in dep_names
        assert "redis" in dep_names

    def test_readiness_reports_postgresql_status(self) -> None:
        """GET /health/ready dependency list includes postgresql status."""
        pg_ok = AsyncMock(return_value=DependencyStatus(name="postgresql", status="ok"))
        redis_ok = AsyncMock(return_value=DependencyStatus(name="redis", status="ok"))
        with (
            patch("app.main.check_postgresql_health", pg_ok),
            patch("app.main.check_redis_health", redis_ok),
            TestClient(app) as client,
        ):
            response = client.get("/health/ready")
        dep_names = {d["name"] for d in response.json()["dependencies"]}
        assert "postgresql" in dep_names

    def test_readiness_reports_redis_status(self) -> None:
        """GET /health/ready dependency list includes redis status."""
        pg_ok = AsyncMock(return_value=DependencyStatus(name="postgresql", status="ok"))
        redis_ok = AsyncMock(return_value=DependencyStatus(name="redis", status="ok"))
        with (
            patch("app.main.check_postgresql_health", pg_ok),
            patch("app.main.check_redis_health", redis_ok),
            TestClient(app) as client,
        ):
            response = client.get("/health/ready")
        dep_names = {d["name"] for d in response.json()["dependencies"]}
        assert "redis" in dep_names

    def test_health_endpoints_return_json(self) -> None:
        """All health endpoints return application/json content type."""
        pg_ok = AsyncMock(return_value=DependencyStatus(name="postgresql", status="ok"))
        redis_ok = AsyncMock(return_value=DependencyStatus(name="redis", status="ok"))
        with (
            patch("app.main.check_postgresql_health", pg_ok),
            patch("app.main.check_redis_health", redis_ok),
            TestClient(app) as client,
        ):
            for path in ["/health", "/health/live", "/health/ready"]:
                response = client.get(path)
                assert (
                    "application/json" in response.headers["content-type"]
                ), f"{path} did not return JSON"

    def test_cors_headers_for_allowed_origin(self) -> None:
        """CORS Access-Control-Allow-Origin header is set for allowed origins."""
        with TestClient(app) as client:
            response = client.get(
                "/health",
                headers={"Origin": "http://localhost:5173"},
            )
        assert response.status_code == 200
        assert "access-control-allow-origin" in response.headers

    def test_cors_not_set_for_disallowed_origin(self) -> None:
        """CORS origin header is not echoed for disallowed origins."""
        with TestClient(app) as client:
            response = client.get(
                "/health",
                headers={"Origin": "http://evil.example.com"},
            )
        # Request succeeds (health is public) but CORS origin is not echoed
        assert response.status_code == 200
        assert response.headers.get("access-control-allow-origin") != "http://evil.example.com"


# ─────────────────────────────────────────────────────────────────────────────
# Test: Routing
# ─────────────────────────────────────────────────────────────────────────────


class TestRouting:
    """API routing behaves correctly for valid and invalid paths."""

    def test_nonexistent_route_returns_404(self) -> None:
        """Unknown routes return HTTP 404, not HTTP 500."""
        with TestClient(app) as client:
            response = client.get("/api/v1/does-not-exist")
        assert response.status_code == 404

    def test_root_path_returns_404(self) -> None:
        """GET / returns HTTP 404 (no root route is defined)."""
        with TestClient(app) as client:
            response = client.get("/")
        assert response.status_code == 404

    def test_health_routes_are_at_root_not_under_api_v1(self) -> None:
        """Health routes are mounted at root (/health), not under /api/v1/."""
        with TestClient(app) as client:
            # Correct path
            assert client.get("/health").status_code == 200
            # Wrong path – should NOT exist
            assert client.get("/api/v1/health").status_code == 404
