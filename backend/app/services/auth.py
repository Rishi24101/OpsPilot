"""
OpsPilot – Authentication Service
==================================
Coordinates transactional registration, credential login, and JWT user
resolution across ``OrganizationRepository``, ``UserRepository``, and
``app.core.security``.

Security Rules Enforced
-----------------------
- ``register()`` executes inside a single database transaction so partial
  organization-without-admin creation cannot happen.
- The first user of a newly registered organization always receives
  ``UserRole.ADMIN``; subsequent users created within an existing organization
  default strictly to ``UserRole.VIEWER``.
- ``login()`` performs an Argon2id timing defense for unknown emails and
  verifies the password before checking account status.
- All tenant queries bind ``set_tenant_context`` / ``set_auth_lookup_context``
  inside an active transaction so PostgreSQL RLS policies remain strictly
  satisfied.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from uuid import UUID, uuid4

import structlog
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import (
    AuthenticationError,
    ConflictError,
    InactiveUserError,
)
from app.core.security import (
    AccessTokenClaims,
    create_access_token,
    hash_password,
    verify_dummy_password,
    verify_password,
)
from app.db.session import set_auth_lookup_context, set_tenant_context
from app.models.organization import Organization
from app.models.user import User, UserRole
from app.models.user_session import UserSession
from app.repositories.organization import OrganizationRepository
from app.repositories.user import UserRepository
from app.schemas.auth import LoginRequest, RegisterRequest, RegisterResponse, TokenResponse
from app.schemas.user import OrganizationResponse, UserResponse

logger = structlog.get_logger(__name__)
REFRESH_LIFETIME = timedelta(days=7)


class AuthService:
    """Application service handling registration, login, and JWT resolution."""

    def __init__(self, session: AsyncSession, settings: Settings | None = None) -> None:
        self.session = session
        self.settings = settings or get_settings()
        self.org_repo = OrganizationRepository(session)
        self.user_repo = UserRepository(session)

    async def register(self, payload: RegisterRequest) -> RegisterResponse:
        """
        Create a new Organization and its initial ADMIN User atomically.

        Raises ``ConflictError`` if a user with the requested email already exists.
        """
        new_org_id = uuid4()
        password_digest = hash_password(payload.password)

        try:
            async with self.session.begin():
                # Permit pre-insert duplicate check for this single email only.
                await set_auth_lookup_context(self.session, payload.email)
                existing = await self.user_repo.get_by_email(payload.email)
                if existing is not None:
                    raise ConflictError("An account with this email already exists.")

                # Bind transaction-local tenant context before inserting org & admin.
                await set_tenant_context(self.session, new_org_id)
                org: Organization = await self.org_repo.create(
                    organization_id=new_org_id,
                    name=payload.organization_name,
                )
                user: User = await self.user_repo.create(
                    organization_id=org.id,
                    full_name=payload.full_name,
                    email=payload.email,
                    password_hash=password_digest,
                    role=UserRole.ADMIN,
                    is_active=True,
                )
        except IntegrityError as exc:
            logger.warning(
                "Registration failed due to unique constraint conflict",
                org_id=str(new_org_id),
            )
            raise ConflictError("An account with this email already exists.") from exc

        access_token = create_access_token(
            user_id=user.id,
            organization_id=org.id,
            role=user.role,
            settings=self.settings,
        )

        logger.info(
            "Organization and initial admin user registered",
            org_id=str(org.id),
            user_id=str(user.id),
            role=user.role.value,
        )

        return RegisterResponse(
            access_token=access_token,
            token_type="bearer",
            expires_in=self.settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            user=UserResponse.model_validate(user),
            organization=OrganizationResponse.model_validate(org),
        )

    async def create_organization_user(
        self,
        *,
        organization_id: UUID,
        full_name: str,
        email: str,
        plain_password: str,
        role: UserRole = UserRole.VIEWER,
        is_active: bool = True,
    ) -> User:
        """
        Add an additional user to an existing organization (defaulting strictly
        to least-privileged ``UserRole.VIEWER``). Caller must enforce RBAC.
        """
        password_digest = hash_password(plain_password)
        try:
            async with self.session.begin():
                await set_auth_lookup_context(self.session, email)
                if await self.user_repo.get_by_email(email) is not None:
                    raise ConflictError("An account with this email already exists.")
                await set_tenant_context(self.session, organization_id)
                return await self.user_repo.create(
                    organization_id=organization_id,
                    full_name=full_name,
                    email=email,
                    password_hash=password_digest,
                    role=role,
                    is_active=is_active,
                )
        except IntegrityError as exc:
            raise ConflictError("An account with this email already exists.") from exc

    async def login(self, payload: LoginRequest) -> TokenResponse:
        """
        Authenticate user credentials and issue a signed HS256 access token.

        Rejects unknown emails, incorrect passwords, and inactive accounts.
        """
        async with self.session.begin():
            await set_auth_lookup_context(self.session, payload.email)
            user = await self.user_repo.get_by_email(payload.email)

        if user is None:
            verify_dummy_password()
            logger.info("Authentication failed: invalid credentials")
            raise AuthenticationError("Invalid email or password.")

        if not verify_password(payload.password, user.password_hash):
            logger.info("Authentication failed: invalid credentials", user_id=str(user.id))
            raise AuthenticationError("Invalid email or password.")

        if not user.is_active:
            logger.warning(
                "Authentication rejected for inactive user",
                user_id=str(user.id),
                org_id=str(user.organization_id),
            )
            raise InactiveUserError("User account is inactive.")

        now = datetime.now(UTC)
        async with self.session.begin():
            await set_tenant_context(self.session, user.organization_id)
            await self.session.execute(
                delete(UserSession).where(
                    UserSession.organization_id == user.organization_id,
                    UserSession.user_id == user.id,
                    UserSession.expires_at <= now,
                )
            )
            return self._issue_refresh_session(user, now + REFRESH_LIFETIME)

    def _issue_refresh_session(self, user: User, expires_at: datetime) -> TokenResponse:
        refresh_token = f"{user.organization_id}.{token_urlsafe(32)}"
        self.session.add(
            UserSession(
                organization_id=user.organization_id,
                user_id=user.id,
                token_digest=sha256(refresh_token.encode()).hexdigest(),
                expires_at=expires_at,
            )
        )
        return TokenResponse(
            access_token=create_access_token(
                user_id=user.id,
                organization_id=user.organization_id,
                role=user.role,
                settings=self.settings,
            ),
            refresh_token=refresh_token,
            expires_in=self.settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            user=UserResponse.model_validate(user),
        )

    async def refresh(self, refresh_token: str) -> TokenResponse:
        invalid = AuthenticationError("Invalid or expired refresh token.")
        org, separator, secret = refresh_token.partition(".")
        if not separator or len(secret) != 43:
            raise invalid
        try:
            organization_id = UUID(org)
        except ValueError as exc:
            raise invalid from exc

        async with self.session.begin():
            await set_tenant_context(self.session, organization_id)
            # DELETE ... RETURNING consumes the credential atomically across API
            # workers. If issuance fails, the transaction rolls back the deletion.
            result = await self.session.execute(
                delete(UserSession)
                .where(
                    UserSession.organization_id == organization_id,
                    UserSession.token_digest == sha256(refresh_token.encode()).hexdigest(),
                    UserSession.expires_at > datetime.now(UTC),
                )
                .returning(UserSession.user_id, UserSession.expires_at)
            )
            session = result.tuples().one_or_none()
            if session is None:
                raise invalid
            user_id, expires_at = session
            user = await self.user_repo.get_by_id(user_id, organization_id=organization_id)
            if user is None or not user.is_active:
                raise invalid
            return self._issue_refresh_session(user, expires_at)

    async def get_authenticated_user(self, claims: AccessTokenClaims) -> User:
        """
        Resolve and verify the active User matching verified JWT claims,
        enforcing transaction-local tenant context for PostgreSQL RLS.
        """
        async with self.session.begin():
            await set_tenant_context(self.session, claims.org_id)
            user = await self.user_repo.get_by_id(
                claims.sub,
                organization_id=claims.org_id,
            )

        if user is None:
            raise AuthenticationError("User associated with token no longer exists.")
        if not user.is_active:
            raise InactiveUserError("User account is inactive.")
        return user
