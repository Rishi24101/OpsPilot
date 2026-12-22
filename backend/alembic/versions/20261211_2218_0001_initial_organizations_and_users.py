"""initial_organizations_and_users

Revision ID: 0001
Revises:
Create Date: 2026-12-11 22:18:00.000000

Creates the foundational tenant and identity schema for OpsPilot Phase 01:
  - ``user_role`` PostgreSQL enum (ADMIN, SRE_LEAD, OPERATOR, VIEWER)
  - ``organizations`` table
  - ``users`` table (with RESTRICT organization FK, globally unique email,
    composite tenant key uq_users_org_id, and RBAC role index)

Notes
-----
- ``user_role`` enum is created explicitly before ``users`` and dropped strictly
  after ``users`` is dropped during downgrade.
- ``create_type=False`` on the column definition prevents duplicate ``CREATE TYPE``
  statements when ``create_table`` runs.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Explicit enum type definitions:
# - _user_role_type handles safe CREATE/DROP TYPE in upgrade/downgrade.
# - _user_role_col uses create_type=False so op.create_table does not re-emit CREATE TYPE.
_USER_ROLE_VALUES = ("ADMIN", "SRE_LEAD", "OPERATOR", "VIEWER")
_user_role_type = postgresql.ENUM(*_USER_ROLE_VALUES, name="user_role")
_user_role_col = postgresql.ENUM(*_USER_ROLE_VALUES, name="user_role", create_type=False)


def upgrade() -> None:
    # 1. Create PostgreSQL native enum before dependent table creation.
    _user_role_type.create(op.get_bind(), checkfirst=True)  # type: ignore[no-untyped-call]

    # 2. Create root tenant table: organizations.
    op.create_table(
        "organizations",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(btrim(name)) > 0",
            name=op.f("ck_organizations_name_not_blank"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organizations")),
    )
    op.create_index("ix_organizations_name", "organizations", ["name"], unique=False)

    # 3. Create tenant-owned users table referencing organizations.
    op.create_table(
        "users",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("full_name", sa.String(length=255), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column(
            "role",
            _user_role_col,
            server_default=sa.text("'VIEWER'"),
            nullable=False,
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(btrim(full_name)) > 0",
            name=op.f("ck_users_full_name_not_blank"),
        ),
        sa.CheckConstraint(
            "char_length(btrim(email)) > 0",
            name=op.f("ck_users_email_not_blank"),
        ),
        sa.CheckConstraint(
            "position('@' in email) > 1",
            name=op.f("ck_users_email_has_at"),
        ),
        sa.CheckConstraint(
            "char_length(password_hash) > 0",
            name=op.f("ck_users_password_hash_not_empty"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_users_organization_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.UniqueConstraint("organization_id", "id", name="uq_users_org_id"),
    )
    op.create_index(
        "ix_users_organization_id",
        "users",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_users_org_role",
        "users",
        ["organization_id", "role"],
        unique=False,
    )


def downgrade() -> None:
    # 1. Drop dependent indexes and users table first.
    op.drop_index("ix_users_org_role", table_name="users")
    op.drop_index("ix_users_organization_id", table_name="users")
    op.drop_table("users")

    # 2. Drop organizations table.
    op.drop_index("ix_organizations_name", table_name="organizations")
    op.drop_table("organizations")

    # 3. Drop PostgreSQL enum type only after all dependent columns/tables are gone.
    _user_role_type.drop(op.get_bind(), checkfirst=True)  # type: ignore[no-untyped-call]
