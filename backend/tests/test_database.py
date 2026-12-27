"""
OpsPilot – Step 2 Tests: Async Database Foundation
===================================================
Covers:
  - Database module imports and public exports
  - Declarative Base naming conventions and TimestampMixin behavior
  - Development vs test database configuration isolation
  - AsyncEngine creation, pool configuration, and pool check-in hook
  - async_sessionmaker configuration and non-shared per-request sessions
  - get_db() dependency lifecycle, rollback on error, and guaranteed cleanup
  - set_tenant_context() active-transaction guard and UUID validation
  - Database connectivity verification (unit tests + live Postgres integration test)

Live PostgreSQL integration tests target TEST_DATABASE_URL (never DATABASE_URL)
and skip cleanly if no PostgreSQL instance is reachable locally.
"""

from __future__ import annotations

import os
from datetime import UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import DateTime, Integer, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.pool import AsyncAdaptedQueuePool
from sqlalchemy.pool.base import ResetStyle

import app.db as db_pkg
from app.core.config import Settings
from app.core.exceptions import DatabaseError
from app.db import base as db_base
from app.db import session as db_session
from app.db.base import POSTGRES_NAMING_CONVENTION, Base, TimestampMixin
from app.db.session import (
    check_postgresql_health,
    create_async_db_engine,
    create_session_factory,
    dispose_db_engine,
    get_async_engine,
    get_db,
    get_session_factory,
    init_db_engine,
    set_tenant_context,
    verify_database_connection,
)

# ─────────────────────────────────────────────────────────────────────────────
# 1. Module Imports & Declarative Base
# ─────────────────────────────────────────────────────────────────────────────


class TestDatabaseFoundationStructure:
    """Verify database module structure, imports, and declarative base."""

    def test_public_exports_present(self) -> None:
        expected = {
            "POSTGRES_NAMING_CONVENTION",
            "Base",
            "TimestampMixin",
            "check_postgresql_health",
            "create_async_db_engine",
            "create_session_factory",
            "dispose_db_engine",
            "get_async_engine",
            "get_db",
            "get_session_factory",
            "init_db_engine",
            "set_tenant_context",
            "verify_database_connection",
        }
        assert expected.issubset(set(db_pkg.__all__))
        for symbol in expected:
            assert hasattr(db_pkg, symbol)

    def test_base_metadata_registers_current_tables(self) -> None:
        """All implemented tenant tables are registered for migration discovery."""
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
        assert hasattr(db_base, "Base")
        assert hasattr(db_base, "TimestampMixin")

    def test_base_metadata_uses_postgres_naming_convention(self) -> None:
        assert Base.metadata.naming_convention == POSTGRES_NAMING_CONVENTION
        for key in ("ix", "uq", "ck", "fk", "pk"):
            assert key in Base.metadata.naming_convention

    def test_timestamp_mixin_supports_sqlalchemy_2_typed_models(self) -> None:
        class _LocalBase(DeclarativeBase):
            metadata = Base.metadata.__class__(naming_convention=POSTGRES_NAMING_CONVENTION)

        class _SampleEntity(_LocalBase, TimestampMixin):
            __tablename__ = "sample_entities"
            id: Mapped[int] = mapped_column(Integer, primary_key=True)

        cols = _SampleEntity.__table__.columns
        assert "created_at" in cols
        assert "updated_at" in cols
        assert isinstance(cols["created_at"].type, DateTime)
        assert isinstance(cols["updated_at"].type, DateTime)
        assert cols["created_at"].type.timezone is True
        assert cols["updated_at"].type.timezone is True
        assert cols["created_at"].nullable is False
        assert cols["updated_at"].nullable is False
        default_dt = cols["created_at"].default.arg(SimpleNamespace())
        assert default_dt.tzinfo == UTC


# ─────────────────────────────────────────────────────────────────────────────
# 2. Configuration Separation (Development vs Test)
# ─────────────────────────────────────────────────────────────────────────────


