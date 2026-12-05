"""Persistence for the DB roles.

asyncpg in production; `shoplite.testing.InMemoryStore` in tests.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

import asyncpg

if TYPE_CHECKING:
    from asyncpg.pool import PoolConnectionProxy

ACQUIRE_TIMEOUT_S = 2.0
CONNECT_ATTEMPTS = 30
CONNECT_RETRY_DELAY_S = 1.0


class StoreUnavailable(Exception):
    """The database cannot serve the request (pool exhausted or DB unreachable)."""


@dataclass(frozen=True)
class Product:
    id: int
    name: str
    price_cents: int
    stock: int


class Store(Protocol):
    async def connect(self) -> None: ...
    async def close(self) -> None: ...
    async def list_products(self) -> list[Product]: ...
    async def get_price_cents(self, product_id: int) -> int | None: ...
    async def reserve(self, product_id: int, qty: int) -> int | None: ...
    async def create_order(
        self, order_id: UUID, product_id: int, qty: int, amount_cents: int
    ) -> None: ...
    async def set_order_status(self, order_id: UUID, status: str) -> None: ...
    async def create_payment(self, payment_id: UUID, order_id: UUID, amount_cents: int) -> None: ...
    async def slow_query(self, seconds: float) -> None: ...
    def pool_in_use(self) -> int: ...
    def pool_size(self) -> int: ...
    async def hold_all_connections(self) -> None: ...
    async def release_held(self) -> None: ...


def _ignore(_status: str) -> None:
    return None


class PostgresStore:
    def __init__(self, dsn: str, pool_size: int, record: Callable[[str], None] = _ignore) -> None:
        self._dsn = dsn
        self._size = pool_size
        self._record = record
        self._pool: asyncpg.Pool[asyncpg.Record] | None = None
        self._held: list[PoolConnectionProxy[asyncpg.Record]] = []

    async def connect(self) -> None:
        last_error: Exception | None = None
        for _ in range(CONNECT_ATTEMPTS):
            try:
                self._pool = await asyncpg.create_pool(self._dsn, min_size=1, max_size=self._size)
                return
            except (OSError, asyncpg.PostgresError) as exc:
                last_error = exc
                await asyncio.sleep(CONNECT_RETRY_DELAY_S)
        raise StoreUnavailable(f"could not connect to the database: {last_error}")

    async def close(self) -> None:
        if self._pool is not None:
            await self.release_held()
            await self._pool.close()

    async def list_products(self) -> list[Product]:
        async with self._connection() as conn:
            rows = await conn.fetch("SELECT id, name, price_cents, stock FROM products ORDER BY id")
        return [
            Product(
                id=int(r["id"]),
                name=str(r["name"]),
                price_cents=int(r["price_cents"]),
                stock=int(r["stock"]),
            )
            for r in rows
        ]

    async def get_price_cents(self, product_id: int) -> int | None:
        async with self._connection() as conn:
            value = await conn.fetchval(
                "SELECT price_cents FROM products WHERE id = $1", product_id
            )
        return None if value is None else int(value)

    async def reserve(self, product_id: int, qty: int) -> int | None:
        async with self._connection() as conn:
            value = await conn.fetchval(
                "UPDATE products SET stock = stock - $2 "
                "WHERE id = $1 AND stock >= $2 RETURNING stock",
                product_id,
                qty,
            )
        return None if value is None else int(value)

    async def create_order(
        self, order_id: UUID, product_id: int, qty: int, amount_cents: int
    ) -> None:
        async with self._connection() as conn:
            await conn.execute(
                "INSERT INTO orders (id, product_id, qty, amount_cents, status) "
                "VALUES ($1, $2, $3, $4, 'pending')",
                order_id,
                product_id,
                qty,
                amount_cents,
            )

    async def set_order_status(self, order_id: UUID, status: str) -> None:
        async with self._connection() as conn:
            await conn.execute("UPDATE orders SET status = $2 WHERE id = $1", order_id, status)

    async def create_payment(self, payment_id: UUID, order_id: UUID, amount_cents: int) -> None:
        async with self._connection() as conn:
            await conn.execute(
                "INSERT INTO payments (id, order_id, amount_cents, status) "
                "VALUES ($1, $2, $3, 'captured')",
                payment_id,
                order_id,
                amount_cents,
            )

    async def slow_query(self, seconds: float) -> None:
        async with self._connection() as conn:
            await conn.execute("SELECT pg_sleep($1)", seconds)

    def pool_in_use(self) -> int:
        if self._pool is None:
            return 0
        return self._pool.get_size() - self._pool.get_idle_size()

    def pool_size(self) -> int:
        return self._size

    async def hold_all_connections(self) -> None:
        pool = self._require_pool()
        while len(self._held) < self._size:
            try:
                self._held.append(await pool.acquire(timeout=ACQUIRE_TIMEOUT_S))
            except TimeoutError:
                break  # requests hold the rest; they return to the pool and stay starved

    async def release_held(self) -> None:
        pool = self._require_pool()
        held = self._held
        self._held = []
        for conn in held:
            await pool.release(conn)

    def _require_pool(self) -> asyncpg.Pool[asyncpg.Record]:
        if self._pool is None:
            raise StoreUnavailable("database pool is not connected")
        return self._pool

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[PoolConnectionProxy[asyncpg.Record], None]:
        pool = self._require_pool()
        try:
            async with pool.acquire(timeout=ACQUIRE_TIMEOUT_S) as conn:
                yield conn
        except TimeoutError as exc:
            self._record("error")
            raise StoreUnavailable("timed out acquiring a connection from the pool") from exc
        except (OSError, asyncpg.PostgresConnectionError, asyncpg.InterfaceError) as exc:
            self._record("error")
            raise StoreUnavailable(f"database unreachable: {exc}") from exc
        else:
            self._record("ok")
