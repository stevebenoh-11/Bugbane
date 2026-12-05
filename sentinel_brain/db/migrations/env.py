"""Alembic environment for the Sentinel brain (async engines: asyncpg / aiosqlite).

Two ways in:
* `sentinel_brain.db.migrate` opens the connection itself and hands it over in
  `config.attributes["connection"]` (a sync `Connection` obtained via `AsyncConnection.run_sync`).
* The `alembic` CLI: the URL comes from `sqlalchemy.url` in the Config or, as a fallback, from
  `$SENTINEL_DB_URL` (alembic.ini deliberately stores no URL).
"""

from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig
from typing import Literal

from alembic import context
from alembic.autogenerate.api import AutogenContext
from sqlalchemy import Connection

from sentinel_brain.db.models import Base, UTCDateTime
from sentinel_brain.db.session import create_engine

config = context.config
target_metadata = Base.metadata

if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def _url() -> str:
    url = config.get_main_option("sqlalchemy.url") or os.environ.get("SENTINEL_DB_URL")
    if not url:
        raise RuntimeError("no database URL: set sqlalchemy.url in the Alembic config")
    return url


def render_item(type_: str, obj: object, autogen_context: AutogenContext) -> str | Literal[False]:
    """Render `UTCDateTime` as its portable impl so migrations never import the models."""
    if type_ == "type" and isinstance(obj, UTCDateTime):
        return "sa.DateTime(timezone=True)"
    return False


def do_run_migrations(connection: Connection) -> None:
    batch = config.attributes.get("render_as_batch", connection.dialect.name == "sqlite")
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        render_item=render_item,
        # SQLite cannot ALTER most things; batch mode makes future migrations portable.
        render_as_batch=bool(batch),
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    engine = create_engine(_url())
    try:
        async with engine.begin() as conn:
            await conn.run_sync(do_run_migrations)
    finally:
        await engine.dispose()


def run_migrations_offline() -> None:
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if isinstance(connection, Connection):
        do_run_migrations(connection)
    else:
        asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
