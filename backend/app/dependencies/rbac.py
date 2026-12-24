"""
OpsPilot – Role-Based Access Control (RBAC) & Tenant Ownership
===============================================================
Centralizes role permissions and reusable FastAPI authorization dependencies.

Approved Phase 00 Roles (security-design.md §3)
-----------------------------------------------
- ``ADMIN``    : Organization administration and full permitted access.
- ``SRE_LEAD`` : Incident oversight, investigation management, approvals, audit visibility.
- ``OPERATOR`` : Operational access, investigation execution, approved remediations.
- ``VIEWER``   : Read-only operational visibility.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Annotated
from uuid import UUID

import structlog
from fastapi import Depends

from app.core.exceptions import AuthorizationError, TenantViolationError
from app.dependencies.auth import get_current_user
from app.models.user import User, UserRole

logger = structlog.get_logger(__name__)


class Permission(StrEnum):
    """Granular domain permissions mapped centrally to approved roles."""

    ORG_MANAGE_USERS = "org:manage_users"
    ORG_READ = "org:read"
    SERVICE_MANAGE = "service:manage"
    SERVICE_READ = "service:read"
    INCIDENT_MANAGE = "incident:manage"
    INCIDENT_READ = "incident:read"
    INVESTIGATION_RUN = "investigation:run"
    INVESTIGATION_READ = "investigation:read"
    KNOWLEDGE_READ = "knowledge:read"
    KNOWLEDGE_WRITE = "knowledge:write"
    REMEDIATION_APPROVE = "remediation:approve"
    REMEDIATION_EXECUTE = "remediation:execute"
    REMEDIATION_REJECT = "remediation:reject"
    AUDIT_READ = "audit:read"


ROLE_PERMISSIONS: dict[UserRole, frozenset[Permission]] = {
    UserRole.ADMIN: frozenset(Permission),
    UserRole.SRE_LEAD: frozenset(
        {
            Permission.ORG_READ,
            Permission.SERVICE_MANAGE,
            Permission.SERVICE_READ,
            Permission.INCIDENT_MANAGE,
            Permission.INCIDENT_READ,
            Permission.INVESTIGATION_RUN,
            Permission.INVESTIGATION_READ,
            Permission.KNOWLEDGE_READ,
            Permission.KNOWLEDGE_WRITE,
            Permission.REMEDIATION_APPROVE,
            Permission.REMEDIATION_REJECT,
            Permission.AUDIT_READ,
        }
    ),
    UserRole.OPERATOR: frozenset(
        {
            Permission.ORG_READ,
            Permission.SERVICE_READ,
            Permission.INCIDENT_MANAGE,
            Permission.INCIDENT_READ,
            Permission.INVESTIGATION_RUN,
            Permission.INVESTIGATION_READ,
            Permission.KNOWLEDGE_READ,
            Permission.REMEDIATION_EXECUTE,
            Permission.REMEDIATION_REJECT,
        }
    ),
    UserRole.VIEWER: frozenset(
        {
            Permission.ORG_READ,
            Permission.SERVICE_READ,
            Permission.INCIDENT_READ,
            Permission.INVESTIGATION_READ,
            Permission.KNOWLEDGE_READ,
        }
    ),
}


def has_permission(role: UserRole, permission: Permission) -> bool:
    """Return True if ``role`` grants ``permission``."""
    return permission in ROLE_PERMISSIONS.get(role, frozenset())


def require_roles(*allowed_roles: UserRole) -> Callable[[User], Awaitable[User]]:
    """
    FastAPI dependency factory enforcing that ``current_user.role`` is one of
    ``allowed_roles``. Raises ``AuthorizationError`` (HTTP 403) otherwise.
    """
    if not allowed_roles:
        raise ValueError("require_roles() requires at least one allowed UserRole.")
    allowed_set = frozenset(allowed_roles)

    async def _role_guard(
        current_user: Annotated[User, Depends(get_current_user)],
    ) -> User:
        if current_user.role not in allowed_set:
            logger.warning(
                "RBAC role check denied",
                user_id=str(current_user.id),
                org_id=str(current_user.organization_id),
                user_role=current_user.role.value,
                required_roles=sorted(r.value for r in allowed_set),
            )
            raise AuthorizationError("Insufficient permissions to perform this action.")
        return current_user

    return _role_guard


def require_permission(permission: Permission) -> Callable[[User], Awaitable[User]]:
    """
    FastAPI dependency factory enforcing a centralized ``Permission``.
    Raises ``AuthorizationError`` (HTTP 403) when the user's role lacks it.
    """

    async def _permission_guard(
        current_user: Annotated[User, Depends(get_current_user)],
    ) -> User:
        if not has_permission(current_user.role, permission):
            logger.warning(
                "RBAC permission check denied",
                user_id=str(current_user.id),
                org_id=str(current_user.organization_id),
                user_role=current_user.role.value,
                required_permission=permission.value,
            )
            raise AuthorizationError("Insufficient permissions to perform this action.")
        return current_user

    return _permission_guard


def ensure_organization_ownership(
    resource_organization_id: UUID,
    current_user: User,
) -> None:
    """
    Defense-in-depth application check verifying a fetched resource belongs to
    the authenticated user's organization (backing up PostgreSQL RLS).
    """
    if resource_organization_id != current_user.organization_id:
        logger.warning(
            "Cross-organization access attempt blocked",
            user_id=str(current_user.id),
            user_org_id=str(current_user.organization_id),
            target_org_id=str(resource_organization_id),
        )
        raise TenantViolationError("Access to resources outside your organization is forbidden.")
