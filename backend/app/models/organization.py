"""
OpsPilot – Organization ORM Model
==================================
Represents a tenant organization in OpsPilot's multi-tenant architecture.

Multi-Tenant Preparation
------------------------
- ``organizations.id`` is the root tenant identifier referenced by all
  tenant-owned entities (starting with ``users`` in Step 3, and expanding to
  ``services``, ``incidents``, ``investigation_runs``, ``remediation_plans``,
  and ``audit_logs`` in later phases).
- PostgreSQL Row-Level Security (RLS) policies and restricted non-bypass DB
  roles are not active yet in Step 3; they will be applied via Alembic
  migrations in Step 4+.
- Future Phase 00 profile fields (``slug``, ``plan_tier``, ``settings``) are
  intentionally deferred until tenant administration features are introduced.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, Index, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.db.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.user import User


class Organization(Base, TimestampMixin):
    """Tenant organization owning users and future operational resources."""

    __tablename__ = "organizations"
    __table_args__ = (
        CheckConstraint(
            "char_length(btrim(name)) > 0",
            name="name_not_blank",
        ),
        Index("ix_organizations_name", "name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    # Intentional safety choice: do NOT cascade deletes from Organization to User
    # so removing an organization cannot silently wipe out user accounts or audit
    # ownership. PostgreSQL ON DELETE RESTRICT enforces explicit user cleanup.
    users: Mapped[list[User]] = relationship(
        "User",
        back_populates="organization",
        cascade="save-update, merge",
        passive_deletes=True,
    )

    @validates("name")
    def _validate_name(self, _key: str, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Organization name must not be blank.")
        return cleaned

    def __repr__(self) -> str:
        return f"Organization(id={self.id!r}, name={self.name!r})"
