"""Independent service pools and transactional, ordered SQL migrations."""

from __future__ import annotations

import json
import os
from pathlib import Path

import asyncpg  # type: ignore[import-untyped]


async def _init_connection(connection: asyncpg.Connection) -> None:
    await connection.set_type_codec(
        "jsonb", schema="pg_catalog", encoder=json.dumps, decoder=json.loads
    )


async def open_pool(service: str) -> asyncpg.Pool:
    pool = await asyncpg.create_pool(
        host=os.environ["TARGET_DB_HOST"],
        database=os.environ["TARGET_DB_NAME"],
        user=os.environ["TARGET_DB_USER"],
        password=os.environ["TARGET_DB_PASSWORD"],
        min_size=1,
        max_size=8,
        timeout=3,
        command_timeout=2,
        init=_init_connection,
        server_settings={"application_name": f"opspilot-target-{service}"},
    )
    try:
        await migrate(pool, service)
    except BaseException:
        await pool.close()
        raise
    return pool


async def migrate(pool: asyncpg.Pool, service: str) -> None:
    directory = Path(__file__).resolve().parent / "migrations" / service
    scripts = sorted(directory.glob("*.sql"))
    if not scripts:
        raise RuntimeError("No schema migrations found.")
    async with pool.acquire(timeout=3) as db, db.transaction():
        await db.execute("SELECT pg_advisory_xact_lock(70201)")
        await db.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                version text PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT now()
            )""")
        applied = {
            row["version"] for row in await db.fetch("SELECT version FROM schema_migrations")
        }
        if applied.difference(script.name for script in scripts):
            raise RuntimeError("Database migration history does not match the service image.")
        for script in scripts:
            if script.name not in applied:
                await db.execute(script.read_text(encoding="utf-8"))
                await db.execute("INSERT INTO schema_migrations VALUES ($1, now())", script.name)
