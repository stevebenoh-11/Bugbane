"""Fault injection (BUILD_PLAN 8.1).

The HTTP surface is in chaos_api.py and needs CHAOS_ENABLED plus the token.

Faults never announce themselves in the service logs: the logs are evidence for Sentinel, and a line
saying "chaos: leaking memory" would hand it the answer (D-023).
"""

import asyncio
import functools
import os
import random
import threading
import time
from collections.abc import Callable
from typing import Final, Literal, assert_never

from shoplite.metrics import Metrics
from shoplite.store import Store

FaultName = Literal["memory_leak", "cpu_burn", "latency", "error_rate", "db_pool_exhaust"]
FAULTS: Final[tuple[FaultName, ...]] = (
    "memory_leak",
    "cpu_burn",
    "latency",
    "error_rate",
    "db_pool_exhaust",
)
MB: Final = 1024 * 1024
CRASH_EXIT_CODE: Final = 1
CPU_JOIN_TIMEOUT_S: Final = 1.0
CPU_INNER_LOOP: Final = 10_000


def _burn(stop: threading.Event, deadline: float) -> None:
    """Spin until stopped or the deadline passes. Pure Python, so it also competes for the GIL."""
    value = 0
    while not stop.is_set() and time.monotonic() < deadline:
        for _ in range(CPU_INNER_LOOP):
            value = (value * 31 + 7) % 1_000_003


class ChaosState:
    def __init__(
        self,
        metrics: Metrics,
        rng: random.Random,
        *,
        exit_fn: Callable[[int], object] = os._exit,
        leak_tick_s: float = 1.0,
        crash_delay_s: float = 0.2,
    ) -> None:
        self._rng = rng
        self._exit_fn = exit_fn
        self._leak_tick_s = leak_tick_s
        self._crash_delay_s = crash_delay_s
        self._latency_ms = 0
        self._latency_pct = 0.0
        self._error_pct = 0.0
        self._leak_chunks: list[bytes] = []
        self._leak_task: asyncio.Task[None] | None = None
        self._cpu_stop = threading.Event()
        self._cpu_threads: list[threading.Thread] = []
        self._pool_held = False
        metrics.chaos_leaked_bytes.set_function(self.leaked_bytes)
        for fault in FAULTS:
            metrics.chaos_active.labels(fault).set_function(
                functools.partial(self._active_value, fault)
            )

    # ---- read side -------------------------------------------------------------------------
    def is_active(self, fault: FaultName) -> bool:
        match fault:
            case "memory_leak":
                return self._leak_task is not None and not self._leak_task.done()
            case "cpu_burn":
                return any(thread.is_alive() for thread in self._cpu_threads)
            case "latency":
                return self._latency_ms > 0 and self._latency_pct > 0
            case "error_rate":
                return self._error_pct > 0
            case "db_pool_exhaust":
                return self._pool_held
            case _:
                assert_never(fault)

    def leaked_bytes(self) -> float:
        return float(sum(len(chunk) for chunk in self._leak_chunks))

    def status(self) -> dict[str, object]:
        return {
            "active": [fault for fault in FAULTS if self.is_active(fault)],
            "latency_ms": self._latency_ms,
            "latency_pct": self._latency_pct,
            "error_pct": self._error_pct,
            "leaked_mb": round(self.leaked_bytes() / MB, 1),
        }

    # ---- request-path hooks ----------------------------------------------------------------
    def injected_delay_s(self) -> float:
        if self._latency_ms <= 0 or self._rng.random() * 100 >= self._latency_pct:
            return 0.0
        return self._latency_ms / 1000

    def should_fail(self) -> bool:
        return self._error_pct > 0 and self._rng.random() * 100 < self._error_pct

    # ---- faults ----------------------------------------------------------------------------
    def set_latency(self, ms: int, pct: float) -> None:
        self._latency_ms = ms
        self._latency_pct = pct

    def set_error_rate(self, pct: float) -> None:
        self._error_pct = pct

    def start_memory_leak(self, mb_per_s: float) -> None:
        self._stop_leak()
        chunk_bytes = max(1, int(mb_per_s * MB * self._leak_tick_s))
        self._leak_task = asyncio.get_running_loop().create_task(self._leak(chunk_bytes))

    def start_cpu_burn(self, cores: int, seconds: float) -> None:
        self._stop_cpu()
        stop = threading.Event()
        deadline = time.monotonic() + seconds
        threads = [
            threading.Thread(target=_burn, args=(stop, deadline), daemon=True, name=f"burn-{i}")
            for i in range(cores)
        ]
        for thread in threads:
            thread.start()
        self._cpu_stop = stop
        self._cpu_threads = threads

    async def exhaust_pool(self, store: Store) -> None:
        await store.hold_all_connections()
        self._pool_held = True

    def schedule_crash(self) -> None:
        asyncio.get_running_loop().call_later(self._crash_delay_s, self._exit_fn, CRASH_EXIT_CODE)

    async def reset(self, store: Store | None) -> None:
        self._latency_ms = 0
        self._latency_pct = 0.0
        self._error_pct = 0.0
        self._stop_leak()
        self._stop_cpu()
        if self._pool_held and store is not None:
            await store.release_held()
        self._pool_held = False

    # ---- internals -------------------------------------------------------------------------
    def _active_value(self, fault: FaultName) -> float:
        return 1.0 if self.is_active(fault) else 0.0

    async def _leak(self, chunk_bytes: int) -> None:
        while True:
            # bytes * n writes every byte, so the pages really become resident memory.
            self._leak_chunks.append(b"\x01" * chunk_bytes)
            await asyncio.sleep(self._leak_tick_s)

    def _stop_leak(self) -> None:
        if self._leak_task is not None:
            self._leak_task.cancel()
            self._leak_task = None
        self._leak_chunks = []

    def _stop_cpu(self) -> None:
        self._cpu_stop.set()
        for thread in self._cpu_threads:
            thread.join(timeout=CPU_JOIN_TIMEOUT_S)
        self._cpu_threads = []
