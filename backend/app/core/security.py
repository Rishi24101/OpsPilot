"""
OpsPilot – Security Primitives (Argon2id & HS256 JWT)
=====================================================
Centralizes password hashing and JSON Web Token (JWT) creation/verification
per Phase 00 ADR-010 and security-design.md.

Password Hashing
----------------
Uses Argon2id via ``argon2-cffi`` with OWASP-recommended parameters:
  - time_cost   = 3 iterations
  - memory_cost = 65,536 KiB (64 MiB)
  - parallelism = 4 lanes
  - hash_len    = 32 bytes
  - salt_len    = 16 bytes cryptographically random per password

JWT Authentication
------------------
- Enforces **HS256** unconditionally (ADR-010). Tokens declaring ``none``,
  ``RS256``, or any other algorithm are rejected.
- Validates signature, ``exp`` expiration, ``iat`` issued-at, ``type == "access"``,
  and required identity claims (``sub``, ``org_id``, ``role``).
- Access tokens are short-lived (default 15 minutes). Refresh-token storage and
  rotation are intentionally deferred to a future phase (requires user_sessions).
"""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from pydantic import BaseModel

from app.core.config import Settings, get_settings
from app.core.exceptions import AuthenticationError
from app.models.user import UserRole

# OWASP-recommended Argon2id configuration (security-design.md §2.1)
_password_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

# Pre-computed dummy Argon2id digest used when login email does not exist,
# keeping response timing close to real hash verification.
_DUMMY_PASSWORD_HASH: str = _password_hasher.hash("OpsPilot-Timing-Defense-Placeholder!")


class AccessTokenClaims(BaseModel):
    """Validated claims extracted from a verified HS256 access JWT."""

    sub: UUID
    org_id: UUID
    role: UserRole
    token_type: str
    jti: str
    iat: datetime
    exp: datetime


def hash_password(plain_password: str) -> str:
    """
    Hash a plaintext password using Argon2id.

    Rejects empty passwords to prevent accidental blank-credential hashing.
    Never logs or exposes the plaintext password.
    """
    if not plain_password:
        raise ValueError("Password must not be empty.")
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """
    Verify a plaintext password against an Argon2id digest in constant time.

    Returns ``False`` cleanly on mismatch or malformed stored hash without
    exposing internal verification errors.
    """
    if not plain_password or not password_hash:
        return False
    try:
        return bool(_password_hasher.verify(password_hash, plain_password))
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def verify_dummy_password() -> None:
    """Run constant-cost Argon2id verification to mitigate user-enumeration timing."""
    with contextlib.suppress(VerifyMismatchError, VerificationError, InvalidHashError):
        _password_hasher.verify(_DUMMY_PASSWORD_HASH, "not-a-valid-password")


def password_needs_rehash(password_hash: str) -> bool:
    """Return True if a stored digest no longer matches current Argon2id parameters."""
    try:
        return bool(_password_hasher.check_needs_rehash(password_hash))
    except InvalidHashError:
        return True


def create_access_token(
    *,
    user_id: UUID,
    organization_id: UUID,
    role: UserRole,
    expires_delta: timedelta | None = None,
    settings: Settings | None = None,
) -> str:
    """
    Create a signed HS256 JWT access token encoding user, tenant, and role claims.
    """
    active_settings = settings or get_settings()
    if active_settings.JWT_ALGORITHM != "HS256":
        raise AuthenticationError("Unsupported JWT algorithm configuration.")

    now = datetime.now(tz=UTC)
    lifetime = expires_delta or timedelta(minutes=active_settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES)
    expires_at = now + lifetime

    payload: dict[str, Any] = {
        "sub": str(user_id),
        "org_id": str(organization_id),
        "role": role.value if isinstance(role, UserRole) else str(role),
        "type": "access",
        "jti": str(uuid4()),
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }

    return jwt.encode(
        payload,
        active_settings.JWT_SECRET_KEY,
        algorithm="HS256",
    )


def decode_access_token(
    token: str,
    *,
    settings: Settings | None = None,
) -> AccessTokenClaims:
    """
    Verify an HS256 JWT access token and return validated claims.

    Enforces:
      - Algorithm strictly in ``["HS256"]`` (never accepts ``none`` or ``RS256``)
      - Valid cryptographic signature
      - Valid ``exp`` (non-expired) and ``iat``
      - Presence of required claims: ``sub``, ``org_id``, ``role``, ``type``, ``exp``, ``iat``
      - ``type == "access"``
      - Valid UUID syntax for ``sub`` and ``org_id`` and approved ``UserRole``

    Raises ``AuthenticationError`` with sanitized messages on any failure.
    """
    if not token or not isinstance(token, str):
        raise AuthenticationError("Missing authentication token.")

    active_settings = settings or get_settings()

    try:
        unverified_header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise AuthenticationError("Invalid authentication token.") from exc

    if unverified_header.get("alg") != "HS256":
        raise AuthenticationError("Invalid token signing algorithm.")

    try:
        payload = jwt.decode(
            token,
            active_settings.JWT_SECRET_KEY,
            algorithms=["HS256"],
            options={
                "require": ["sub", "org_id", "role", "type", "exp", "iat"],
                "verify_exp": True,
                "verify_signature": True,
            },
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationError("Authentication token has expired.") from exc
    except jwt.PyJWTError as exc:
        raise AuthenticationError("Invalid authentication token.") from exc

    if payload.get("type") != "access":
        raise AuthenticationError("Invalid authentication token type.")

    try:
        user_id = UUID(str(payload["sub"]))
        org_id = UUID(str(payload["org_id"]))
        role = UserRole(str(payload["role"]))
        iat = datetime.fromtimestamp(float(payload["iat"]), tz=UTC)
        exp = datetime.fromtimestamp(float(payload["exp"]), tz=UTC)
    except (ValueError, TypeError, KeyError) as exc:
        raise AuthenticationError("Invalid authentication token claims.") from exc

    return AccessTokenClaims(
        sub=user_id,
        org_id=org_id,
        role=role,
        token_type="access",
        jti=str(payload.get("jti", "")),
        iat=iat,
        exp=exp,
    )
