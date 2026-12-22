"""
OpsPilot – Common Pydantic Response Schemas
============================================
Shared Pydantic models used across multiple API endpoints.

These schemas define the shape of API responses and error payloads.
They are intentionally kept simple and focused on output serialization;
input validation schemas live in domain-specific schema modules.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

# ── Health Check Schemas ───────────────────────────────────────────────────────


class HealthStatus(BaseModel):
    """Response schema for the basic liveness health check endpoints."""

    status: str = Field(
        ...,
        description="Health status indicator. 'ok' or 'alive' for liveness.",
    )
    app: str = Field(..., description="Application name.")
    version: str = Field(..., description="Application version string.")
    environment: str = Field(
        ..., description="Deployment environment (development/staging/production)."
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(tz=UTC),
        description="UTC timestamp at which the health check was evaluated.",
    )

    model_config = {
        "json_schema_extra": {
            "example": {
                "status": "ok",
                "app": "OpsPilot",
                "version": "0.1.0",
                "environment": "development",
                "timestamp": "2026-11-18T10:00:00Z",
            }
        }
    }


class DependencyStatus(BaseModel):
    """Status report for a single external dependency."""

    name: str = Field(..., description="Dependency name (e.g., 'postgresql', 'redis').")
    status: str = Field(
        ...,
        description=(
            "Dependency status: 'ok' (reachable), 'unavailable' (unreachable), "
            "'not_initialized' (check not yet wired up)."
        ),
    )
    detail: str | None = Field(
        default=None,
        description="Optional human-readable detail or error message.",
    )


class ReadinessStatus(HealthStatus):
    """
    Extended health response for the readiness probe.
    Reports the status of each required external dependency individually.
    """

    dependencies: list[DependencyStatus] = Field(
        default_factory=list,
        description="Per-dependency connectivity status.",
    )
    ready: bool = Field(
        ...,
        description="True only when all required dependencies report 'ok'.",
    )

    model_config = {
        "json_schema_extra": {
            "example": {
                "status": "ok",
                "app": "OpsPilot",
                "version": "0.1.0",
                "environment": "development",
                "timestamp": "2026-11-18T10:00:00Z",
                "dependencies": [
                    {"name": "postgresql", "status": "ok", "detail": None},
                    {"name": "redis", "status": "ok", "detail": None},
                ],
                "ready": True,
            }
        }
    }


# ── RFC 7807 Problem Details ───────────────────────────────────────────────────


class ErrorDetail(BaseModel):
    """
    RFC 7807 Problem Details for HTTP APIs.
    https://www.rfc-editor.org/rfc/rfc7807

    All OpsPilot error responses use this schema for consistency.
    Full exception-to-response wiring is added in Step 10.
    """

    type: str = Field(
        default="about:blank",
        description="URI identifying the problem type. 'about:blank' for generic errors.",
    )
    title: str = Field(
        ...,
        description="Short, human-readable summary of the problem type.",
    )
    status: int = Field(
        ...,
        description="HTTP status code (mirrors the HTTP response status).",
        ge=400,
        le=599,
    )
    detail: str = Field(
        ...,
        description="Human-readable explanation specific to this occurrence.",
    )
    instance: str = Field(
        default="",
        description="URI reference identifying the specific occurrence of the problem.",
    )
    extra: dict[str, Any] | None = Field(
        default=None,
        description="Optional additional context specific to this problem type.",
    )

    model_config = {
        "json_schema_extra": {
            "example": {
                "type": "about:blank",
                "title": "Unauthorized",
                "status": 401,
                "detail": "Invalid or expired JWT token.",
                "instance": "/api/v1/auth/me",
                "extra": None,
            }
        }
    }
