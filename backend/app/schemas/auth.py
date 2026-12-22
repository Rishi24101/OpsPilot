"""
OpsPilot – Authentication Request & Response Schemas
====================================================
Strict Pydantic v2 schemas for registration, login, and access-token issuance.

Security Rules
--------------
- ``RegisterRequest`` sets ``extra="forbid"`` and deliberately omits any ``role``
  field so clients cannot self-assign privileged roles during registration.
- Login and refresh return an access token and a single-use refresh credential.
"""

from __future__ import annotations

import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.user import OrganizationResponse, UserResponse

_EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


def _normalize_and_validate_email(value: str) -> str:
    cleaned = value.strip().lower()
    if not _EMAIL_REGEX.match(cleaned) or len(cleaned) > 255:
        raise ValueError("Please provide a valid email address.")
    return cleaned


class RegisterRequest(BaseModel):
    """
    Public registration payload creating a new organization and its initial ADMIN user.
    Extra fields (e.g., an injected 'role' field) are strictly rejected.
    """

    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(..., min_length=2, max_length=255)
    email: str = Field(..., min_length=5, max_length=255)
    password: str = Field(..., min_length=8, max_length=128)
    organization_name: str = Field(..., min_length=2, max_length=255)

    @field_validator("full_name", "organization_name")
    @classmethod
    def _strip_and_validate_non_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Value must contain at least 2 non-whitespace characters.")
        return cleaned

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        return _normalize_and_validate_email(value)

    @field_validator("password")
    @classmethod
    def _validate_password_strength(cls, value: str) -> str:
        if not any(ch.isalpha() for ch in value) or not any(ch.isdigit() for ch in value):
            raise ValueError(
                "Password must be at least 8 characters and include both letters and digits."
            )
        return value


class LoginRequest(BaseModel):
    """Email + password login credentials."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=5, max_length=255)
    password: str = Field(..., min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        return _normalize_and_validate_email(value)


class AccessTokenResponse(BaseModel):
    """Access token payload and the authenticated user profile."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(..., description="Access token lifetime in seconds.")
    user: UserResponse


class TokenResponse(AccessTokenResponse):
    refresh_token: str


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(max_length=128)


class StreamingTicketRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    incident_id: UUID


class StreamingTicketResponse(BaseModel):
    ticket: str
    expires_in: int


class RegisterResponse(AccessTokenResponse):
    """Registration response containing the created organization and initial ADMIN token."""

    organization: OrganizationResponse
