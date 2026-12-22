"""
OpsPilot – Organization Repository
=================================
Data-access queries for ``Organization`` entities.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import Organization
from app.repositories.base import BaseRepository


class OrganizationRepository(BaseRepository):
    """Async repository for tenant organization persistence."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)

    async def create(self, *, organization_id: UUID | None = None, name: str) -> Organization:
        """Persist a new Organization instance and flush to obtain DB-generated fields."""
        org = Organization(name=name)
        if organization_id is not None:
            org.id = organization_id
        self.session.add(org)
        await self.session.flush()
        await self.session.refresh(org)
        return org

    async def get_by_id(self, organization_id: UUID) -> Organization | None:
        """Fetch an organization by primary key (subject to active RLS policies)."""
        stmt = select(Organization).where(Organization.id == organization_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
