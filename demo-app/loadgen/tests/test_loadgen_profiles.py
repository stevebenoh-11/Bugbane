import asyncio
import math
import random

import httpx
import pytest

from loadgen.profiles import (
    BASE_RPS,
    DIURNAL_PERIOD_S,
    SURGE_MULTIPLIER,
    ActiveProfile,
    target_rps,
)
from loadgen.runner import LoadRunner


@pytest.mark.unit
def test_baseline_stays_within_20_percent_jitter() -> None:
    rng = random.Random(1)
    profile = ActiveProfile(name="baseline", started_at=0.0)

    rates = [target_rps(profile, now=float(t), rng=rng) for t in range(500)]

    assert min(rates) >= BASE_RPS * 0.8
    assert max(rates) <= BASE_RPS * 1.2


@pytest.mark.unit
def test_surge_is_five_times_baseline() -> None:
    rng = random.Random(1)
    profile = ActiveProfile(name="surge", started_at=0.0, duration_s=120.0)

    rates = [target_rps(profile, now=float(t), rng=rng) for t in range(100)]

    assert min(rates) >= BASE_RPS * SURGE_MULTIPLIER * 0.9
    assert max(rates) <= BASE_RPS * SURGE_MULTIPLIER * 1.1


@pytest.mark.unit
def test_profile_with_duration_expires() -> None:
    profile = ActiveProfile(name="surge", started_at=100.0, duration_s=120.0)

    assert not profile.expired(now=219.0)
    assert profile.expired(now=220.0)
    assert not ActiveProfile(name="baseline", started_at=0.0).expired(now=1e9)


@pytest.mark.unit
def test_diurnal_follows_a_sinusoid_around_baseline() -> None:
    rng = random.Random(1)
    profile = ActiveProfile(name="diurnal", started_at=0.0)

    peak = target_rps(profile, now=DIURNAL_PERIOD_S / 4, rng=rng)
    trough = target_rps(profile, now=3 * DIURNAL_PERIOD_S / 4, rng=rng)

    assert peak > BASE_RPS * 1.3
    assert trough < BASE_RPS * 0.7
    assert not math.isclose(peak, trough)


@pytest.mark.unit
async def test_runner_sends_mixed_traffic_at_the_target_rate() -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://gateway:8080"
    ) as client:
        runner = LoadRunner(client, random.Random(3), base_rps=100.0)
        task = asyncio.create_task(runner.run())
        await asyncio.sleep(0.55)
        task.cancel()
        await runner.drain()

    assert 30 <= runner.stats.sent <= 80
    assert set(paths) == {"/api/checkout", "/api/products"}
    assert paths.count("/api/checkout") > paths.count("/api/products")
    assert runner.stats.failed == 0


@pytest.mark.unit
async def test_runner_reverts_to_baseline_when_surge_expires() -> None:
    now = [0.0]

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200)), base_url="http://gw"
    ) as client:
        runner = LoadRunner(client, random.Random(3), clock=lambda: now[0])
        runner.set_profile("surge", duration_s=10.0)
        now[0] = 11.0
        runner.tick()

    assert runner.profile.name == "baseline"