class TestDatabaseConfigurationSeparation:
    """Ensure development and test database configurations remain isolated."""

    def test_development_env_uses_database_url(self) -> None:
        settings = Settings(
            APP_ENV="development",
            DATABASE_URL="postgresql://dev_user:dev_pw@localhost:5432/opspilot_dev",
            TEST_DATABASE_URL="postgresql://test_user:test_pw@localhost:5432/opspilot_test",
            JWT_SECRET_KEY="a" * 32,
        )
        assert (
            settings.async_database_url
            == "postgresql+asyncpg://dev_user:dev_pw@localhost:5432/opspilot_dev"
        )
        assert (
            settings.sync_database_url == "postgresql://dev_user:dev_pw@localhost:5432/opspilot_dev"
        )

    def test_test_env_uses_test_database_url_when_configured(self) -> None:
        settings = Settings(
            APP_ENV="test",
            DATABASE_URL="postgresql://dev_user:dev_pw@localhost:5432/opspilot_dev",
            TEST_DATABASE_URL="postgresql://test_user:test_pw@localhost:5432/opspilot_test",
            JWT_SECRET_KEY="a" * 32,
        )
        assert settings.is_test is True
        assert (
            settings.async_database_url
            == "postgresql+asyncpg://test_user:test_pw@localhost:5432/opspilot_test"
        )
        assert (
            settings.sync_database_url
            == "postgresql://test_user:test_pw@localhost:5432/opspilot_test"
        )

    def test_invalid_test_database_url_scheme_rejected(self) -> None:
        with pytest.raises(PydanticValidationError, match="TEST_DATABASE_URL"):
            Settings(
                APP_ENV="test",
                DATABASE_URL="postgresql://dev_user:dev_pw@localhost:5432/opspilot_dev",
                TEST_DATABASE_URL="sqlite:///./evil.db",
                JWT_SECRET_KEY="a" * 32,
            )


# ─────────────────────────────────────────────────────────────────────────────
# 3. Engine & Session Factory Initialization
# ─────────────────────────────────────────────────────────────────────────────


class TestEngineAndSessionFactory:
    """Verify AsyncEngine pooling settings, RLS checkin hook, and sessionmaker."""

    def test_create_async_db_engine_pool_configuration(self) -> None:
        settings = Settings(
            APP_ENV="test",
            DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/opspilot_dev",
            TEST_DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/opspilot_test",
            JWT_SECRET_KEY="a" * 32,
            DB_POOL_SIZE=12,
            DB_MAX_OVERFLOW=4,
            DB_POOL_PRE_PING=True,
            DB_POOL_RECYCLE=1800,
        )
        engine = create_async_db_engine(settings=settings)
        assert isinstance(engine, AsyncEngine)
        assert isinstance(engine.pool, AsyncAdaptedQueuePool)
        assert engine.pool.size() == 12
        assert engine.pool._max_overflow == 4
        assert engine.pool._pre_ping is True
        assert engine.pool._recycle == 1800
        assert engine.pool._reset_on_return is ResetStyle.reset_rollback
        assert getattr(engine.sync_engine, "_opspilot_checkin_hook_installed", False) is True
        assert str(engine.url.database) == "opspilot_test"

    async def test_pool_checkin_hook_resets_session_state_only_in_greenlet(self) -> None:
        settings = Settings(
            APP_ENV="test",
            DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/opspilot_dev",
            TEST_DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/opspilot_test",
            JWT_SECRET_KEY="a" * 32,
        )
        engine = create_async_db_engine(settings=settings)
        # Installing hook twice is idempotent
        db_session._install_pool_cleanup_hook(engine)

        raw_conn = MagicMock()
        raw_conn.execute.return_value = "CORO"
        fake_dbapi_conn = SimpleNamespace(_connection=raw_conn, await_=MagicMock())

        # Outside greenlet (e.g. GC cleanup): must not invoke await_
        with patch.object(db_session, "in_greenlet", return_value=False):
            engine.sync_engine.pool.dispatch.checkin(fake_dbapi_conn, None)
        fake_dbapi_conn.await_.assert_not_called()

        # Inside greenlet: executes RESET ALL via await_
        with patch.object(db_session, "in_greenlet", return_value=True):
            engine.sync_engine.pool.dispatch.checkin(fake_dbapi_conn, None)
        raw_conn.execute.assert_called_once_with("RESET ALL")
        fake_dbapi_conn.await_.assert_called_once_with("CORO")

        # If RESET ALL fails on a broken connection, warning is logged rather than crashing
        broken_conn = SimpleNamespace(
            _connection=raw_conn,
            await_=MagicMock(side_effect=RuntimeError("closed")),
        )
        record = MagicMock()
        with patch.object(db_session, "in_greenlet", return_value=True):
            engine.sync_engine.pool.dispatch.checkin(broken_conn, record)
        record.invalidate.assert_called_once()

        await engine.dispose()

    async def test_lazy_engine_and_session_factory_initialization(self) -> None:
        await dispose_db_engine()
        assert db_session._engine is None
        factory = get_session_factory()
        assert isinstance(factory, async_sessionmaker)
        assert db_session._engine is not None
        assert get_async_engine() is db_session._engine
        await dispose_db_engine()

    def test_create_session_factory_produces_distinct_async_sessions(self) -> None:
        settings = Settings(
            APP_ENV="test",
            DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/opspilot_dev",
            TEST_DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/opspilot_test",
            JWT_SECRET_KEY="a" * 32,
        )
        engine = create_async_db_engine(settings=settings)
        factory = create_session_factory(engine)
        assert isinstance(factory, async_sessionmaker)

        s1 = factory()
        s2 = factory()
        assert isinstance(s1, AsyncSession)
        assert isinstance(s2, AsyncSession)
        assert s1 is not s2

    async def test_init_and_dispose_db_engine_lifecycle(self) -> None:
        engine = init_db_engine()
        assert get_async_engine() is engine
        factory = get_session_factory()
        assert isinstance(factory, async_sessionmaker)

        await dispose_db_engine()
        assert db_session._engine is None
        assert db_session._session_factory is None


