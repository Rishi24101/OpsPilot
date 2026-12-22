"""
OpsPilot – RBAC & Organization Ownership Tests
=============================================
Verifies:
  - Approved 4-role permission matrix (ADMIN, SRE_LEAD, OPERATOR, VIEWER)
  - Reusable FastAPI require_roles & require_permission dependency guards (403)
  - Organization ownership check blocking cross-tenant resource access (403)
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import APIRouter, Depends, FastAPI

from app.core.exceptions import TenantViolationError, register_exception_handlers
from app.dependencies.auth import get_current_user
from app.dependencies.rbac import (
    Permission,
    ensure_organization_ownership,
    has_permission,
    require_permission,
    require_roles,
)
from app.models.user import User, UserRole


def _make_user(role: UserRole, org_id: UUID | None = None) -> User:
    now = datetime.now(tz=UTC)
    return User(
        id=uuid4(),
        organization_id=org_id or uuid4(),
        full_name=f"{role.value} User",
        email=f"{role.value.lower()}@opspilot.test",
        password_hash="$argon2id$v=19$m=65536,t=3,p=4$test",
        role=role,
        is_active=True,
        created_at=now,
        updated_at=now,
    )


def _build_rbac_test_app(active_user: User) -> FastAPI:
    test_app = FastAPI()
    register_exception_handlers(test_app)
    router = APIRouter()

    @router.get("/admin-only")
    async def admin_only(
        user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
    ) -> dict[str, str]:
        return {"role": user.role.value}

    @router.post("/approve")
    async def approve_remediation(
        user: Annotated[User, Depends(require_permission(Permission.REMEDIATION_APPROVE))],
    ) -> dict[str, str]:
        return {"role": user.role.value}

    @router.post("/execute")
    async def execute_remediation(
        user: Annotated[User, Depends(require_permission(Permission.REMEDIATION_EXECUTE))],
    ) -> dict[str, str]:
        return {"role": user.role.value}

    @router.get("/incidents")
    async def read_incidents(
        user: Annotated[User, Depends(require_permission(Permission.INCIDENT_READ))],
    ) -> dict[str, str]:
        return {"role": user.role.value}

    test_app.include_router(router)
    test_app.dependency_overrides[get_current_user] = lambda: active_user
    return test_app


class TestRBACMatrixAndDependencies:
    """Verify centralized RBAC rules and FastAPI enforcement."""

    def test_role_permission_matrix_boundaries(self) -> None:
        # ADMIN has all permissions
        for perm in Permission:
            assert has_permission(UserRole.ADMIN, perm) is True

        # SRE_LEAD can approve remediations and manage services, but not manage org users
        assert has_permission(UserRole.SRE_LEAD, Permission.REMEDIATION_APPROVE) is True
        assert has_permission(UserRole.SRE_LEAD, Permission.INVESTIGATION_RUN) is True
        assert has_permission(UserRole.SRE_LEAD, Permission.ORG_MANAGE_USERS) is False

        # OPERATOR can execute remediations & run investigations, but cannot approve remediations
        assert has_permission(UserRole.OPERATOR, Permission.REMEDIATION_EXECUTE) is True
        assert has_permission(UserRole.OPERATOR, Permission.REMEDIATION_APPROVE) is False
        assert has_permission(UserRole.OPERATOR, Permission.ORG_MANAGE_USERS) is False

        # VIEWER is strictly read-only
        assert has_permission(UserRole.VIEWER, Permission.INCIDENT_READ) is True
        assert has_permission(UserRole.VIEWER, Permission.INVESTIGATION_RUN) is False
        assert has_permission(UserRole.VIEWER, Permission.REMEDIATION_EXECUTE) is False
        assert has_permission(UserRole.VIEWER, Permission.REMEDIATION_APPROVE) is False

    def test_require_roles_rejects_empty_role_list(self) -> None:
        with pytest.raises(ValueError, match="at least one"):
            require_roles()

    async def test_viewer_blocked_from_privileged_routes_with_403(self) -> None:
        viewer = _make_user(UserRole.VIEWER)
        test_app = _build_rbac_test_app(viewer)
        transport = httpx.ASGITransport(app=test_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.get("/incidents")).status_code == 200
            assert (await client.post("/execute")).status_code == 403
            assert (await client.post("/approve")).status_code == 403
            assert (await client.get("/admin-only")).status_code == 403

    async def test_operator_cannot_escalate_to_approve_or_admin(self) -> None:
        operator = _make_user(UserRole.OPERATOR)
        test_app = _build_rbac_test_app(operator)
        transport = httpx.ASGITransport(app=test_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.post("/execute")).status_code == 200
            assert (await client.post("/approve")).status_code == 403
            assert (await client.get("/admin-only")).status_code == 403

    async def test_sre_lead_can_approve_but_cannot_manage_org_admin(self) -> None:
        lead = _make_user(UserRole.SRE_LEAD)
        test_app = _build_rbac_test_app(lead)
        transport = httpx.ASGITransport(app=test_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.post("/approve")).status_code == 200
            assert (await client.get("/admin-only")).status_code == 403

    async def test_admin_allowed_on_admin_route(self) -> None:
        admin = _make_user(UserRole.ADMIN)
        test_app = _build_rbac_test_app(admin)
        transport = httpx.ASGITransport(app=test_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.get("/admin-only")).status_code == 200

    def test_ensure_organization_ownership_blocks_cross_tenant_access(self) -> None:
        org_a = uuid4()
        org_b = uuid4()
        user_a = _make_user(UserRole.ADMIN, org_id=org_a)

        ensure_organization_ownership(org_a, user_a)
        with pytest.raises(TenantViolationError, match="outside your organization"):
            ensure_organization_ownership(org_b, user_a)
