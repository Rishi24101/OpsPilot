"""
OpsPilot – Isolated Worker Database Session Management
=======================================================
Celery workers execute in separate OS processes outside FastAPI's ASGI event
loop and MUST NEVER share FastAPI's ``AsyncEngine`` or request ``AsyncSession``.

This module provides a dedicated synchronous SQLAlchemy ``Engine`` and
``Session`` factory for Celery tasks using ``settings.sync_database_url`` and
``NullPool`` (clean per-task connection closure + zero event-loop coupling).
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import Engine, create_engine, pool, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.exceptions import DatabaseError

_worker_engine: Engine | None = None
_worker_session_factory: sessionmaker[Session] | None = None


def get_worker_engine(settings: Settings | None = None) -> Engine:
    """Return the worker-process synchronous SQLAlchemy Engine."""
    global _worker_engine, _worker_session_factory
    if _worker_engine is None:
        active_settings = settings or get_settings()
        # Use runtime application role URL converted to synchronous psycopg2 driver
        # (respects TEST_DATABASE_URL when APP_ENV=test).
        sync_app_url = active_settings.async_database_url.replace(
            "postgresql+asyncpg://", "postgresql://", 1
        )
        _worker_engine = create_engine(
            sync_app_url,
            poolclass=pool.NullPool,
            pool_pre_ping=True,
        )
        _worker_session_factory = sessionmaker(
            bind=_worker_engine,
            class_=Session,
            expire_on_commit=False,
            autoflush=False,
        )
    return _worker_engine


def dispose_worker_engine() -> None:
    """Dispose the worker-process SQLAlchemy Engine."""
    global _worker_engine, _worker_session_factory
    if _worker_engine is not None:
        _worker_engine.dispose()
    _worker_engine = None
    _worker_session_factory = None


@contextmanager
def get_worker_db_session(
    *,
    organization_id: UUID | str | None = None,
) -> Generator[Session, None, None]:
    """
    Context manager providing an isolated worker ``Session`` inside an explicit
    transaction, optionally binding transaction-local PostgreSQL RLS tenant context.
    """
    if _worker_session_factory is None:
        get_worker_engine()
    assert _worker_session_factory is not None

    with _worker_session_factory() as session:
        try:
            with session.begin():
                if organization_id is not None:
                    try:
                        validated = str(UUID(str(organization_id)))
                    except ValueError as exc:
                        raise DatabaseError(
                            "Invalid organization identifier for worker tenant context."
                        ) from exc
                    session.execute(
                        text("SELECT set_config('app.current_org_id', :org_id, true)"),
                        {"org_id": validated},
                    )
                yield session
        except Exception:
            if session.in_transaction():
                session.rollback()
            raise
        finally:
            session.close()
