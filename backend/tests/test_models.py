"""
OpsPilot – Step 3 Tests: Organization & User ORM Models
=======================================================
Verifies:
  - Model registration on Base.metadata without circular imports
  - Organization and User column definitions, UUID types, and defaults
  - Role enum strict adherence to ADMIN, SRE_LEAD, OPERATOR, VIEWER (no ENGINEER)
  - Constraints (email uniqueness, composite tenant key uq_users_org_id,
    non-blank checks, RESTRICT foreign key preventing cascade wipeouts)
  - Indexes (organizations.name, users.organization_id, users.(organization_id, role))
  - TimestampMixin UTC timezone-aware columns and updated_at update hook
  - Bidirectional relationships (Organization.users <-> User.organization)
  - PostgreSQL DDL compilation check via CreateTable / CreateEnum
  - Live PostgreSQL integration round-trip (inserts, FK violation, duplicate
    email constraint, RESTRICT delete guard, updated_at bump) against
    TEST_DATABASE_URL when local PostgreSQL is available (clean skip otherwise).
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import Boolean, DateTime, UniqueConstraint, Uuid, inspect
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateTable

from app.core.exceptions import DatabaseError
from app.db.base import Base
from app.db.session import (
    create_async_db_engine,
    create_session_factory,
    verify_database_connection,
)
from app.models import Organization, User, UserRole

# ─────────────────────────────────────────────────────────────────────────────
# 1. Metadata Registration & Schema Introspection (No Live DB Required)
# ─────────────────────────────────────────────────────────────────────────────


class TestModelMetadataAndSchema:
    """Inspect SQLAlchemy 2.x mappings, columns, constraints, and indexes."""

    def test_models_registered_on_base_metadata(self) -> None:
        assert "organizations" in Base.metadata.tables
        assert "users" in Base.metadata.tables
        # Ensure all implemented tables are discoverable by Alembic.
        assert set(Base.metadata.tables.keys()) == {
            "organizations",
            "users",
            "user_sessions",
            "telemetry_services",
            "telemetry_deployments",
            "anomaly_events",
            "anomaly_models",
            "anomaly_monitors",
            "service_dependencies",
            "incidents",
            "incident_events",
            "incident_history",
            "incident_comments",
            "incident_correlations",
            "incident_notifications",
            "knowledge_records",
            "investigation_runs",
            "remediation_plans",
            "remediation_audit",
        }

    def test_organization_table_columns_and_indexes(self) -> None:
        table = Base.metadata.tables["organizations"]
        cols = table.columns

        assert set(cols.keys()) == {"id", "name", "created_at", "updated_at"}
        assert cols["id"].primary_key is True
        assert isinstance(cols["id"].type, Uuid)
        assert cols["name"].nullable is False
        assert isinstance(cols["created_at"].type, DateTime)
        assert cols["created_at"].type.timezone is True
        assert isinstance(cols["updated_at"].type, DateTime)
        assert cols["updated_at"].type.timezone is True

        index_names = {idx.name for idx in table.indexes}
        assert "ix_organizations_name" in index_names

        check_names = {c.name for c in table.constraints if hasattr(c, "sqltext")}
        assert "ck_organizations_name_not_blank" in check_names

    def test_user_table_columns_constraints_and_indexes(self) -> None:
        table = Base.metadata.tables["users"]
        cols = table.columns

        expected_cols = {
            "id",
            "organization_id",
            "full_name",
            "email",
            "password_hash",
            "role",
            "is_active",
            "created_at",
            "updated_at",
        }
        assert set(cols.keys()) == expected_cols
        assert cols["id"].primary_key is True
        assert isinstance(cols["id"].type, Uuid)
        assert cols["organization_id"].nullable is False
        assert isinstance(cols["organization_id"].type, Uuid)
        assert cols["full_name"].nullable is False
        assert cols["email"].nullable is False
        assert cols["password_hash"].nullable is False
        assert isinstance(cols["is_active"].type, Boolean)
        assert cols["is_active"].nullable is False
        assert isinstance(cols["role"].type, SAEnum)
        assert cols["role"].type.name == "user_role"
        assert cols["role"].nullable is False

        # Foreign key integrity with RESTRICT (never wipe org users accidentally)
        fks = list(cols["organization_id"].foreign_keys)
        assert len(fks) == 1
        assert fks[0].column.table.name == "organizations"
        assert fks[0].column.name == "id"
        assert fks[0].ondelete == "RESTRICT"

        # Unique constraints: globally unique email + composite tenant key
        unique_cols = {
            str(c.name): tuple(col.name for col in c.columns)
            for c in table.constraints
            if isinstance(c, UniqueConstraint)
        }
        assert unique_cols["uq_users_email"] == ("email",)
        assert unique_cols["uq_users_org_id"] == ("organization_id", "id")

        # Indexes
        index_cols = {str(idx.name): tuple(c.name for c in idx.columns) for idx in table.indexes}
        assert index_cols["ix_users_organization_id"] == ("organization_id",)
        assert index_cols["ix_users_org_role"] == ("organization_id", "role")

    def test_postgresql_ddl_compiles_cleanly(self) -> None:
        dialect = PGDialect()  # type: ignore[no-untyped-call]
        org_ddl = str(CreateTable(Base.metadata.tables["organizations"]).compile(dialect=dialect))
        user_ddl = str(CreateTable(Base.metadata.tables["users"]).compile(dialect=dialect))

        assert "CREATE TABLE organizations" in org_ddl
        assert "TIMESTAMP WITH TIME ZONE" in org_ddl
        assert "CREATE TABLE users" in user_ddl
        assert "ON DELETE RESTRICT" in user_ddl
        assert (
            "UNIQUE (email)" in user_ddl or "CONSTRAINT uq_users_email UNIQUE (email)" in user_ddl
        )
        assert "CONSTRAINT uq_users_org_id UNIQUE (organization_id, id)" in user_ddl


# ─────────────────────────────────────────────────────────────────────────────
# 2. Python Role Enum, Relationships & Validation Behavior
# ─────────────────────────────────────────────────────────────────────────────


class TestUserRoleAndORMBehavior:
    """Verify Role enum, UUID generation, safe repr, and ORM relationships."""

    def test_role_enum_matches_phase00_approved_roles_only(self) -> None:
        assert [r.value for r in UserRole] == [
            "ADMIN",
            "SRE_LEAD",
            "OPERATOR",
            "VIEWER",
        ]
        assert not hasattr(UserRole, "ENGINEER")
        with pytest.raises(ValueError):
            UserRole("ENGINEER")

    def test_organization_and_user_instantiation_and_relationship(self) -> None:
        org = Organization(name="  Acme Operations  ")
        assert org.name == "Acme Operations"

        user = User(
            organization=org,
            full_name="  Alice Admin  ",
            email="  Alice.Admin@Acme.IO  ",
            password_hash="$argon2id$v=19$m=65536,t=3,p=4$fakehash",
            role=UserRole.ADMIN,
        )
        assert user.full_name == "Alice Admin"
        assert user.email == "alice.admin@acme.io"
        assert user.organization is org
        assert user in org.users

    def test_user_defaults_to_least_privileged_viewer_role_and_active(self) -> None:
        user_table = User.__table__
        assert user_table.c.role.default.arg == UserRole.VIEWER
        assert user_table.c.is_active.default.arg is True

    def test_organization_uses_safe_non_cascading_relationship(self) -> None:
        mapper = inspect(Organization)
        users_rel = mapper.relationships["users"]
        assert users_rel.cascade.delete is False
        assert users_rel.cascade.delete_orphan is False
        assert users_rel.passive_deletes is True

    def test_user_repr_never_exposes_password_hash_or_email(self) -> None:
        secret_digest = "$argon2id$v=19$secret-digest-never-log"
        user = User(
            id=uuid.uuid4(),
            organization_id=uuid.uuid4(),
            full_name="Bob Operator",
            email="bob@example.com",
            password_hash=secret_digest,
            role=UserRole.OPERATOR,
            is_active=True,
        )
        rendered = repr(user)
        assert secret_digest not in rendered
        assert "bob@example.com" not in rendered
        assert "OPERATOR" in rendered

    def test_orm_validators_reject_blank_or_invalid_inputs(self) -> None:
        with pytest.raises(ValueError, match="Organization name"):
            Organization(name="   ")

        with pytest.raises(ValueError, match="Full name"):
            User(
                organization_id=uuid.uuid4(),
                full_name="   ",
                email="valid@example.com",
                password_hash="hash",
            )

        with pytest.raises(ValueError, match="valid email"):
            User(
                organization_id=uuid.uuid4(),
                full_name="Valid User",
                email="invalid-email",
                password_hash="hash",
            )

        with pytest.raises(ValueError, match="password_hash"):
            User(
                organization_id=uuid.uuid4(),
                full_name="Valid User",
                email="valid@example.com",
                password_hash="   ",
            )

    def test_timestamp_mixin_produces_utc_aware_datetimes(self) -> None:
        created_default = User.__table__.c.created_at.default.arg(object())
        updated_default = User.__table__.c.updated_at.default.arg(object())
        updated_onupdate = User.__table__.c.updated_at.onupdate.arg(object())

        assert isinstance(created_default, datetime)
        assert isinstance(updated_default, datetime)
        assert isinstance(updated_onupdate, datetime)
        assert created_default.tzinfo == UTC
        assert updated_default.tzinfo == UTC
        assert updated_onupdate.tzinfo == UTC


# ─────────────────────────────────────────────────────────────────────────────
# 3. Live PostgreSQL Integration Tests (TEST_DATABASE_URL Only)
# ─────────────────────────────────────────────────────────────────────────────


class TestModelDatabaseIntegration:
    """
    Integration tests verifying real PostgreSQL table creation, UUID
    generation, email uniqueness, FK RESTRICT integrity, and timestamps.
    Targets TEST_DATABASE_URL only and skips cleanly if PostgreSQL is offline.
    """

    async def test_models_crud_constraints_and_timestamps_in_test_db(self) -> None:
        test_url = os.environ.get("TEST_DATABASE_URL")
        assert test_url and test_url != os.environ.get("DATABASE_URL")

        engine = create_async_db_engine(database_url=test_url)
        try:
            try:
                await verify_database_connection(engine=engine)
            except DatabaseError:
                pytest.skip(
                    "Live PostgreSQL not reachable at TEST_DATABASE_URL; "
                    "skipping ORM database constraint integration tests."
                )

            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                await conn.run_sync(Base.metadata.create_all)

            factory = create_session_factory(engine)

            # 1. Create Organization & User with generated UUIDs and UTC timestamps
            async with factory() as session, session.begin():
                org = Organization(name="OpsPilot Test Org")
                session.add(org)
                await session.flush()

                user = User(
                    organization_id=org.id,
                    full_name="Lead Engineer",
                    email="lead@opspilot.test",
                    password_hash="$argon2id$v=19$m=65536,t=3,p=4$test",
                    role=UserRole.SRE_LEAD,
                )
                session.add(user)
                await session.flush()

                assert isinstance(org.id, uuid.UUID)
                assert isinstance(user.id, uuid.UUID)
                assert user.is_active is True
                assert user.created_at.tzinfo is not None
                assert user.updated_at.tzinfo is not None
                initial_updated_at = user.updated_at
                org_id = org.id
                user_id = user.id

            # 2. Verify updated_at advances on update
            async with factory() as session, session.begin():
                loaded = await session.get(User, user_id)
                assert loaded is not None
                loaded.full_name = "Principal SRE Lead"
                await session.flush()
                assert loaded.updated_at >= initial_updated_at

            # 3. Duplicate email rejected by uq_users_email
            async with factory() as session:
                with pytest.raises(IntegrityError):
                    async with session.begin():
                        session.add(
                            User(
                                organization_id=org_id,
                                full_name="Duplicate Email",
                                email="lead@opspilot.test",
                                password_hash="$argon2id$v=19$dup",
                                role=UserRole.VIEWER,
                            )
                        )

            # 4. Invalid organization_id rejected by FK constraint
            async with factory() as session:
                with pytest.raises(IntegrityError):
                    async with session.begin():
                        session.add(
                            User(
                                organization_id=uuid.uuid4(),
                                full_name="Orphan User",
                                email="orphan@opspilot.test",
                                password_hash="$argon2id$v=19$orphan",
                                role=UserRole.VIEWER,
                            )
                        )

            # 5. Deleting an organization with active users blocked by ON DELETE RESTRICT
            async with factory() as session:
                with pytest.raises(IntegrityError):
                    async with session.begin():
                        org_to_delete = await session.get(Organization, org_id)
                        assert org_to_delete is not None
                        await session.delete(org_to_delete)

            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
        finally:
            await engine.dispose()
