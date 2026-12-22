"""
OpsPilot – Base Async Repository
=================================
Lightweight base helper holding the request-scoped ``AsyncSession``.
Repositories encapsulate SQLAlchemy query construction without owning
cross-entity business logic or transaction boundaries.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession


class BaseRepository:
    """Base class for async SQLAlchemy 2.x repositories."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
