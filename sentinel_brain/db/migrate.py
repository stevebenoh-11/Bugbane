"""Run Alembic migrations programmatically (brain startup, tests).

Both functions are synchronous and drive an async engine with `asyncio.run`, so they must not be
called from a thread that is already running an event loop. From async code use
`await asyncio.to_thread(upgrade_to_head, url)`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Connection

from sentinel_brain.db.session import create_engine

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def alembic_config(url: str) -> Config:
    """Alembic Config located relative to this package (never the CWD), pointing at `url`."""
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    # ConfigParser interpolation: a literal '%' (URL-encoded password) must be doubled.
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    # Don't let alembic's fileConfig() reconfigure the brain's logging.
    cfg.attributes["configure_logger"] = False
    return cfg


def _ensure_no_running_loop(func: str) -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise RuntimeError(
        f"{func}() is blocking and runs its own event loop; "
        f"call it via `await asyncio.to_thread({func}, url)`"
    )


async def _with_connection[T](url: str, fn: Callable[[Connection], T]) -> T:
    engine = create_engine(url)
    try:
        async with engine.begin() as conn:
            return await conn.run_sync(fn)
    finally:
        await engine.dispose()


def upgrade_to_head(url: str) -> None:
    """Apply all pending migrations to `url`. Idempotent (no-op when already at head)."""
    _ensure_no_running_loop("upgrade_to_head")
    cfg = alembic_config(url)

    def run(conn: Connection) -> None:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")

    asyncio.run(_with_connection(url, run))


def current_revision(url: str) -> str | None:
    """The database's current Alembic revision, or None if it was never migrated."""
    _ensure_no_running_loop("current_revision")

    def read(conn: Connection) -> str | None:
        return MigrationContext.configure(conn).get_current_revision()

    return asyncio.run(_with_connection(url, read))
