"""
OpsPilot – Security Unit Tests (Argon2id & HS256 JWT)
======================================================
Tests password hashing, constant-time verification, and strict HS256 JWT validation.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest

from app.core.config import get_settings
from app.core.exceptions import AuthenticationError
from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    password_needs_rehash,
    verify_dummy_password,
    verify_password,
)
from app.models.user import UserRole


class TestArgon2idPasswordHashing:
    """Verify Argon2id digest generation and verification behavior."""

    def test_hash_and_verify_password_success(self) -> None:
        digest = hash_password("StrongPass123!")
        assert digest.startswith("$argon2id$")
        assert verify_password("StrongPass123!", digest) is True
        assert password_needs_rehash(digest) is False

    def test_same_password_produces_salted_unique_digests(self) -> None:
        d1 = hash_password("StrongPass123!")
        d2 = hash_password("StrongPass123!")
        assert d1 != d2

    def test_wrong_or_malformed_password_returns_false(self) -> None:
        digest = hash_password("StrongPass123!")
        assert verify_password("WrongPass123!", digest) is False
        assert verify_password("", digest) is False
        assert verify_password("StrongPass123!", "corrupted-hash") is False
        assert password_needs_rehash("corrupted-hash") is True

    def test_blank_password_rejected(self) -> None:
        with pytest.raises(ValueError, match="empty"):
            hash_password("")

    def test_dummy_password_verify_runs_cleanly(self) -> None:
        verify_dummy_password()


class TestHS256JWTLifecycle:
    """Verify HS256 signing, claims verification, expiration, and algorithm guards."""

    def test_create_and_decode_valid_access_token(self) -> None:
        user_id = uuid4()
        org_id = uuid4()
        token = create_access_token(
            user_id=user_id,
            organization_id=org_id,
            role=UserRole.SRE_LEAD,
        )
        claims = decode_access_token(token)
        assert claims.sub == user_id
        assert claims.org_id == org_id
        assert claims.role == UserRole.SRE_LEAD
        assert claims.token_type == "access"
        assert claims.exp > claims.iat

    def test_expired_jwt_is_rejected(self) -> None:
        token = create_access_token(
            user_id=uuid4(),
            organization_id=uuid4(),
            role=UserRole.OPERATOR,
            expires_delta=timedelta(seconds=-5),
        )
        with pytest.raises(AuthenticationError, match="expired"):
            decode_access_token(token)

    def test_tampered_signature_is_rejected(self) -> None:
        token = create_access_token(
            user_id=uuid4(),
            organization_id=uuid4(),
            role=UserRole.ADMIN,
        )
        header, payload, sig = token.split(".")
        tampered_sig = ("A" if sig[0] != "A" else "B") + sig[1:]
        tampered_token = f"{header}.{payload}.{tampered_sig}"

        with pytest.raises(AuthenticationError, match="Invalid authentication token"):
            decode_access_token(tampered_token)

    def test_alg_none_and_non_hs256_tokens_rejected(self) -> None:
        settings = get_settings()
        now = datetime.now(tz=UTC)
        payload = {
            "sub": str(uuid4()),
            "org_id": str(uuid4()),
            "role": "ADMIN",
            "type": "access",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        }
        alg_none_token = jwt.encode(payload, key="", algorithm="none")
        with pytest.raises(AuthenticationError, match="algorithm"):
            decode_access_token(alg_none_token)

        hs512_token = jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm="HS512")
        with pytest.raises(AuthenticationError, match="algorithm"):
            decode_access_token(hs512_token)

    def test_missing_required_claims_rejected(self) -> None:
        settings = get_settings()
        now = datetime.now(tz=UTC)
        incomplete = {
            "sub": str(uuid4()),
            "role": "ADMIN",
            "type": "access",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        }
        token = jwt.encode(incomplete, settings.JWT_SECRET_KEY, algorithm="HS256")
        with pytest.raises(AuthenticationError, match="Invalid authentication token"):
            decode_access_token(token)

    def test_wrong_token_type_or_invalid_uuid_rejected(self) -> None:
        settings = get_settings()
        now = datetime.now(tz=UTC)
        bad_type = jwt.encode(
            {
                "sub": str(uuid4()),
                "org_id": str(uuid4()),
                "role": "ADMIN",
                "type": "refresh",
                "iat": int(now.timestamp()),
                "exp": int((now + timedelta(minutes=10)).timestamp()),
            },
            settings.JWT_SECRET_KEY,
            algorithm="HS256",
        )
        with pytest.raises(AuthenticationError, match="token type"):
            decode_access_token(bad_type)

        bad_uuid = jwt.encode(
            {
                "sub": "not-a-uuid",
                "org_id": str(uuid4()),
                "role": "ADMIN",
                "type": "access",
                "iat": int(now.timestamp()),
                "exp": int((now + timedelta(minutes=10)).timestamp()),
            },
            settings.JWT_SECRET_KEY,
            algorithm="HS256",
        )
        with pytest.raises(AuthenticationError, match="claims"):
            decode_access_token(bad_uuid)
