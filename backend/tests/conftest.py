"""
OpsPilot – Test Configuration & Shared Fixtures (Step 1)
=========================================================
Configures the test environment before any application module is imported.
Provides reusable fixtures available to all test modules.

Environment Isolation
---------------------
Environment variables are set via os.environ BEFORE any application import.
This is critical because app/main.py calls create_application() at import
time, which calls get_settings(). If the env vars are not set first, the
Settings validator raises a ValidationError before any test can run.

The variables set here use fake-but-valid values:
  - DATABASE_URL: valid asyncpg URL syntax (no real DB needed for Step 1)
  - JWT_SECRET_KEY: valid length string (no JWT operations in Step 1)

Test Database Isolation (Step 2+)
----------------------------------
When database integration tests are added in Step 2, a separate
TEST_DATABASE_URL pointing to an isolated opspilot_test database will be
used. Tests will never touch the development database.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator

import pytest

# ─────────────────────────────────────────────────────────────────────────────
# Set required env vars BEFORE any application import.
# os.environ.setdefault only sets the variable if it is not already present,
# allowing individual tests or CI environments to override them.
# ─────────────────────────────────────────────────────────────────────────────
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://opspilot_test:test_password@localhost:5432/opspilot_dev_placeholder",
)
os.environ.setdefault(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://opspilot_test:test_password@localhost:5432/opspilot_test",
)
os.environ.setdefault(
    "JWT_SECRET_KEY",
    # Minimum 32 chars even in development to pass the production guard test
    "test-secret-key-for-ci-must-be-at-least-32-characters-long!!",
)
os.environ.setdefault("APP_ENV", "development")
os.environ["OPSPILOT_DEBUG"] = "false"
os.environ.setdefault("LOG_LEVEL", "WARNING")  # Suppress logs during tests


# ─────────────────────────────────────────────────────────────────────────────
# Application imports (after env vars are set)
# ─────────────────────────────────────────────────────────────────────────────
from app.core.config import get_settings  # noqa: E402
from app.core.redis import close_redis_client  # noqa: E402
from app.db.session import dispose_db_engine  # noqa: E402

# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def reset_settings_cache() -> Iterator[None]:
    """
    Clear the lru_cache on get_settings() before and after every test.

    This ensures that:
    1. Environment variable overrides set within a test take effect immediately.
    2. Stale cached Settings from one test do not leak into the next.

    Usage in a test:
        def test_something(monkeypatch):
            monkeypatch.setenv("LOG_LEVEL", "DEBUG")
            get_settings.cache_clear()      # Manual clear needed if not using this fixture
            settings = get_settings()
            assert settings.LOG_LEVEL == "DEBUG"
    """
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
async def cleanup_db_engine() -> AsyncIterator[None]:
    """Dispose process-level AsyncEngine and Redis client created during a test."""
    yield
    await close_redis_client()
    await dispose_db_engine()