# ─────────────────────────────────────────────────────────────────────────────
# 4. Dependency Lifecycle & Session Cleanup
# ─────────────────────────────────────────────────────────────────────────────


class TestDatabaseDependencyLifecycle:
    """Verify FastAPI get_db dependency yields isolated sessions and cleans up."""

    async def test_get_db_yields_session_and_closes_on_success(self) -> None:
        mock_session = AsyncMock(spec=AsyncSession)
        mock_session.in_transaction.return_value = False

        ctx_manager = AsyncMock()
        ctx_manager.__aenter__.return_value = mock_session
        ctx_manager.__aexit__.return_value = False
        mock_factory = MagicMock(return_value=ctx_manager)

        with patch.object(db_session, "get_session_factory", return_value=mock_factory):
            gen = get_db()
            yielded = await anext(gen)
            assert yielded is mock_session
            with pytest.raises(StopAsyncIteration):
                await anext(gen)

        mock_session.rollback.assert_not_awaited()
        mock_session.close.assert_awaited_once()

    async def test_get_db_rolls_back_and_closes_on_exception(self) -> None:
        mock_session = AsyncMock(spec=AsyncSession)
        mock_session.in_transaction.return_value = True

        ctx_manager = AsyncMock()
        ctx_manager.__aenter__.return_value = mock_session
        ctx_manager.__aexit__.return_value = False
        mock_factory = MagicMock(return_value=ctx_manager)

        with patch.object(db_session, "get_session_factory", return_value=mock_factory):
            gen = get_db()
            yielded = await anext(gen)
            assert yielded is mock_session
            with pytest.raises(RuntimeError, match="simulated failure"):
                await gen.athrow(RuntimeError("simulated failure"))

        mock_session.rollback.assert_awaited_once()
        mock_session.close.assert_awaited_once()

    async def test_get_db_does_not_share_sessions_across_calls(self) -> None:
        s1 = AsyncMock(spec=AsyncSession)
        s2 = AsyncMock(spec=AsyncSession)
        s1.in_transaction.return_value = False
        s2.in_transaction.return_value = False

        def make_cm(session_obj: AsyncMock) -> AsyncMock:
            cm = AsyncMock()
            cm.__aenter__.return_value = session_obj
            cm.__aexit__.return_value = False
            return cm

        mock_factory = MagicMock(side_effect=[make_cm(s1), make_cm(s2)])
        with patch.object(db_session, "get_session_factory", return_value=mock_factory):
            g1 = get_db()
            g2 = get_db()
            y1 = await anext(g1)
            y2 = await anext(g2)
            assert y1 is not y2
            await g1.aclose()
            await g2.aclose()


# ─────────────────────────────────────────────────────────────────────────────
# 5. Tenant Isolation Groundwork
# ─────────────────────────────────────────────────────────────────────────────


class TestTenantContextGroundwork:
    """Verify transaction-scoped tenant context safety checks."""

    async def test_set_tenant_context_requires_active_transaction(self) -> None:
        mock_session = AsyncMock(spec=AsyncSession)
        mock_session.in_transaction.return_value = False

        with pytest.raises(DatabaseError, match="active database transaction"):
            await set_tenant_context(mock_session, uuid4())
        mock_session.execute.assert_not_awaited()

    async def test_set_tenant_context_rejects_invalid_uuid(self) -> None:
        mock_session = AsyncMock(spec=AsyncSession)
        mock_session.in_transaction.return_value = True

        with pytest.raises(DatabaseError, match="Invalid organization identifier"):
            await set_tenant_context(mock_session, "not-a-uuid'; DROP TABLE users;--")
        mock_session.execute.assert_not_awaited()

    async def test_set_tenant_context_executes_local_set_config(self) -> None:
        mock_session = AsyncMock(spec=AsyncSession)
        mock_session.in_transaction.return_value = True
        org_id = uuid4()

        await set_tenant_context(mock_session, org_id)

        mock_session.execute.assert_awaited_once()
        sql_arg, params_arg = mock_session.execute.call_args.args
        assert "set_config('app.current_org_id', :org_id, true)" in str(sql_arg)
        assert params_arg == {"org_id": str(org_id)}


