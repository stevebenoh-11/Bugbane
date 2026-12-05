"""CircuitBreaker and the cost meter / price table."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sentinel_brain.llm.breaker import CircuitBreaker
from sentinel_brain.llm.cost import CostMeter, ModelPrice, PriceTable
from sentinel_brain.llm.provider import LLMUsage
from sentinel_brain.settings import DEFAULT_LLM_CONFIG_PATH


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _state(breaker: CircuitBreaker) -> str:
    return breaker.state  # via a function so mypy does not narrow the property between asserts


def test_breaker_opens_after_three_consecutive_failures_and_half_opens_after_60s() -> None:
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=3, open_s=60.0, clock=clock)
    assert _state(breaker) == "closed" and breaker.allow()
    breaker.record_failure()
    breaker.record_failure()
    assert _state(breaker) == "closed" and breaker.allow()
    breaker.record_failure()
    assert _state(breaker) == "open" and not breaker.allow()
    clock.t += 59.9
    assert _state(breaker) == "open" and not breaker.allow()
    clock.t += 0.1
    assert _state(breaker) == "half_open"
    assert breaker.allow()  # one trial call
    assert not breaker.allow()  # ... and only one
    breaker.record_success()
    assert _state(breaker) == "closed" and breaker.allow()


def test_breaker_success_resets_the_consecutive_count() -> None:
    breaker = CircuitBreaker(clock=FakeClock())
    for _ in range(2):
        breaker.record_failure()
    breaker.record_success()
    breaker.record_failure()
    breaker.record_failure()
    assert _state(breaker) == "closed"


def test_breaker_failed_trial_reopens_for_another_period() -> None:
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=3, open_s=60.0, clock=clock)
    for _ in range(3):
        breaker.record_failure()
    clock.t += 60
    assert breaker.allow()
    breaker.record_failure()
    assert _state(breaker) == "open" and not breaker.allow()
    clock.t += 60
    assert _state(breaker) == "half_open" and breaker.allow()


def test_breaker_abandoned_trial_does_not_wedge_half_open() -> None:
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=1, open_s=10.0, clock=clock)
    breaker.record_failure()
    clock.t += 10
    assert breaker.allow()  # trial started but its result never reported (e.g. cancelled)
    clock.t += 10
    assert breaker.allow()


def test_breaker_rejects_bad_parameters() -> None:
    with pytest.raises(ValueError):
        CircuitBreaker(failure_threshold=0)
    with pytest.raises(ValueError):
        CircuitBreaker(open_s=-1)


def test_price_table_from_repo_yaml() -> None:
    table = PriceTable.load(DEFAULT_LLM_CONFIG_PATH)
    assert table.price("claude-sonnet-5-5") == ModelPrice(2.00, 10.00, 0.10, 2.50)
    assert table.price("claude-haiku-5-5") == ModelPrice(0.10, 0.50, 0.01, 0.125)
    assert table.price("claude-opus-5-5") == ModelPrice(4.00, 20.00, 0.20, 5.00)


def test_unknown_model_priced_at_most_expensive_unless_fallback_given() -> None:
    table = PriceTable({"cheap": ModelPrice(1, 1, 0, 0), "pricey": ModelPrice(5, 25, 0.5, 6)})
    assert table.price("who-knows") == ModelPrice(5, 25, 0.5, 6)
    free = PriceTable({"cheap": ModelPrice(1, 1, 0, 0)}, unknown=ModelPrice(0, 0, 0, 0))
    assert free.price("llama3.1:8b") == ModelPrice(0, 0, 0, 0)


def test_price_table_rejects_bad_yaml(tmp_path: Path) -> None:
    bad = tmp_path / "llm.yaml"
    bad.write_text("prices:\n  m: {input: -1, output: 1, cache_read: 0, cache_write: 0}\n")
    with pytest.raises(ValueError):
        PriceTable.load(bad)


def _usage(model: str = "claude-sonnet-5-5") -> LLMUsage:
    return LLMUsage(
        model=model,
        input_tokens=1_000_000,
        output_tokens=100_000,
        cache_read_tokens=500_000,
        cache_write_tokens=200_000,
    )


class FakeNow:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 5, 23, 59, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def test_cost_meter_cost_totals_and_daily_reset() -> None:
    now = FakeNow()
    meter = CostMeter(PriceTable.load(DEFAULT_LLM_CONFIG_PATH), daily_budget_usd=5.0, clock=now)
    cost = meter.cost(_usage())
    # 1M*2 + 0.1M*10 + 0.5M*0.10 + 0.2M*2.50 (per million) = 2 + 1 + 0.05 + 0.5
    assert cost == pytest.approx(3.55)
    meter.add(7, cost)
    meter.add(None, 0.5)
    assert meter.incident_total(7) == pytest.approx(3.55)
    assert meter.incident_total(8) == 0.0
    assert meter.today_total == pytest.approx(4.05) and not meter.over_budget
    meter.add(7, 1.0)
    assert meter.over_budget
    now.now += timedelta(minutes=2)  # past UTC midnight
    assert meter.today_total == 0.0 and not meter.over_budget
    assert meter.incident_total(7) == pytest.approx(4.55)  # incident totals never reset


def test_zero_budget_allows_no_spend() -> None:
    meter = CostMeter(PriceTable.load(DEFAULT_LLM_CONFIG_PATH), daily_budget_usd=0.0)
    assert meter.over_budget


def test_negative_budget_rejected() -> None:
    with pytest.raises(ValueError):
        CostMeter(PriceTable.load(DEFAULT_LLM_CONFIG_PATH), daily_budget_usd=-1)
