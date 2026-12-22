"""
OpsPilot – Async SQLAlchemy Engine, Session Factory & Tenant Context Groundwork
===============================================================================
Configures PostgreSQL connectivity using SQLAlchemy 2.x async APIs and
``asyncpg``.

Architecture Notes (Phase 00 / ADR-002 / ADR-004)
-------------------------------------------------
1. **Engine & Pool Separation:**
   The FastAPI process owns one ``AsyncEngine`` bound to the ASGI event loop,
   initialized during application lifespan and disposed on shutdown.
   Celery workers run in separate processes with their own lifecycles and must
   NEVER share this ``AsyncEngine`` or any ``AsyncSession`` across workers or
   requests.

2. **Session Lifecycle:**
   No global ``AsyncSession`` is ever created. ``async_sessionmaker`` creates a
   fresh ``AsyncSession`` per request via ``get_db()``, rolling back on error
   and closing deterministically in ``finally``.

3. **Tenant Isolation & Connection Pooling Groundwork:**
   In multi-tenant pooled PostgreSQL environments, session-level GUCs
   (``SET app.current_org_id = ...``) leak across tenants when connections return
   to the pool. OpsPilot prevents leakage through three layers:
     - **Transaction-scoped local setting:** ``set_tenant_context()`` requires an
       active transaction and uses ``SELECT set_config('app.current_org_id', :org_id, true)``,
       which is strictly scoped to the active transaction and auto-cleared on
       ``COMMIT`` or ``ROLLBACK``.
     - **Pool rollback on return:** ``pool_reset_on_return="rollback"`` ensures
       any uncommitted transaction (and its local settings) is rolled back before
       the connection re-enters the pool.
     - **Pool check-in reset hook:** A ``checkin`` listener issues ``RESET ALL``
       when a physical connection is safely returned inside an active greenlet
       context. (``RESET ALL`` is used rather than ``DISCARD ALL`` so ``asyncpg``'s
       prepared statement cache remains intact while clearing any custom GUCs.)

"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from uuid import UUID

import structlog
from sqlalchemy import event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import ConnectionPoolEntry
from sqlalchemy.util.concurrency import in_greenlet

from app.core.config import Settings, get_settings
from app.core.exceptions import DatabaseError
from app.schemas.common import DependencyStatus

logger = structlog.get_logger(__name__)

# Process-scoped singletons (never a global AsyncSession; only engine + factory).
_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def _install_pool_cleanup_hook(engine: AsyncEngine) -> None:
    """
    Attach a defense-in-depth connection pool check-in hook.

    When a connection returns to the pool inside a valid greenlet context,
    executes ``RESET ALL`` so any accidentally set session-level configuration
    (including custom GUCs such as ``app.current_org_id``) cannot leak to a
    subsequent request.
    """
    sync_engine = engine.sync_engine
    if getattr(sync_engine, "_opspilot_checkin_hook_installed", False):
        return

    @event.listens_for(sync_engine, "checkin")
    def _on_pool_checkin(dbapi_connection: object, connection_record: ConnectionPoolEntry) -> None:
        if dbapi_connection is None:
            return
        # During garbage-collection cleanup outside a greenlet, SQLAlchemy drops
        # or terminates the connection rather than returning it to the pool.
        if not in_greenlet():
            return
        raw_conn = getattr(dbapi_connection, "_connection", None)
        await_fn = getattr(dbapi_connection, "await_", None)
        if raw_conn is not None and callable(await_fn):
            try:
                await_fn(raw_conn.execute("RESET ALL"))
            except Exception as exc:
                connection_record.invalidate(exc)
                logger.warning(
                    "Failed to reset PostgreSQL session state on pool checkin",
                    error=type(exc).__name__,
                )

    setattr(sync_engine, "_opspilot_checkin_hook_installed", True)


def create_async_db_engine(
    database_url: str | None = None,
    *,
    settings: Settings | None = None,
) -> AsyncEngine:
    """
    Build a configured SQLAlchemy 2.x ``AsyncEngine`` for PostgreSQL/asyncpg.

    Important pool settings:
      - ``pool_pre_ping=True``: validates idle connections before checkout.
      - ``pool_size`` / ``max_overflow``: bounded per-worker connection counts.
      - ``pool_recycle``: periodically recycles connections to respect server limits.
      - ``pool_reset_on_return="rollback"``: guarantees uncommitted transactions
        and transaction-local GUCs are cleared on connection return.
    """
    active_settings = settings or get_settings()
    url = database_url or active_settings.async_database_url

    engine = create_async_engine(
        url,
        echo=active_settings.DEBUG,
        pool_size=active_settings.DB_POOL_SIZE,
        max_overflow=active_settings.DB_MAX_OVERFLOW,
        pool_pre_ping=active_settings.DB_POOL_PRE_PING,
        pool_recycle=active_settings.DB_POOL_RECYCLE,
        pool_reset_on_return="rollback",
    )
    _install_pool_cleanup_hook(engine)
    return engine


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """
    Build an ``async_sessionmaker`` bound to ``engine``.

    ``expire_on_commit=False`` avoids implicit synchronous attribute reloads
    after ``commit()`` in async endpoints, which would raise ``MissingGreenlet``.
    """
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


def init_db_engine(
    settings: Settings | None = None,
    *,
    database_url: str | None = None,
) -> AsyncEngine:
    """
    Initialize the module-level ``AsyncEngine`` and ``async_sessionmaker``.
    Idempotent unless already initialized; call ``dispose_db_engine()`` first
    if reinitializing with new settings.
    """
    global _engine, _session_factory

    if _engine is None:
        _engine = create_async_db_engine(database_url=database_url, settings=settings)
        _session_factory = create_session_factory(_engine)
        logger.info("Async database engine initialized")

    return _engine


def get_async_engine() -> AsyncEngine:
    """Return the active ``AsyncEngine``, lazily initializing if necessary."""
    if _engine is None:
        return init_db_engine()
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the active ``async_sessionmaker``, lazily initializing if needed."""
    if _session_factory is None:
        init_db_engine()
    assert _session_factory is not None
    return _session_factory