# ─────────────────────────────────────────────────────────────────────────────
# 6. Connectivity Verification & Error Handling
# ─────────────────────────────────────────────────────────────────────────────


class TestConnectivityVerification:
    """Verify SELECT 1 connectivity logic and sanitized health reporting."""

    async def test_verify_database_connection_returns_true_on_select_1(self) -> None:
        mock_result = MagicMock()
        mock_result.scalar_one.return_value = 1
        mock_conn = AsyncMock()
        mock_conn.execute.return_value = mock_result

        conn_cm = AsyncMock()
        conn_cm.__aenter__.return_value = mock_conn
        conn_cm.__aexit__.return_value = False

        mock_engine = MagicMock(spec=AsyncEngine)
        mock_engine.connect.return_value = conn_cm

        assert await verify_database_connection(engine=mock_engine) is True
        executed_sql = str(mock_conn.execute.call_args.args[0])
        assert executed_sql.strip().upper() == "SELECT 1"

    async def test_verify_database_connection_raises_sanitized_database_error(self) -> None:
        mock_engine = MagicMock(spec=AsyncEngine)
        mock_engine.connect.side_effect = OperationalError(
            "SELECT 1", {}, Exception("password authentication failed for secret_user")
        )

        with pytest.raises(DatabaseError) as exc_info:
            await verify_database_connection(engine=mock_engine)

        # Must not leak credentials or driver exception details to caller
        assert "secret_user" not in str(exc_info.value)
        assert "password" not in str(exc_info.value)

    async def test_check_postgresql_health_reports_ok_and_unavailable(self) -> None:
        mock_result = MagicMock()
        mock_result.scalar_one.return_value = 1
        mock_conn = AsyncMock()
        mock_conn.execute.return_value = mock_result
        conn_cm = AsyncMock()
        conn_cm.__aenter__.return_value = mock_conn
        conn_cm.__aexit__.return_value = False
        ok_engine = MagicMock(spec=AsyncEngine)
        ok_engine.connect.return_value = conn_cm

        ok_status = await check_postgresql_health(engine=ok_engine)
        assert ok_status.name == "postgresql"
        assert ok_status.status == "ok"

        bad_engine = MagicMock(spec=AsyncEngine)
        bad_engine.connect.side_effect = OSError("connection refused")
        bad_status = await check_postgresql_health(engine=bad_engine)
        assert bad_status.name == "postgresql"
        assert bad_status.status == "unavailable"
        assert bad_status.detail == "PostgreSQL database is unreachable."

        unexpected_result = MagicMock()
        unexpected_result.scalar_one.return_value = 0
        unexpected_conn = AsyncMock()
        unexpected_conn.execute.return_value = unexpected_result
        unexpected_cm = AsyncMock()
        unexpected_cm.__aenter__.return_value = unexpected_conn
        unexpected_cm.__aexit__.return_value = False
        weird_engine = MagicMock(spec=AsyncEngine)
        weird_engine.connect.return_value = unexpected_cm
        weird_status = await check_postgresql_health(engine=weird_engine)
        assert weird_status.status == "unavailable"


# ─────────────────────────────────────────────────────────────────────────────
# 7. Live PostgreSQL Integration Verification (Uses TEST_DATABASE_URL Only)
# ─────────────────────────────────────────────────────────────────────────────


class TestLivePostgreSQLConnectivity:
    """
    Executes real queries against an isolated PostgreSQL instance configured
    via TEST_DATABASE_URL. Skips cleanly if PostgreSQL is not running locally.
    """

    async def test_live_postgres_select_1_and_tenant_guc_isolation(self) -> None:
        test_url = os.environ.get("TEST_DATABASE_URL")
        assert test_url, "TEST_DATABASE_URL must be configured for test isolation."
        assert test_url != os.environ.get(
            "DATABASE_URL"
        ), "TEST_DATABASE_URL must never match development DATABASE_URL."

        engine = create_async_db_engine(database_url=test_url)
        try:
            try:
                connected = await verify_database_connection(engine=engine)
            except DatabaseError:
                pytest.skip(
                    "Live PostgreSQL not reachable at TEST_DATABASE_URL; "
                    "skipping real DB round-trip test."
                )

            assert connected is True
            factory = create_session_factory(engine)
            org_id = uuid4()

            async with factory() as session, session.begin():
                await set_tenant_context(session, org_id)
                row = await session.execute(
                    text("SELECT current_setting('app.current_org_id', true)")
                )
                assert row.scalar_one() == str(org_id)

            # New session/transaction from the pool must not retain prior tenant GUC
            async with factory() as next_session, next_session.begin():
                row = await next_session.execute(
                    text("SELECT current_setting('app.current_org_id', true)")
                )
                assert row.scalar_one() in (None, "")
        finally:
            await engine.dispose()
