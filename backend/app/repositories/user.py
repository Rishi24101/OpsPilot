"""
OpsPilot – User Repository
=========================
Data-access queries for ``User`` entities.
All queries respect active PostgreSQL Row-Level Security (RLS) policies.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User, UserRole
from app.repositories.base import BaseRepository


class UserRepository(BaseRepository):
    """Async repository for tenant-owned User persistence."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)

    async def create(
        self,
        *,
        organization_id: UUID,
        full_name: str,
        email: str,
        password_hash: str,
        role: UserRole = UserRole.VIEWER,
        is_active: bool = True,
    ) -> User:
        """
        Persist a new User row.

        Defaults strictly to ``UserRole.VIEWER`` (least privilege). Elevated roles
        must be explicitly granted by authorized registration/admin workflows.
        """
        user = User(
            organization_id=organization_id,
            full_name=full_name,
            email=email,
            password_hash=password_hash,
            role=role,
            is_active=is_active,
        )
        self.session.add(user)
        await self.session.flush()
        await self.session.refresh(user)
        return user

    async def get_by_email(self, email: str) -> User | None:
        """Fetch a user by globally unique normalized email."""
        normalized = email.strip().lower()
        stmt = select(User).where(User.email == normalized)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_id(
        self,
        user_id: UUID,
        *,
        organization_id: UUID | None = None,
    ) -> User | None:
        """Fetch a user by ID, optionally scoped by organization_id."""
        stmt = select(User).where(User.id == user_id)
        if organization_id is not None:
            stmt = stmt.where(User.organization_id == organization_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_by_organization(self, organization_id: UUID) -> list[User]:
        """List all users belonging to a tenant organization."""
        stmt = (
            select(User)
            .where(User.organization_id == organization_id)
            .order_by(User.created_at.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
