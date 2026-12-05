"""Executor-side idempotency ledger (D-007): processed idempotency keys in SQLite.

A key is claimed (`in_progress`) before the action runs and finished afterwards. A key that is
already present is never run again, including one left `in_progress` by a crash mid-run.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import weakref
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

LedgerStatus = Literal["in_progress", "succeeded", "failed"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS processed_keys (
    idempotency_key TEXT PRIMARY KEY,
    ticket_id       TEXT NOT NULL,
    action_id       TEXT NOT NULL,
    status          TEXT NOT NULL,
    response        TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
)
"""


@dataclass(frozen=True, slots=True)
class LedgerRecord:
    idempotency_key: str
    ticket_id: str
    action_id: str
    status: LedgerStatus
    response: dict[str, Any]
    created_at: str
    updated_at: str


class Ledger:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute(_SCHEMA)

    @classmethod
    def in_dir(cls, state_dir: Path) -> Ledger:
        return cls(state_dir / "executor.db")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    @asynccontextmanager
    async def key_lock(self, key: str) -> AsyncIterator[None]:
        """Serialize work on one idempotency key: a concurrent duplicate waits for the first run
        to finish and then sees its stored response."""
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        async with lock:
            yield

    async def get(self, key: str) -> LedgerRecord | None:
        return await asyncio.to_thread(self._get, key)

    async def begin(self, key: str, ticket_id: str, action_id: str, ts: str) -> None:
        response = {"ticket_id": ticket_id, "idempotency_key": key, "started_at": ts}
        await asyncio.to_thread(self._insert, key, ticket_id, action_id, response, ts)

    async def finish(
        self, key: str, status: LedgerStatus, response: dict[str, Any], ts: str
    ) -> None:
        await asyncio.to_thread(self._update, key, status, response, ts)

    async def discard(self, key: str) -> None:
        """Forget a claimed key whose ticket was refused before anything changed."""
        await asyncio.to_thread(self._delete, key)

    # ---- blocking helpers (run in a worker thread) ----
    def _get(self, key: str) -> LedgerRecord | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM processed_keys WHERE idempotency_key = ?", (key,)
            ).fetchone()
        if row is None:
            return None
        return LedgerRecord(
            idempotency_key=row["idempotency_key"],
            ticket_id=row["ticket_id"],
            action_id=row["action_id"],
            status=row["status"],
            response=json.loads(row["response"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _insert(
        self, key: str, ticket_id: str, action_id: str, response: dict[str, Any], ts: str
    ) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO processed_keys VALUES (?, ?, ?, 'in_progress', ?, ?, ?)",
                (key, ticket_id, action_id, json.dumps(response), ts, ts),
            )

    def _update(self, key: str, status: str, response: dict[str, Any], ts: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE processed_keys SET status = ?, response = ?, updated_at = ? "
                "WHERE idempotency_key = ?",
                (status, json.dumps(response), ts, key),
            )

    def _delete(self, key: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM processed_keys WHERE idempotency_key = ?", (key,))
