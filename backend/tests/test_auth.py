"""
OpsPilot – Authentication API Integration Tests
================================================
Verifies registration, login, and ``/api/v1/auth/me`` flows via HTTPX AsyncClient:
  - Transactional organization + initial ADMIN creation on register
  - Rejection of client-supplied role tampering during public registration (422)
  - Duplicate email conflict rejection (409)
  - Argon2id login validation, wrong password rejection (401), unknown email (401)
  - Inactive user rejection on login and on ``/me`` (401)
  - Absence of password_hash and presence of a refresh credential on login
  - Subsequent users added within an organization default to VIEWER
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import httpx
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthenticationError, ExternalServiceError
from app.core.security import create_access_token
from app.db.session import get_db
from app.main import app
from app.models.organization import Organization
from app.models.user import User, UserRole
from app.services.auth import AuthService
from app.services.streaming import consume_streaming_ticket


class _InMemoryTenantStore:
    """Thread/async-safe fake store simulating Postgres tables + RLS context checks."""

    def __init__(self) -> None:
        self.orgs: dict[UUID, Organization] = {}
        self.users: dict[UUID, User] = {}
        self.users_by_email: dict[str, User] = {}


@pytest.fixture
def auth_test_harness() -> Iterator[tuple[_InMemoryTenantStore, AsyncMock]]:
    """Install in-memory repositories and a mock session over FastAPI get_db."""
    store = _InMemoryTenantStore()
    session = AsyncMock(spec=AsyncSession)
    session.in_transaction.return_value = True

    begin_cm = AsyncMock()
    begin_cm.__aenter__.return_value = None
    begin_cm.__aexit__.return_value = False
    session.begin = MagicMock(return_value=begin_cm)

    async def _fake_set_tenant(_sess: AsyncSession, org_id: UUID | str) -> None:
        UUID(str(org_id))

    async def _fake_set_auth_email(_sess: AsyncSession, email: str) -> None:
        assert email and "@" in email

    async def _org_create(
        _self: object, *, organization_id: UUID | None = None, name: str
    ) -> Organization:
        now = datetime.now(tz=UTC)
        org = Organization(id=organization_id or uuid4(), name=name, created_at=now, updated_at=now)
        store.orgs[org.id] = org
        return org

    async def _user_create(
        _self: object,
        *,
        organization_id: UUID,
        full_name: str,
        email: str,
        password_hash: str,
        role: UserRole = UserRole.VIEWER,
        is_active: bool = True,
    ) -> User:
        now = datetime.now(tz=UTC)
        user = User(
            id=uuid4(),
            organization_id=organization_id,
            full_name=full_name,
            email=email,
            password_hash=password_hash,
            role=role,
            is_active=is_active,
            created_at=now,
            updated_at=now,
        )
        store.users[user.id] = user
        store.users_by_email[user.email] = user
        return user

    async def _user_by_email(_self: object, email: str) -> User | None:
        return store.users_by_email.get(email.strip().lower())

    async def _user_by_id(
        _self: object, user_id: UUID, *, organization_id: UUID | None = None
    ) -> User | None:
        user = store.users.get(user_id)
        if user is None:
            return None
        if organization_id is not None and user.organization_id != organization_id:
            return None
        return user

    async def _override_get_db() -> AsyncIterator[AsyncMock]:
        yield session

    app.dependency_overrides[get_db] = _override_get_db
    with (
        patch("app.services.auth.set_tenant_context", _fake_set_tenant),
        patch("app.services.auth.set_auth_lookup_context", _fake_set_auth_email),
        patch("app.repositories.organization.OrganizationRepository.create", _org_create),
        patch("app.repositories.user.UserRepository.create", _user_create),
        patch("app.repositories.user.UserRepository.get_by_email", _user_by_email),
        patch("app.repositories.user.UserRepository.get_by_id", _user_by_id),
    ):
        yield store, session
    app.dependency_overrides.clear()


async def test_refresh_rotates_existing_session(
    auth_test_harness: tuple[_InMemoryTenantStore, AsyncMock],
) -> None:
    store, session = auth_test_harness
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        credentials = {"email": "rotate@example.org", "password": "Rotate12345"}
        registration = await client.post(
            "/api/v1/auth/register",
            json={**credentials, "full_name": "Test Operator", "organization_name": "Test Ops"},
        )
        assert registration.status_code == 201
        login = await client.post("/api/v1/auth/login", json=credentials)
        assert login.status_code == 200
        refresh_token = login.json()["refresh_token"]
        original = session.add.call_args.args[0]
        assert original.token_digest == sha256(refresh_token.encode()).hexdigest()

        result = MagicMock()
        result.tuples.return_value.one_or_none.side_effect = [
            (original.user_id, original.expires_at),
            None,
            (original.user_id, original.expires_at),
        ]
        session.execute.return_value = result
        payload = {"refresh_token": refresh_token}
        rotated = await client.post("/api/v1/auth/refresh", json=payload)
        assert rotated.status_code == 200
        assert rotated.headers["Cache-Control"] == "no-store"
        assert rotated.json()["refresh_token"] != refresh_token
        assert session.add.call_args.args[0].expires_at == original.expires_at
        assert (await client.post("/api/v1/auth/refresh", json=payload)).status_code == 401

        store.users[original.user_id].is_active = False
        assert (await client.post("/api/v1/auth/refresh", json=payload)).status_code == 401
        for invalid in ("invalid", f"not-a-uuid.{('x' * 43)}"):
            rejected = await client.post("/api/v1/auth/refresh", json={"refresh_token": invalid})
            assert rejected.status_code == 401


async def test_streaming_ticket_is_bearer_authenticated_incident_scoped_and_single_use(
    auth_test_harness: tuple[_InMemoryTenantStore, AsyncMock],
) -> None:
    redis = AsyncMock()
    tickets: dict[str, str] = {}

    async def set_ticket(key: str, value: str, *, ex: int) -> None:
        assert ex == 60
        tickets[key] = value

    async def consume_ticket(key: str) -> str | None:
        return tickets.pop(key, None)

    redis.set.side_effect = set_ticket
    redis.getdel.side_effect = consume_ticket
    incident_id = uuid4()
    endpoint = "/api/v1/auth/streaming-ticket"
    payload = {"incident_id": str(incident_id)}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.post(endpoint, json=payload)).status_code == 401
        registration = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "stream@example.org",
                "password": "Streaming123",
                "full_name": "Test Viewer",
                "organization_name": "Test Streams",
            },
        )
        registered = registration.json()
        headers = {"Authorization": f"Bearer {registered['access_token']}"}
        with patch("app.services.streaming.get_redis_client", return_value=redis):
            issued = await client.post(endpoint, json=payload, headers=headers)
            assert issued.status_code == 201
            assert issued.headers["Cache-Control"] == "no-store"
            assert issued.json()["expires_in"] == 60
            ticket = issued.json()["ticket"]
            with pytest.raises(AuthenticationError):
                await consume_streaming_ticket(ticket, uuid4())
            identity = await consume_streaming_ticket(ticket, incident_id)
            assert str(identity.organization_id) == registered["organization"]["id"]
            assert str(identity.user_id) == registered["user"]["id"]
            with pytest.raises(AuthenticationError):
                await consume_streaming_ticket(ticket, incident_id)
            redis.set.side_effect = RedisConnectionError()
            assert (await client.post(endpoint, json=payload, headers=headers)).status_code == 503
            redis.getdel.side_effect = RedisConnectionError()
            with pytest.raises(ExternalServiceError):
                await consume_streaming_ticket(ticket, incident_id)


class TestAuthenticationFlow:
    """End-to-end tests for register, login, and /me security."""

    async def test_register_creates_org_and_admin_atomically(
        self, auth_test_harness: tuple[_InMemoryTenantStore, AsyncMock]
    ) -> None:
        store, _ = auth_test_harness
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "Alice Admin",
                    "email": "Alice@AcmeOps.io",
                    "password": "SecurePassword123",
                    "organization_name": "Acme Ops",
                },
            )

        assert res.status_code == 201
        body = res.json()
        assert body["token_type"] == "bearer"
        assert "access_token" in body
        assert "refresh_token" not in body
        assert body["organization"]["name"] == "Acme Ops"
        assert body["user"]["role"] == "ADMIN"
        assert body["user"]["email"] == "alice@acmeops.io"
        assert "password_hash" not in body["user"]
        assert len(store.orgs) == 1
        assert len(store.users) == 1

    async def test_public_register_rejects_client_supplied_role(
        self, auth_test_harness: tuple[_InMemoryTenantStore, AsyncMock]
    ) -> None:
        store, _ = auth_test_harness
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "Attacker",
                    "email": "attacker@acme.io",
                    "password": "SecurePassword123",
                    "organization_name": "Evil Org",
                    "role": "ADMIN",
                },
            )

        assert res.status_code == 422
        assert len(store.orgs) == 0
        assert len(store.users) == 0

    async def test_duplicate_registration_returns_409(
        self, auth_test_harness: tuple[_InMemoryTenantStore, AsyncMock]
    ) -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first = await client.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "First User",
                    "email": "dup@acme.io",
                    "password": "SecurePassword123",
                    "organization_name": "Acme One",
                },
            )
            assert first.status_code == 201

            second = await client.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "Second User",
                    "email": "DUP@ACME.IO",
                    "password": "SecurePassword123",
                    "organization_name": "Acme Two",
                },
            )
            assert second.status_code == 409
            assert second.json()["title"] == "Conflict"

    async def test_login_success_wrong_password_and_unknown_email(
        self, auth_test_harness: tuple[_InMemoryTenantStore, AsyncMock]
    ) -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "Bob Ops",
                    "email": "bob@acme.io",
                    "password": "SecurePassword123",
                    "organization_name": "Bob Org",
                },
            )

            ok = await client.post(
                "/api/v1/auth/login",
                json={"email": "bob@acme.io", "password": "SecurePassword123"},
            )
            assert ok.status_code == 200
            data = ok.json()
            assert data["token_type"] == "bearer"
            assert data["refresh_token"].startswith(f"{data['user']['organization_id']}.")
            assert "password_hash" not in data["user"]

            wrong_pw = await client.post(
                "/api/v1/auth/login",
                json={"email": "bob@acme.io", "password": "WrongPassword999"},
            )
            assert wrong_pw.status_code == 401

            unknown = await client.post(
                "/api/v1/auth/login",
                json={"email": "nobody@acme.io", "password": "WrongPassword999"},
            )
            assert unknown.status_code == 401

    async def test_inactive_user_rejected_on_login_and_me(
        self, auth_test_harness: tuple[_InMemoryTenantStore, AsyncMock]
    ) -> None:
        store, _ = auth_test_harness
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            reg = await client.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "Deactivated User",
                    "email": "disabled@acme.io",
                    "password": "SecurePassword123",
                    "organization_name": "Disabled Org",
                },
            )
            token = reg.json()["access_token"]
            user_id = UUID(reg.json()["user"]["id"])

            # Deactivate user account
            store.users[user_id].is_active = False

            login_res = await client.post(
                "/api/v1/auth/login",
                json={"email": "disabled@acme.io", "password": "SecurePassword123"},
            )
            assert login_res.status_code == 401

            me_res = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert me_res.status_code == 401

    async def test_me_requires_valid_non_expired_jwt(
        self, auth_test_harness: tuple[_InMemoryTenantStore, AsyncMock]
    ) -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            reg = await client.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "Me User",
                    "email": "me@acme.io",
                    "password": "SecurePassword123",
                    "organization_name": "Me Org",
                },
            )
            reg_body = reg.json()
            token = reg_body["access_token"]

            me_ok = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert me_ok.status_code == 200
            assert me_ok.json()["email"] == "me@acme.io"
            assert "password_hash" not in me_ok.json()

            no_auth = await client.get("/api/v1/auth/me")
            assert no_auth.status_code == 401

            expired_token = create_access_token(
                user_id=UUID(reg_body["user"]["id"]),
                organization_id=UUID(reg_body["user"]["organization_id"]),
                role=UserRole.ADMIN,
                expires_delta=timedelta(seconds=-10),
            )
            expired_res = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {expired_token}"},
            )
            assert expired_res.status_code == 401

    async def test_subsequent_user_creation_defaults_to_viewer(
        self, auth_test_harness: tuple[_InMemoryTenantStore, AsyncMock]
    ) -> None:
        store, session = auth_test_harness
        service = AuthService(session)
        reg = await service.register(
            payload=type(
                "_Payload",
                (),
                {
                    "full_name": "Org Admin",
                    "email": "orgadmin@acme.io",
                    "password": "SecurePassword123",
                    "organization_name": "MultiUser Org",
                },
            )()
        )
        new_user = await service.create_organization_user(
            organization_id=reg.organization.id,
            full_name="New Joiner",
            email="joiner@acme.io",
            plain_password="SecurePassword123",
        )
        assert new_user.role == UserRole.VIEWER
        assert new_user.organization_id == reg.organization.id
        assert len(store.users) == 2
