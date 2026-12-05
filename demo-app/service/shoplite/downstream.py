"""Calls to other ShopLite services.

DNS round-robin over replicas, manual circuit breakers, client metrics.
"""

import asyncio
import itertools
import socket
import time
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from typing import Final, Protocol

import httpx

from shoplite.eventlog import EventLog
from shoplite.metrics import Metrics
from shoplite.settings import SERVICE_PORTS

TRACE_HEADER: Final = "X-Trace-Id"
DNS_CACHE_TTL_S: Final = 2.0

trace_id_var: ContextVar[str] = ContextVar("trace_id", default="-")

Lookup = Callable[[str, int], Awaitable[list[str]]]


class CircuitOpenError(Exception):
    """The circuit breaker for this target is open; callers serve a degraded response."""

    def __init__(self, target: str) -> None:
        super().__init__(f"circuit open for {target}")
        self.target = target


class DownstreamError(Exception):
    """A downstream call failed (transport error, timeout or error status)."""

    def __init__(self, target: str, status: int, detail: str) -> None:
        super().__init__(f"{target} returned {status}: {detail}")
        self.target = target
        self.status = status
        self.detail = detail


class Resolver(Protocol):
    async def pick(self, host: str, port: int) -> str: ...


async def _system_lookup(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


class DnsRoundRobinResolver:
    """Resolve every A record of a service name and rotate, so scaled-out replicas get traffic."""

    def __init__(self, lookup: Lookup = _system_lookup, ttl_s: float = DNS_CACHE_TTL_S) -> None:
        self._lookup = lookup
        self._ttl_s = ttl_s
        self._cache: dict[str, tuple[float, tuple[str, ...]]] = {}
        self._counter = itertools.count()

    async def pick(self, host: str, port: int) -> str:
        now = time.monotonic()
        cached = self._cache.get(host)
        if cached is None or now - cached[0] > self._ttl_s:
            addresses = tuple(sorted(set(await self._lookup(host, port))))
            self._cache[host] = (now, addresses)
        else:
            addresses = cached[1]
        if not addresses:
            raise OSError(f"no address found for {host}")
        return addresses[next(self._counter) % len(addresses)]


class CircuitBreakers:
    """Manually controlled breakers (opened by Sentinel's isolate_service action)."""

    def __init__(self, targets: tuple[str, ...]) -> None:
        self.targets = targets
        self._open: set[str] = set()

    def is_open(self, target: str) -> bool:
        return target in self._open

    def set_open(self, target: str, is_open: bool) -> None:
        if is_open:
            self._open.add(target)
        else:
            self._open.discard(target)

    def snapshot(self) -> dict[str, str]:
        return {t: ("open" if t in self._open else "closed") for t in self.targets}


class Downstream:
    def __init__(
        self,
        client: httpx.AsyncClient,
        resolver: Resolver,
        breakers: CircuitBreakers,
        metrics: Metrics,
        log: EventLog,
    ) -> None:
        self._client = client
        self._resolver = resolver
        self._breakers = breakers
        self._metrics = metrics
        self._log = log

    async def call(
        self, target: str, method: str, path: str, payload: Mapping[str, object] | None = None
    ) -> object:
        if self._breakers.is_open(target):
            self._metrics.client_requests.labels(target, "circuit_open").inc()
            raise CircuitOpenError(target)
        port = SERVICE_PORTS[target]
        started = time.perf_counter()
        status = "error"
        try:
            host = await self._resolver.pick(target, port)
            response = await self._client.request(
                method,
                f"http://{host}:{port}{path}",
                json=payload,
                headers={TRACE_HEADER: trace_id_var.get()},
            )
            status = str(response.status_code)
        except httpx.TimeoutException as exc:
            status = "timeout"
            self._log.error(f"timeout calling {target} {path}", target=target)
            raise DownstreamError(target, 504, "timeout") from exc
        except (httpx.HTTPError, OSError) as exc:
            self._log.error(f"connection error calling {target} {path}: {exc}", target=target)
            raise DownstreamError(target, 502, str(exc)) from exc
        finally:
            self._metrics.client_requests.labels(target, status).inc()
            self._metrics.client_latency.labels(target).observe(time.perf_counter() - started)
        if response.status_code >= 400:
            self._log.error(
                f"{target} {path} returned {response.status_code}",
                target=target,
                status=response.status_code,
            )
            raise DownstreamError(target, response.status_code, response.text[:200])
        result: object = response.json()
        return result

    async def aclose(self) -> None:
        await self._client.aclose()
