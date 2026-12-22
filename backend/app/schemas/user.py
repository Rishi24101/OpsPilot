"""
OpsPilot – Safe User & Organization Public Response Schemas
==========================================================
Serializes Organization and User entities for API responses.
``password_hash`` is strictly omitted and never returned to clients.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.user import UserRole


class OrganizationResponse(BaseModel):
    """Safe public representation of a tenant organization."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    created_at: datetime
    updated_at: datetime


class UserResponse(BaseModel):
    """Safe public profile of an authenticated user (never includes password_hash)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    organization_id: UUID
    full_name: str
    email: str
    role: UserRole
    is_active: bool
    created_at: datetime
    updated_at: datetime = Field(..., description="UTC timestamp of last profile update.")
