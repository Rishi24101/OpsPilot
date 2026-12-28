"""
OpsPilot – Step 4 Tests: Alembic Migrations & Schema Verification
================================================================
Tests covered:
  - Alembic configuration loading (no hardcoded credentials in alembic.ini)
  - Migration connection URL resolution & special-character safety (sync driver)
  - Model metadata discovery in alembic/env.py
  - Migration script history & single-head integrity
  - Offline PostgreSQL DDL generation for upgrade & downgrade:
      * user_role enum created once BEFORE users table
      * user_role enum dropped AFTER users and organizations tables
      * all expected columns, TIMESTAMPTZ, constraints, FKs, and indexes present
  - Live isolated PostgreSQL upgrade -> schema inspect -> idempotency ->
    drift check -> downgrade -> re-upgrade cycle (targets TEST_DATABASE_URL
    only; skips cleanly if PostgreSQL is unreachable locally).
"""

from __future__ import annotations

import io
import os
from contextlib import redirect_stdout
from pathlib import Path
from typing import cast

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects.postgresql.base import PGInspector
from sqlalchemy.exc import OperationalError

from alembic import command
from app.core.config import Settings, get_settings
from app.db.base import Base

BACKEND_DIR = Path(__file__).resolve().parent.parent
ALEMBIC_INI_PATH = BACKEND_DIR / "alembic.ini"
ALEMBIC_DIR = BACKEND_DIR / "alembic"


def _make_alembic_config(stdout_buffer: io.StringIO | None = None) -> Config:
    """Create an Alembic Config pointing at backend/alembic.ini without touching dev DB."""
    cfg = Config(str(ALEMBIC_INI_PATH), stdout=stdout_buffer or io.StringIO())
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    return cfg


# ─────────────────────────────────────────────────────────────────────────────
# 1. Configuration & Metadata Discovery
# ─────────────────────────────────────────────────────────────────────────────


