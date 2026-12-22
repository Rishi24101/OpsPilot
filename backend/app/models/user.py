"""
OpsPilot – User ORM Model & Approved RBAC Role Enum
====================================================
Represents an authenticated human operator/user scoped to an ``Organization``.

Security & Multi-Tenant Design
------------------------------
- ``role`` uses the Phase 00-approved four-role RBAC enum (``ADMIN``,
  ``SRE_LEAD``, ``OPERATOR``, ``VIEWER``) backed by PostgreSQL ``user_role``.
- Defaults to ``UserRole.VIEWER`` (least privilege) so no user record can ever
  accidentally default to an elevated role.
- ``password_hash`` stores Argon2id hashes only — never plain-text passwords —
  and is excluded from ``__repr__`` and all future public response schemas.
- Enforces ``UNIQUE (organization_id, id)`` (``uq_users_org_id``) so future
  grandchild tables (incidents, approvals, audit logs) can bind composite
  tenant foreign keys ``(organization_id, user_id)`` per Phase 00 ADR-004.
- PostgreSQL RLS policies are NOT active yet; they belong to Step 4+ migrations.
"""

from __future__ import annotations

import uuid
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Enum,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.db.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.organization import Organization


class UserRole(StrEnum):
    """Phase 00-approved RBAC roles (security-design.md §3)."""

    ADMIN = "ADMIN"
    SRE_LEAD = "SRE_LEAD"
    OPERATOR = "OPERATOR"
    VIEWER = "VIEWER"


class User(Base, TimestampMixin):
    """Tenant-owned user account with globally unique login email."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        # Composite tenant key enabling future child tables to enforce
        # FOREIGN KEY (organization_id, user_id) REFERENCES users(organization_id, id).
        UniqueConstraint("organization_id", "id", name="uq_users_org_id"),
        CheckConstraint(
            "char_length(btrim(full_name)) > 0",
            name="full_name_not_blank",
        ),
        CheckConstraint(
            "char_length(btrim(email)) > 0",
            name="email_not_blank",
        ),
        CheckConstraint(
            "position('@' in email) > 1",
            name="email_has_at",
        ),
        CheckConstraint(
            "char_length(password_hash) > 0",
            name="password_hash_not_empty",
        ),
        Index("ix_users_organization_id", "organization_id"),
        Index("ix_users_org_role", "organization_id", "role"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    full_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    email: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    # Named password_hash per Phase 01 Step 3 specification.
    # Must store Argon2id digests only; never expose in API responses or logs.
    password_hash: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    role: Mapped[UserRole] = mapped_column(
        Enum(
            UserRole,
            name="user_role",
            native_enum=True,
            create_constraint=True,
            validate_strings=True,
        ),
        nullable=False,
        default=UserRole.VIEWER,
        server_default=text("'VIEWER'"),
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )

    organization: Mapped[Organization] = relationship(
        "Organization",
        back_populates="users",
    )

    @validates("full_name")
    def _validate_full_name(self, _key: str, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Full name must not be blank.")
        return cleaned

    @validates("email")
    def _validate_email(self, _key: str, value: str) -> str:
        cleaned = value.strip().lower()
        if not cleaned or "@" not in cleaned:
            raise ValueError("A valid email address is required.")
        return cleaned

    @validates("password_hash")
    def _validate_password_hash(self, _key: str, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("password_hash must not be empty.")
        return value

    def __repr__(self) -> str:
        # Never include password_hash or email PII in repr/logs.
        return (
            f"User(id={self.id!r}, organization_id={self.organization_id!r}, "
            f"role={self.role!r}, is_active={self.is_active!r})"
        )
