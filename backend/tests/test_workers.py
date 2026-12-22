"""
OpsPilot – Redis & Celery Foundation Tests
===========================================
Verifies:
  - Celery configuration (Redis broker/backend, JSON-only serialization, queues, timeouts)
  - Isolated synchronous worker DB session management (never sharing FastAPI AsyncSession)
  - Idempotent demonstration task execution (`demo_ping.apply()`)
  - Worker ping verification & Redis health check helper (with live Redis test skipping cleanly if offline)
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.exceptions import DatabaseError, ExternalServiceError
from app.core.redis import check_redis_health, verify_redis_connection
from app.workers.celery_app import celery_app
from app.workers.db import dispose_worker_engine, get_worker_db_session, get_worker_engine
from app.workers.tasks_demo import demo_ping, verify_celery_worker


class TestCeleryConfigurationAndExecution:
    """Verify Celery configuration, queue routing, and idempotent demo task."""

    def test_celery_config_enforces_redis_and_json_safety(self) -> None:
        assert celery_app.conf.broker_url.startswith("redis://")
        assert celery_app.conf.result_backend.startswith("redis://")
        assert celery_app.conf.task_serializer == "json"
        assert celery_app.conf.result_serializer == "json"
        assert celery_app.conf.accept_content == ["json"]
        assert celery_app.conf.enable_utc is True
        assert celery_app.conf.task_acks_late is True
        assert celery_app.conf.task_reject_on_worker_lost is True
        assert celery_app.conf.task_time_limit == 120
        assert celery_app.conf.task_soft_time_limit == 90

        routes = celery_app.conf.task_routes
        assert routes["app.workers.tasks_demo.*"]["queue"] == "default"
        router = celery_app.amqp.router
        for task, queue in (
            ("tasks_telemetry.ingest", "telemetry_ingest"),
            ("tasks_investigation.high_priority", "investigation_high"),
            ("tasks_investigation.standard", "investigation_default"),
            ("tasks_remediation.execute", "remediation_exec"),
        ):
            assert router.route({}, f"app.workers.{task}")["queue"].name == queue

    def test_demo_ping_task_executes_idempotently(self) -> None:
        res1 = demo_ping.apply(kwargs={"echo": "hello", "correlation_id": "corr-1"}).get()
        res2 = demo_ping.apply(kwargs={"echo": "hello", "correlation_id": "corr-1"}).get()

        assert res1["status"] == "ok"
        assert res1["echo"] == "hello"
        assert res1["correlation_id"] == "corr-1"
        assert res2["status"] == "ok"
        assert res2["echo"] == "hello"
        assert "timestamp" in res1

    def test_verify_celery_worker_success_and_failure(self) -> None:
        with patch.object(
            celery_app.control, "ping", return_value=[{"celery@worker": {"ok": "pong"}}]
        ):
            res = verify_celery_worker()
            assert res["status"] == "ok"

        with (
            patch.object(celery_app.control, "ping", return_value=[]),
            pytest.raises(ExternalServiceError, match="No active Celery workers"),
        ):
            verify_celery_worker()


class TestWorkerDatabaseIsolation:
    """Verify worker DB helper is independent of FastAPI AsyncSession."""

    def test_worker_engine_uses_sync_driver_and_null_pool(self) -> None:
        dispose_worker_engine()
        engine = get_worker_engine()
        assert "asyncpg" not in str(engine.url)
        assert engine.pool.__class__.__name__ == "NullPool"
        dispose_worker_engine()

    def test_worker_session_rejects_invalid_tenant_uuid(self) -> None:
        fake_session = MagicMock()
        fake_session.__enter__.return_value = fake_session
        fake_session.__exit__.return_value = False
        fake_session.in_transaction.return_value = False
        begin_cm = MagicMock()
        begin_cm.__enter__.return_value = None
        begin_cm.__exit__.return_value = False
        fake_session.begin.return_value = begin_cm
        fake_factory = MagicMock(return_value=fake_session)

        with (
            patch("app.workers.db._worker_session_factory", fake_factory),
            pytest.raises(DatabaseError, match="Invalid organization identifier"),
            get_worker_db_session(organization_id="bad-uuid"),
        ):
            pass

    def test_worker_session_binds_local_tenant_context(self) -> None:
        fake_session = MagicMock()
        fake_session.__enter__.return_value = fake_session
        fake_session.__exit__.return_value = False
        fake_session.in_transaction.return_value = True
        begin_cm = MagicMock()
        begin_cm.__enter__.return_value = None
        begin_cm.__exit__.return_value = False
        fake_session.begin.return_value = begin_cm
        fake_factory = MagicMock(return_value=fake_session)
        org_id = uuid4()

        with (
            patch("app.workers.db._worker_session_factory", fake_factory),
            get_worker_db_session(organization_id=org_id) as sess,
        ):
            assert sess is fake_session

        sql_arg, params_arg = fake_session.execute.call_args.args
        assert "set_config('app.current_org_id', :org_id, true)" in str(sql_arg)
        assert params_arg == {"org_id": str(org_id)}
        fake_session.close.assert_called_once()


class TestRedisHealthCheck:
    """Verify Redis health probe handling and live optional check."""

    async def test_check_redis_health_ok_and_unavailable(self) -> None:
        ok_client = AsyncMock()
        ok_client.ping.return_value = True
        status_ok = await check_redis_health(client=ok_client)
        assert status_ok.name == "redis"
        assert status_ok.status == "ok"

        down_client = AsyncMock()
        down_client.ping.side_effect = RedisConnectionError(
            "redis://:secret@localhost:6379/0 refused"
        )
        status_down = await check_redis_health(client=down_client)
        assert status_down.status == "unavailable"
        assert "secret" not in (status_down.detail or "")

    async def test_live_redis_connectivity_or_skip(self) -> None:
        try:
            assert await verify_redis_connection() is True
        except ExternalServiceError:
            pytest.skip(
                "Local Redis server not running at REDIS_URL; skipping live Redis PING test."
            )
