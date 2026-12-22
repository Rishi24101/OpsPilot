"""
OpsPilot – Authentication Dependencies
=======================================
FastAPI dependencies that validate Bearer JWTs, bind PostgreSQL transaction-local
tenant context (``app.current_org_id``), and resolve the active ``User``.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthenticationError
from app.core.security import AccessTokenClaims, decode_access_token
from app.db.session import get_db
from app.models.user import User
from app.services.auth import AuthService

# auto_error=False so missing headers raise our unified AuthenticationError (RFC 7807)
_bearer_scheme = HTTPBearer(auto_error=False)


async def get_token_claims(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
) -> AccessTokenClaims:
    """Extract and cryptographically verify the HS256 Bearer JWT."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError("Authentication credentials were not provided.")
    return decode_access_token(credentials.credentials)


async def get_current_user(
    claims: Annotated[AccessTokenClaims, Depends(get_token_claims)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    """
    Resolve the authenticated active user within an RLS-scoped transaction.

    Rejects expired/invalid tokens, cross-org mismatches, deleted users, and
    deactivated accounts (``is_active=False``).
    """
    service = AuthService(session)
    return await service.get_authenticated_user(claims)


CurrentUser = Annotated[User, Depends(get_current_user)]
DbSession = Annotated[AsyncSession, Depends(get_db)]
