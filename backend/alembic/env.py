"""
OpsPilot – Alembic Migration Environment
=========================================
Migration Connection Strategy
-----------------------------
OpsPilot's FastAPI application accesses PostgreSQL asynchronously using
``asyncpg`` (``postgresql+asyncpg://``). For schema migrations, Alembic uses a
**synchronous PostgreSQL connection** (``psycopg2-binary`` via
``settings.sync_database_url`` -> ``postgresql://``) for three reasons:
  1. DDL schema changes run sequentially in an explicit transaction outside the
     API server's event loop, avoiding async greenlet adapter complexity in CLI
     and CI/CD jobs.
  2. Synchronous ``NullPool`` connections close deterministically when each CLI
     migration run completes.
  3. ``settings.sync_database_url`` automatically honors ``APP_ENV=test`` and
     ``TEST_DATABASE_URL``, keeping dev and test migrations cleanly separated.

Credentials are NEVER hardcoded here or in ``alembic.ini``; they are loaded at
runtime exclusively from Pydantic Settings (``app.core.config.get_settings()``).
"""

from __future__ import annotations

from logging.config import fileConfig

from sqlalchemy import create_engine, pool

# Register all ORM models onto Base.metadata before autogenerate evaluation.
import app.models  # noqa: F401
from alembic import context
from app.core.config import get_settings
from app.db.base import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def get_migration_database_url() -> str:
    """
    Resolve the synchronous PostgreSQL URL from environment-backed Settings.

    Avoids passing URLs through ``config.set_main_option`` so special
    characters like ``%`` in database passwords never trigger ConfigParser
    interpolation errors.
    """
    configured_url = config.get_main_option("sqlalchemy.url")
    if configured_url:
        return configured_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    return get_settings().sync_database_url


def run_migrations_offline() -> None:
    """
    Run migrations in 'offline' mode (--sql).

    Configures the Alembic context with the PostgreSQL dialect/URL only,
    emitting compiled SQL DDL without opening a live database connection.
    """
    url = get_migration_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """
    Run migrations in 'online' mode using a synchronous NullPool engine.

    Supports pre-configured connections passed via ``config.attributes["connection"]``
    (useful for isolated programmatic test harnesses) as well as standard CLI
    runs backed by ``get_migration_database_url()``.
    """
    existing_connection = config.attributes.get("connection")
    if existing_connection is not None:
        context.configure(
            connection=existing_connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    connectable = create_engine(
        get_migration_database_url(),
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