class TestAlembicConfigurationAndDiscovery:
    """Verify Alembic config files, URL safety, and ORM metadata discovery."""

    def test_alembic_files_exist_and_contain_no_hardcoded_credentials(self) -> None:
        assert ALEMBIC_INI_PATH.is_file()
        assert (ALEMBIC_DIR / "env.py").is_file()
        assert (ALEMBIC_DIR / "script.py.mako").is_file()
        assert (ALEMBIC_DIR / "versions").is_dir()

        ini_text = ALEMBIC_INI_PATH.read_text(encoding="utf-8")
        # sqlalchemy.url must stay empty in alembic.ini
        for line in ini_text.splitlines():
            if line.strip().startswith("sqlalchemy.url"):
                _, _, value = line.partition("=")
                assert value.strip() == ""

    def test_alembic_script_directory_has_single_head(self) -> None:
        cfg = _make_alembic_config()
        script = ScriptDirectory.from_config(cfg)

        heads = script.get_heads()
        assert heads == ["0009"]

        rev1 = script.get_revision("0001")
        assert rev1 is not None
        assert rev1.down_revision is None
        assert "initial_organizations_and_users" in Path(rev1.path).name

        rev2 = script.get_revision("0002")
        assert rev2 is not None
        assert rev2.down_revision == "0001"
        assert "rls_tenant_isolation" in Path(rev2.path).name

    def test_sync_migration_url_uses_test_db_and_handles_percent_passwords(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("APP_ENV", "test")
        monkeypatch.setenv(
            "DATABASE_URL",
            "postgresql+asyncpg://dev:dev%pw@localhost:5432/opspilot_dev",
        )
        monkeypatch.setenv(
            "TEST_DATABASE_URL",
            "postgresql+asyncpg://test_user:p%40ss%25word@localhost:5432/opspilot_test",
        )
        get_settings.cache_clear()

        settings: Settings = get_settings()
        assert settings.sync_database_url == (
            "postgresql://test_user:p%40ss%25word@localhost:5432/opspilot_test"
        )
        assert "asyncpg" not in settings.sync_database_url

    def test_env_py_registers_organizations_and_users_in_target_metadata(self) -> None:
        import app.models  # noqa: F401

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


# ─────────────────────────────────────────────────────────────────────────────
# 2. Offline PostgreSQL DDL Verification (Upgrade & Downgrade)
# ─────────────────────────────────────────────────────────────────────────────


class TestInitialMigrationSQLCompilation:
    """Compile real PostgreSQL SQL via Alembic offline mode and assert DDL accuracy."""

    def test_upgrade_head_sql_creates_enum_tables_constraints_and_indexes(self) -> None:
        output = io.StringIO()
        cfg = _make_alembic_config(stdout_buffer=output)

        with redirect_stdout(output):
            command.upgrade(cfg, "head", sql=True)

        sql = output.getvalue()

        # Enum created once, before users table
        enum_stmt = "CREATE TYPE user_role AS ENUM ('ADMIN', 'SRE_LEAD', 'OPERATOR', 'VIEWER')"
        assert sql.count(enum_stmt) == 1
        assert sql.index(enum_stmt) < sql.index("CREATE TABLE users")

        # organizations table
        assert "CREATE TABLE organizations" in sql
        assert "CONSTRAINT pk_organizations PRIMARY KEY (id)" in sql
        assert (
            "CONSTRAINT ck_organizations_name_not_blank CHECK (char_length(btrim(name)) > 0)" in sql
        )
        assert "CREATE INDEX ix_organizations_name ON organizations (name)" in sql

        # users table
        assert "CREATE TABLE users" in sql
        assert "role user_role DEFAULT 'VIEWER' NOT NULL" in sql
        assert "is_active BOOLEAN DEFAULT true NOT NULL" in sql
        assert "TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in sql
        assert (
            "CONSTRAINT fk_users_organization_id_organizations "
            "FOREIGN KEY(organization_id) REFERENCES organizations (id) ON DELETE RESTRICT"
        ) in sql
        assert "CONSTRAINT uq_users_email UNIQUE (email)" in sql
        assert "CONSTRAINT uq_users_org_id UNIQUE (organization_id, id)" in sql
        assert "CREATE INDEX ix_users_organization_id ON users (organization_id)" in sql
        assert "CREATE INDEX ix_users_org_role ON users (organization_id, role)" in sql
        assert "ck_users_full_name_not_blank" in sql
        assert "ck_users_email_not_blank" in sql
        assert "ck_users_email_has_at" in sql
        assert "ck_users_password_hash_not_empty" in sql

        # Version tracking & RLS setup
        assert "INSERT INTO alembic_version (version_num) VALUES ('0001')" in sql
        assert "ALTER TABLE organizations ENABLE ROW LEVEL SECURITY" in sql
        assert "ALTER TABLE organizations FORCE ROW LEVEL SECURITY" in sql
        assert "ALTER TABLE users ENABLE ROW LEVEL SECURITY" in sql
        assert "ALTER TABLE users FORCE ROW LEVEL SECURITY" in sql
        assert "CREATE POLICY organizations_tenant_isolation ON organizations" in sql
        assert "CREATE POLICY users_tenant_isolation ON users" in sql
        assert "NOBYPASSRLS" in sql

    def test_downgrade_base_sql_drops_tables_before_enum(self) -> None:
        output = io.StringIO()
        cfg = _make_alembic_config(stdout_buffer=output)

        with redirect_stdout(output):
            command.downgrade(cfg, "0005:base", sql=True)

        sql = output.getvalue()

        assert "DROP POLICY IF EXISTS users_tenant_isolation ON users" in sql
        assert "DROP POLICY IF EXISTS organizations_tenant_isolation ON organizations" in sql
        assert "DROP INDEX ix_users_org_role" in sql
        assert "DROP INDEX ix_users_organization_id" in sql
        assert "DROP TABLE users" in sql
        assert "DROP INDEX ix_organizations_name" in sql
        assert "DROP TABLE organizations" in sql
        assert "DROP TYPE user_role" in sql

        # Ordering safety: drop users & organizations strictly before DROP TYPE user_role
        assert sql.index("DROP TABLE users") < sql.index("DROP TABLE organizations")
        assert sql.index("DROP TABLE organizations") < sql.index("DROP TYPE user_role")


# ─────────────────────────────────────────────────────────────────────────────
# 3. Live Isolated PostgreSQL Migration Lifecycle (TEST_DATABASE_URL Only)
# ─────────────────────────────────────────────────────────────────────────────


class TestLiveAlembicMigrationLifecycle:
    """
    Runs upgrade, schema inspection, idempotency, drift check, downgrade, and
    re-upgrade against TEST_DATABASE_URL. Skips cleanly if PostgreSQL is offline.
    """

    def test_live_upgrade_idempotency_downgrade_and_reupgrade(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        test_async_url = os.environ.get("TEST_DATABASE_URL")
        dev_async_url = os.environ.get("DATABASE_URL")
        assert (
            test_async_url and test_async_url != dev_async_url
        ), "TEST_DATABASE_URL must be distinct from DATABASE_URL."

        monkeypatch.setenv("APP_ENV", "test")
        get_settings.cache_clear()
        sync_test_url = get_settings().sync_database_url
        assert "asyncpg" not in sync_test_url

        engine = create_engine(sync_test_url)
        try:
            try:
                with engine.connect() as probe_conn:
                    probe_conn.execute(text("SELECT 1"))
            except OperationalError:
                pytest.skip(
                    "Live PostgreSQL not reachable at TEST_DATABASE_URL; "
                    "skipping online Alembic upgrade/downgrade lifecycle test."
                )

            cfg = _make_alembic_config()

            # Ensure clean starting slate in isolated test DB
            with engine.begin() as conn:
                conn.execute(text("DROP TABLE IF EXISTS remediation_audit, remediation_plans, investigation_runs, knowledge_records, incident_notifications, incident_correlations, incident_comments, incident_history, incident_events, incidents, service_dependencies CASCADE"))
                conn.execute(
                    text("DROP TABLE IF EXISTS anomaly_events, anomaly_models, anomaly_monitors")
                )
                conn.execute(text("DROP TABLE IF EXISTS telemetry_deployments, telemetry_services"))
                conn.execute(text("DROP TABLE IF EXISTS user_sessions"))
                conn.execute(text("DROP TABLE IF EXISTS users CASCADE"))
                conn.execute(text("DROP TABLE IF EXISTS organizations CASCADE"))
                conn.execute(text("DROP TABLE IF EXISTS alembic_version CASCADE"))
                conn.execute(text("DROP TYPE IF EXISTS user_role CASCADE"))

            # 1. Upgrade head
            command.upgrade(cfg, "head")

            with engine.connect() as conn:
                inspector = cast(PGInspector, inspect(conn))
                tables = set(inspector.get_table_names())
                assert {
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
                    "alembic_version",
                } <= tables

                version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                assert version == "0009"

                enums = {e["name"]: e["labels"] for e in inspector.get_enums()}
                assert enums.get("user_role") == ["ADMIN", "SRE_LEAD", "OPERATOR", "VIEWER"]

                # Zero schema drift vs SQLAlchemy Base.metadata
                mc = MigrationContext.configure(conn)
                diffs = compare_metadata(mc, Base.metadata)
                assert diffs == []

            # 2. Idempotency: re-running upgrade head succeeds with no errors
            command.upgrade(cfg, "head")

            # 3. Downgrade to base
            command.downgrade(cfg, "base")

            with engine.connect() as conn:
                inspector = cast(PGInspector, inspect(conn))
                remaining_tables = set(inspector.get_table_names())
                assert "users" not in remaining_tables
                assert "organizations" not in remaining_tables
                assert "user_sessions" not in remaining_tables
                enums_after_down = {e["name"] for e in inspector.get_enums()}
                assert "user_role" not in enums_after_down

            # 4. Re-upgrade head after downgrade
            command.upgrade(cfg, "head")
            with engine.connect() as conn:
                assert set(inspect(conn).get_table_names()) >= {
                    "organizations",
                    "users",
                    "alembic_version",
                }

            # Restore clean base state in test DB
            command.downgrade(cfg, "base")
        finally:
            engine.dispose()
