"""
OpsPilot – FastAPI Dependencies Package
=======================================
"""

from __future__ import annotations

from app.dependencies.auth import (
    CurrentUser,
    DbSession,
    get_current_user,
    get_token_claims,
)
from app.dependencies.rbac import (
    ROLE_PERMISSIONS,
    Permission,
    ensure_organization_ownership,
    has_permission,
    require_permission,
    require_roles,
)

__all__ = [
    "CurrentUser",
    "DbSession",
    "Permission",
    "ROLE_PERMISSIONS",
    "ensure_organization_ownership",
    "get_current_user",
    "get_token_claims",
    "has_permission",
    "require_permission",
    "require_roles",
]
