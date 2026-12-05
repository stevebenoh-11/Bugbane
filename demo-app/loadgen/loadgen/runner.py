"""Open-loop load: requests are launched on schedule whether or not earlier ones have finished."""

import asyncio
import random
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Final

import httpx

from loadgen.profiles import BASE_RPS, ActiveProfile, ProfileName, target_rps

TICK_S: Final = 0.1
RATE_UPDATE_S: Final = 1.0
CHECKOUT_SHARE: Final = 0.8
PRODUCT_COUNT: Final = 10
MAX_IN_FLIGHT: Final = 200


@dataclass
class LoadStats:
    sent: int = 0
    ok: int = 0
    failed: int = 0
    dropped: int = 0

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


class LoadRunner:
    def __init__(
        self,
        client: httpx.AsyncClient,
        rng: random.Random,
        *,
        clock: Callable[[], float] = time.monotonic,
        base_rps: float = BASE_RPS,
        max_in_flight: int = MAX_IN_FLIGHT,
    ) -> None:
        self._client = client
        self._rng = rng
        self._clock = clock
        self._base_rps = base_rps
        self._max_in_flight = max_in_flight
        self._credit = 0.0
        self._next_rate_at = 0.0
        self._tasks: set[asyncio.Task[None]] = set()
        self.profile = ActiveProfile(name="baseline", started_at=clock())
        self.stats = LoadStats()
        self.current_rps = 0.0

    def set_profile(self, name: ProfileName, duration_s: float | None = None) -> None:
        self.profile = ActiveProfile(name=name, started_at=self._clock(), duration_s=duration_s)
        self._next_rate_at = 0.0  # pick up the new rate on the next tick

    def tick(self) -> int:
        """Advance one tick and return how many requests are due now."""
        now = self._clock()
        if self.profile.expired(now):
            self.profile = ActiveProfile(name="baseline", started_at=now)
            self._next_rate_at = 0.0
        if now >= self._next_rate_at:
            self.current_rps = target_rps(self.profile, now, self._rng, self._base_rps)
            self._next_rate_at = now + RATE_UPDATE_S
        self._credit += self.current_rps * TICK_S
        due = int(self._credit)
        self._credit -= due
        return due

    async def run(self) -> None:
        while True:
            for _ in range(self.tick()):
                self._launch()
            await asyncio.sleep(TICK_S)

    async def drain(self) -> None:
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def _launch(self) -> None:
        if len(self._tasks) >= self._max_in_flight:
            self.stats.dropped += 1
            return
        task = asyncio.create_task(self._one_request())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _one_request(self) -> None:
        self.stats.sent += 1
        try:
            if self._rng.random() < CHECKOUT_SHARE:
                product_id = self._rng.randint(1, PRODUCT_COUNT)
                response = await self._client.post(
                    "/api/checkout", json={"product_id": product_id, "qty": 1}
                )
            else:
                response = await self._client.get("/api/products")
        except httpx.HTTPError:
            self.stats.failed += 1
            return
        if response.status_code < 400:
            self.stats.ok += 1
        else:
            self.stats.failed += 1
