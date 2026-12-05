"""Async engine / session helpers: PostgreSQL via asyncpg in prod, SQLite via aiosqlite in tests."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

log = logging.getLogger(__name__)


def _enable_sqlite_foreign_keys(dbapi_connection: Any, _record: Any) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


def create_engine(url: str, *, echo: bool = False) -> AsyncEngine:
    """Async engine for `url` (`postgresql+asyncpg://...` or `sqlite+aiosqlite:///...`).

    Connecting is lazy: this never touches the network. SQLite gets `PRAGMA foreign_keys=ON` so FK
    behaviour in tests matches PostgreSQL.
    """
    engine = create_async_engine(url, echo=echo, pool_pre_ping=True)
    if make_url(url).get_backend_name() == "sqlite":
        event.listen(engine.sync_engine, "connect", _enable_sqlite_foreign_keys)
    return engine


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Session factory; `expire_on_commit=False` so ORM objects stay readable after commit."""
    return async_sessionmaker(engine, expire_on_commit=False)


async def ping(engine: AsyncEngine, *, timeout_s: float = 3.0) -> bool:
    """`SELECT 1` round trip. Returns False on any failure or timeout; never raises."""
    try:
        async with asyncio.timeout(timeout_s), engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # any driver/network/timeout error means "not reachable"
        log.debug("database ping failed: %s", type(exc).__name__)
        return False
    return True
