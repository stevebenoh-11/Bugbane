"""Product price cache used by orders (Redis in production)."""

from collections.abc import Callable
from typing import Protocol

import redis.asyncio as aioredis
from redis.exceptions import RedisError

PRICE_TTL_S = 60
SOCKET_TIMEOUT_S = 1.0


class CacheUnavailable(Exception):
    """The cache could not be reached; callers fall back to the database."""


class PriceCache(Protocol):
    async def get_price(self, product_id: int) -> int | None: ...
    async def set_price(self, product_id: int, price_cents: int) -> None: ...
    async def close(self) -> None: ...


def _ignore(_status: str) -> None:
    return None


def _key(product_id: int) -> str:
    return f"price:{product_id}"


class RedisPriceCache:
    def __init__(self, url: str, record: Callable[[str], None] = _ignore) -> None:
        self._redis = aioredis.Redis.from_url(
            url,
            socket_timeout=SOCKET_TIMEOUT_S,
            socket_connect_timeout=SOCKET_TIMEOUT_S,
            decode_responses=True,
        )
        self._record = record

    async def get_price(self, product_id: int) -> int | None:
        try:
            value = await self._redis.get(_key(product_id))
        except (RedisError, OSError) as exc:
            self._record("error")
            raise CacheUnavailable(str(exc)) from exc
        self._record("ok")
        return None if value is None else int(value)

    async def set_price(self, product_id: int, price_cents: int) -> None:
        try:
            await self._redis.set(_key(product_id), price_cents, ex=PRICE_TTL_S)
        except (RedisError, OSError) as exc:
            self._record("error")
            raise CacheUnavailable(str(exc)) from exc
        self._record("ok")

    async def close(self) -> None:
        await self._redis.aclose()
