"""
OpsPilot – SQLAlchemy 2.x Declarative Base & Shared Mixins
==========================================================
Defines the shared declarative ``Base`` class, PostgreSQL constraint naming
conventions, and reusable column mixins for future ORM models.

No concrete application models (e.g., Organization, User) are defined here;
those are added in Step 3.

PostgreSQL Naming Convention
----------------------------
Providing an explicit ``naming_convention`` on ``MetaData`` guarantees
deterministic constraint and index names across Alembic migrations and avoids
anonymous auto-generated names that are hard to drop or alter later.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime, MetaData, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Standard PostgreSQL constraint naming convention used by Alembic autogenerate.
POSTGRES_NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """
    Base class for all OpsPilot SQLAlchemy 2.x ORM models.

    Uses ``Mapped`` / ``mapped_column`` typed annotations and a shared
    ``MetaData`` configured with deterministic PostgreSQL naming conventions.
    """

    metadata = MetaData(naming_convention=POSTGRES_NAMING_CONVENTION)


class TimestampMixin:
    """
    Reusable UTC timestamp mixin for core domain tables.

    Maps to PostgreSQL ``TIMESTAMPTZ NOT NULL DEFAULT NOW()`` columns.
    Both Python-side defaults (UTC-aware ``datetime``) and server-side
    defaults (``func.now()``) are provided so timestamps stay consistent
    whether rows are inserted through the ORM or raw SQL.
    """

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )
