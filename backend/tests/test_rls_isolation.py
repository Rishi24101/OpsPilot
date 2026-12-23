"""
OpsPilot – Multi-Tenant RLS & Isolation Security Tests
=======================================================
Verifies:
  - Transaction-scoped tenant context & auth-lookup guards
  - Migration 0002 FORCE ROW LEVEL SECURITY + NOBYPASSRLS SQL policies
  - Live PostgreSQL RLS enforcement under restricted role ``opspilot_app``
    (skips cleanly if PostgreSQL is unreachable locally):
      * Missing tenant context returns 0 rows and rejects cross-org inserts
      * Org A context cannot read or mutate Org B users or organizations
      * Connection pool checkout after Org A does not leak state to Org B
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import get_settings
from app.core.exceptions import DatabaseError
from app.db.session import (
    create_async_db_engine,
    create_session_factory,
    set_auth_lookup_context,
    set_tenant_context,
)
from app.models.anomaly import AnomalyEvent, AnomalyMonitor
from app.models.incident import Incident, IncidentEvent, IncidentHistory
from app.models.telemetry import TelemetryService
from app.schemas.anomaly import SIGNALS, DetectionConfig, FeatureWindow
from app.workers.tasks_anomaly import apply_windows
from app.workers.tasks_incident import ingest
from tests.test_migrations import ALEMBIC_DIR, ALEMBIC_INI_PATH


def verify_anomaly_isolation_and_lifecycle(engine: Engine, org_a: UUID, org_b: UUID) -> None:
    service_a = uuid4()
    config = DetectionConfig(enabled=True, persistence=1, recovery_windows=1, cooldown_windows=1)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with Session(engine) as db, db.begin():
        db.execute(text("SET LOCAL ROLE opspilot_app"))
        db.execute(text("SELECT set_config('app.current_org_id', :org, true)"), {"org": str(org_a)})
        db.add(
            TelemetryService(
                id=service_a, organization_id=org_a, name="order", environment="development"
            )
        )
        db.flush()
        monitor = AnomalyMonitor(
            organization_id=org_a,
            service_id=service_a,
            minutes=1,
            config=config.model_dump(mode="json"),
        )
        db.add(monitor)
        db.flush()
        for index, rate in enumerate((0.1, 0.8, 0.0, 0.1), 1):
            end = start + timedelta(minutes=index)
            values = dict.fromkeys(SIGNALS, 0.01)
            values["error_rate"] = rate
            item = FeatureWindow(end=end, coverage=1, values=values)
            assert apply_windows(db, monitor, None, [item], end) == 1
            assert apply_windows(db, monitor, None, [item], end) == 0
            db.flush()
        events = db.scalars(select(AnomalyEvent).order_by(AnomalyEvent.window_end)).all()
        assert len(events) == 2 and events[0].occurrences == 2
        assert events[0].recovered_at == start + timedelta(minutes=3)
        assert [entry["type"] for entry in events[0].evidence["transitions"]] == [
            "new",
            "changed_severity",
            "recovered",
        ]
        assert events[1].transition == "repeated"
        first_anomaly_id = events[0].id
    incident_id = ingest(str(org_a), str(first_anomaly_id))
    assert incident_id == ingest(str(org_a), str(first_anomaly_id))
    with Session(engine) as db, db.begin():
        db.execute(text("SET LOCAL ROLE opspilot_app"))
        db.execute(text("SELECT set_config('app.current_org_id', :org, true)"), {"org": str(org_a)})
        burst = []
        for _ in range(50):
            event = AnomalyEvent(
                organization_id=org_a,
                service_id=service_a,
                minutes=1,
                fingerprint=uuid4(),
                detected_at=datetime.now(UTC),
                window_start=start + timedelta(minutes=1),
                window_end=start + timedelta(minutes=2),
                last_seen_at=start + timedelta(minutes=2),
                recovered_at=start + timedelta(minutes=3),
                severity="critical",
                transition="recovered",
                method="rule",
                occurrences=1,
                snapshot={"values": {"error_rate": 0.3}},
                violations=[],
                evidence={},
            )
            db.add(event)
            burst.append(event)
        db.flush()
        burst_ids = [event.id for event in burst]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda event_id: ingest(str(org_a), str(event_id)), burst_ids))
    assert set(results) == {incident_id}
    with Session(engine) as db, db.begin():
        db.execute(text("SET LOCAL ROLE opspilot_app"))
        db.execute(text("SELECT set_config('app.current_org_id', :org, true)"), {"org": str(org_a)})
        assert len(db.scalars(select(Incident)).all()) == 1
        assert len(db.scalars(select(IncidentEvent)).all()) == 51
        assert len(db.scalars(select(IncidentHistory)).all()) == 1
    with Session(engine) as db, db.begin():
        db.execute(text("SET LOCAL ROLE opspilot_app"))
        db.execute(text("SELECT set_config('app.current_org_id', :org, true)"), {"org": str(org_b)})
        assert db.scalars(select(AnomalyEvent)).all() == []
        assert db.scalars(select(Incident)).all() == []
        assert db.get(AnomalyMonitor, (org_a, service_a, 1)) is None
    with pytest.raises(IntegrityError), Session(engine) as db, db.begin():
        db.execute(text("SET LOCAL ROLE opspilot_app"))
        db.execute(text("SELECT set_config('app.current_org_id', :org, true)"), {"org": str(org_b)})
        db.add(
            AnomalyMonitor(
                organization_id=org_b,
                service_id=service_a,
                minutes=1,
                config=config.model_dump(mode="json"),
            )
        )
        db.flush()


class TestAuthLookupAndTenantGuards:
    """Verify transaction-local GUC helper validation."""

    async def test_set_auth_lookup_context_requires_active_transaction(self) -> None:
        session = AsyncMock(spec=AsyncSession)
        session.in_transaction.return_value = False
        with pytest.raises(DatabaseError, match="active transaction"):
            await set_auth_lookup_context(session, "user@example.com")

    async def test_set_auth_lookup_context_rejects_invalid_email(self) -> None:
        session = AsyncMock(spec=AsyncSession)
        session.in_transaction.return_value = True
        with pytest.raises(DatabaseError, match="Invalid email"):
            await set_auth_lookup_context(session, "invalid")

    async def test_set_auth_lookup_context_sets_local_guc(self) -> None:
        session = AsyncMock(spec=AsyncSession)
        session.in_transaction.return_value = True
        await set_auth_lookup_context(session, "  Alice@Example.COM ")

        sql_arg, params_arg = session.execute.call_args.args
        assert "set_config('app.auth_lookup_email', :email, true)" in str(sql_arg)
        assert params_arg == {"email": "alice@example.com"}


class TestLivePostgreSQLRLSEnforcement:
    """
    Executes true PostgreSQL RLS isolation assertions against TEST_DATABASE_URL
    acting as the restricted ``opspilot_app`` role (NOBYPASSRLS).
    """

    async def test_rls_blocks_missing_context_and_cross_tenant_queries(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        test_async_url = os.environ.get("TEST_DATABASE_URL")
        assert test_async_url and test_async_url != os.environ.get("DATABASE_URL")

        monkeypatch.setenv("APP_ENV", "test")
        get_settings.cache_clear()
        sync_test_url = get_settings().sync_database_url

        sync_engine = create_engine(sync_test_url)
        try:
            try:
                with sync_engine.connect() as probe:
                    probe.execute(text("SELECT 1"))
            except OperationalError:
                pytest.skip(
                    "Live PostgreSQL not reachable at TEST_DATABASE_URL; "
                    "skipping live PostgreSQL RLS isolation tests."
                )

            cfg = Config(str(ALEMBIC_INI_PATH))
            cfg.set_main_option("script_location", str(ALEMBIC_DIR))

            with sync_engine.begin() as conn:
                conn.execute(
                    text(
                        "DROP TABLE IF EXISTS incident_notifications, incident_correlations, incident_comments, incident_history, incident_events, incidents, service_dependencies CASCADE"
                    )
                )
                conn.execute(
                    text("DROP TABLE IF EXISTS anomaly_events, anomaly_models, anomaly_monitors")
                )
                conn.execute(text("DROP TABLE IF EXISTS telemetry_deployments, telemetry_services"))
                conn.execute(text("DROP TABLE IF EXISTS user_sessions"))
                conn.execute(text("DROP TABLE IF EXISTS users CASCADE"))
                conn.execute(text("DROP TABLE IF EXISTS organizations CASCADE"))
                conn.execute(text("DROP TABLE IF EXISTS alembic_version CASCADE"))
                conn.execute(text("DROP TYPE IF EXISTS user_role CASCADE"))

            command.upgrade(cfg, "head")

            async_engine = create_async_db_engine(database_url=test_async_url)
            try:
                factory = create_session_factory(async_engine)
                org_a = uuid4()
                org_b = uuid4()

                # Insert Org A + User A and Org B + User B under respective tenant contexts
                async with factory() as session, session.begin():
                    await session.execute(text("SET LOCAL ROLE opspilot_app"))
                    await set_tenant_context(session, org_a)
                    await session.execute(
                        text("INSERT INTO organizations (id, name) VALUES (:id, 'Org A')"),
                        {"id": org_a},
                    )
                    await session.execute(
                        text(
                            "INSERT INTO users (organization_id, full_name, email, password_hash, role) "
                            "VALUES (:org_id, 'User A', 'usera@orga.test', 'hash_a', 'ADMIN')"
                        ),
                        {"org_id": org_a},
                    )

                async with factory() as session, session.begin():
                    await session.execute(text("SET LOCAL ROLE opspilot_app"))
                    await set_tenant_context(session, org_b)
                    await session.execute(
                        text("INSERT INTO organizations (id, name) VALUES (:id, 'Org B')"),
                        {"id": org_b},
                    )
                    await session.execute(
                        text(
                            "INSERT INTO users (organization_id, full_name, email, password_hash, role) "
                            "VALUES (:org_id, 'User B', 'userb@orgb.test', 'hash_b', 'VIEWER')"
                        ),
                        {"org_id": org_b},
                    )

                # 1. Missing tenant context under opspilot_app fails closed (0 rows)
                async with factory() as session, session.begin():
                    await session.execute(text("SET LOCAL ROLE opspilot_app"))
                    rows = (await session.execute(text("SELECT id FROM users"))).all()
                    assert rows == []

                # 2. Org A tenant context only sees Org A users, never Org B users
                async with factory() as session, session.begin():
                    await session.execute(text("SET LOCAL ROLE opspilot_app"))
                    await set_tenant_context(session, org_a)
                    emails = (
                        (await session.execute(text("SELECT email FROM users"))).scalars().all()
                    )
                    assert emails == ["usera@orga.test"]

                # An email lookup is read-only, and a tenant cannot reference another user's ID.
                with sync_engine.connect() as conn:
                    user_b = conn.execute(
                        text("SELECT id FROM users WHERE organization_id = :org"),
                        {"org": org_b},
                    ).scalar_one()
                async with factory() as session, session.begin():
                    await session.execute(text("SET LOCAL ROLE opspilot_app"))
                    await session.execute(
                        text("SELECT set_config('app.auth_lookup_email', :email, true)"),
                        {"email": "userb@orgb.test"},
                    )
                    visible = await session.execute(text("SELECT id FROM users"))
                    assert visible.scalar_one() == user_b
                    deleted = await session.execute(text("DELETE FROM users RETURNING id"))
                    assert deleted.first() is None

                async with factory() as session:
                    with pytest.raises(IntegrityError, match="fk_user_sessions_tenant_user"):
                        async with session.begin():
                            await session.execute(text("SET LOCAL ROLE opspilot_app"))
                            await set_tenant_context(session, org_a)
                            await session.execute(
                                text(
                                    "INSERT INTO user_sessions "
                                    "(organization_id, user_id, token_digest, expires_at) "
                                    "VALUES (:org, :user_id, 'test-digest', now())"
                                ),
                                {"org": org_a, "user_id": user_b},
                            )

                # 3. Attempting to insert a user into Org B while scoped to Org A fails RLS WITH CHECK
                async with factory() as session:
                    with pytest.raises(ProgrammingError):
                        async with session.begin():
                            await session.execute(text("SET LOCAL ROLE opspilot_app"))
                            await set_tenant_context(session, org_a)
                            await session.execute(
                                text(
                                    "INSERT INTO users (organization_id, full_name, email, password_hash, role) "
                                    "VALUES (:org_id, 'Intruder', 'intruder@orgb.test', 'hash', 'ADMIN')"
                                ),
                                {"org_id": org_b},
                            )
                verify_anomaly_isolation_and_lifecycle(sync_engine, org_a, org_b)
            finally:
                await async_engine.dispose()
                command.downgrade(cfg, "base")
        finally:
            sync_engine.dispose()