async def dispose_db_engine() -> None:
    """Dispose the active ``AsyncEngine`` and clear module references."""
    global _engine, _session_factory

    if _engine is not None:
        await _engine.dispose()
        logger.info("Async database engine disposed")
    _engine = None
    _session_factory = None


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    FastAPI dependency yielding one isolated ``AsyncSession`` per request.

    Lifecycle:
      1. Opens a fresh ``AsyncSession`` from ``get_session_factory()``.
      2. Yields the session to the endpoint/service (never shared concurrently).
      3. Rolls back any active transaction if an unhandled exception occurs,
         re-raising without swallowing the error.
      4. Deterministically closes the session in ``finally`` so connections
         always return cleanly to the pool.
    """
    session_factory = get_session_factory()
    async with session_factory() as session:
        try:
            yield session
        except Exception:
            if session.in_transaction():
                await session.rollback()
            raise
        finally:
            await session.close()


async def set_tenant_context(
    session: AsyncSession,
    organization_id: UUID | str,
) -> None:
    """
    Bind PostgreSQL transaction-local tenant context for future RLS policies.

    Uses ``set_config('app.current_org_id', :org_id, true)`` (equivalent to
    ``SET LOCAL`` while supporting safe parameterized bindings with asyncpg).

    Raises
    ------
    DatabaseError
        If no transaction is active on ``session`` or ``organization_id`` is not
        a valid UUID. Refusing to run outside an active transaction guarantees
        tenant context can never silently become session-wide.
    """
    if not session.in_transaction():
        raise DatabaseError("Tenant context must be set inside an active database transaction.")

    try:
        validated_org_id = str(UUID(str(organization_id)))
    except ValueError as exc:
        raise DatabaseError("Invalid organization identifier for tenant context.") from exc

    await session.execute(
        text("SELECT set_config('app.current_org_id', :org_id, true)"),
        {"org_id": validated_org_id},
    )


async def set_auth_lookup_context(
    session: AsyncSession,
    email: str,
) -> None:
    """
    Bind a strictly transaction-local email lookup GUC for pre-authentication
    queries (login and duplicate-email checks) under PostgreSQL FORCE RLS.

    PostgreSQL's ``users`` RLS policy permits matching ONLY the single row whose
    normalized email equals ``app.auth_lookup_email``. The setting is scoped to
    the active transaction (``is_local=true``) and automatically clears on
    commit or rollback.
    """
    if not session.in_transaction():
        raise DatabaseError(
            "Authentication lookup context must be set inside an active transaction."
        )

    cleaned = email.strip().lower()
    if not cleaned or "@" not in cleaned:
        raise DatabaseError("Invalid email address for authentication lookup context.")

    await session.execute(
        text("SELECT set_config('app.auth_lookup_email', :email, true)"),
        {"email": cleaned},
    )


async def verify_database_connection(engine: AsyncEngine | None = None) -> bool:
    """
    Execute ``SELECT 1`` against PostgreSQL to verify live connectivity.

    Logs underlying driver failures server-side without exposing credentials or
    raw SQL exceptions to callers. Raises ``DatabaseError`` on failure so errors
    are never silently swallowed.
    """
    target_engine = engine or get_async_engine()
    try:
        async with target_engine.connect() as connection:
            result = await connection.execute(text("SELECT 1"))
            value: object = result.scalar_one()
            return value == 1
    except (SQLAlchemyError, OSError) as exc:
        logger.error("PostgreSQL connectivity check failed", error=type(exc).__name__)
        raise DatabaseError("Unable to connect to PostgreSQL database.") from exc


async def check_postgresql_health(
    engine: AsyncEngine | None = None,
) -> DependencyStatus:
    """
    Reusable readiness helper returning a sanitized ``DependencyStatus`` for
    PostgreSQL without exposing raw database errors to HTTP clients.
    """
    try:
        ok = await verify_database_connection(engine=engine)
        if ok:
            return DependencyStatus(name="postgresql", status="ok")
        return DependencyStatus(
            name="postgresql",
            status="unavailable",
            detail="PostgreSQL connectivity check returned unexpected result.",
        )
    except DatabaseError:
        return DependencyStatus(
            name="postgresql",
            status="unavailable",
            detail="PostgreSQL database is unreachable.",
        )
