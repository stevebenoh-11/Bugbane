"""LLMClient (gateway: breaker, budget, cost, records) and the factory."""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sentinel_brain.llm.anthropic_provider import AnthropicProvider
from sentinel_brain.llm.breaker import CircuitBreaker
from sentinel_brain.llm.broken_provider import BrokenProvider
from sentinel_brain.llm.client import LLMClient
from sentinel_brain.llm.cost import CostMeter, ModelPrice, PriceTable
from sentinel_brain.llm.factory import build_gateway, load_llm_config
from sentinel_brain.llm.gateway import LLMCallRecord, LLMGateway
from sentinel_brain.llm.mock_provider import MockProvider
from sentinel_brain.llm.ollama_provider import OllamaProvider
from sentinel_brain.llm.provider import (
    LLMCallError,
    LLMProvider,
    LLMUnavailable,
    LLMUsage,
    Message,
    ToolSpec,
    ToolTurn,
)
from sentinel_brain.settings import DEFAULT_LLM_CONFIG_PATH, BrainSettings

PRICES = PriceTable(
    {"rca-model": ModelPrice(2.0, 10.0, 0.1, 2.5), "fast-model": ModelPrice(1, 1, 0, 0)}
)
MSGS = [Message(role="user", text="CANDIDATE: inventory dependency_failure EV-0001 EV-0002")]


class FakeProvider:
    name = "fake"

    def __init__(self, *, fail: LLMCallError | Exception | None = None) -> None:
        self.fail = fail
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    async def complete_json(self, **kw: Any) -> tuple[str, LLMUsage]:
        self.calls.append(kw)
        if self.fail is not None:
            raise self.fail
        return "{}", LLMUsage(model=kw["model"], input_tokens=1_000_000, output_tokens=0)

    async def chat_tools(self, **kw: Any) -> ToolTurn:
        self.calls.append(kw)
        if self.fail is not None:
            raise self.fail
        return ToolTurn(
            assistant=Message(role="assistant", text="done"),
            stop_reason="end_turn",
            usage=LLMUsage(
                model=kw["model"], input_tokens=0, output_tokens=100_000, cache_read_tokens=7
            ),
        )

    async def aclose(self) -> None:
        self.closed = True


def _client(
    provider: LLMProvider | None,
    *,
    budget: float = 100.0,
    records: list[LLMCallRecord] | None = None,
    breaker: CircuitBreaker | None = None,
) -> LLMClient:
    async def recorder(rec: LLMCallRecord) -> None:
        if records is not None:
            records.append(rec)

    return LLMClient(
        provider,
        model_rca="rca-model",
        model_fast="fast-model",
        breaker=breaker or CircuitBreaker(),
        meter=CostMeter(PRICES, daily_budget_usd=budget),
        recorder=recorder,
    )


async def _json(client: LLMClient, *, tier: Any = "rca", incident: int | None = 7) -> Any:
    return await client.complete_json(
        agent="diagnoser",
        incident_id=incident,
        prompt_version="diagnoser@1",
        system="sys",
        messages=MSGS,
        schema={"type": "object"},
        tier=tier,
    )


def test_client_satisfies_gateway_protocol() -> None:
    gateway: LLMGateway = _client(FakeProvider())
    assert gateway.status == "ok" and gateway.degraded_reason is None
    assert gateway.model_for("rca") == "rca-model" and gateway.model_for("fast") == "fast-model"


async def test_success_costs_records_and_tier_model() -> None:
    records: list[LLMCallRecord] = []
    provider = FakeProvider()
    client = _client(provider, records=records)
    text, usage, cost = await _json(client)
    assert text == "{}" and usage.model == "rca-model"
    assert cost == pytest.approx(2.0)
    assert provider.calls[0]["model"] == "rca-model" and provider.calls[0]["timeout_s"] == 60.0
    assert client.meter.incident_total(7) == pytest.approx(2.0)
    (rec,) = records
    assert rec == LLMCallRecord(
        agent="diagnoser",
        incident_id=7,
        model="rca-model",
        prompt_version="diagnoser@1",
        input_tokens=1_000_000,
        output_tokens=0,
        cost_usd=pytest.approx(2.0),  # type: ignore[arg-type]
        latency_ms=rec.latency_ms,
        ok=True,
        error=None,
    )

    turn, cost2 = await client.chat_tools(
        agent="investigator",
        incident_id=7,
        prompt_version="investigator@1",
        system="sys",
        messages=MSGS,
        tools=[ToolSpec("t", "d", {"type": "object"})],
        tier="fast",
        timeout_s=30.0,
    )
    assert turn.text == "done" and cost2 == pytest.approx(0.1)
    assert provider.calls[1]["model"] == "fast-model" and provider.calls[1]["timeout_s"] == 30.0
    assert records[1].input_tokens == 7  # cache tokens count as input tokens in the record
    assert client.meter.incident_total(7) == pytest.approx(2.1)


async def test_disabled_provider_raises_without_calling() -> None:
    records: list[LLMCallRecord] = []
    client = _client(None, records=records)
    assert client.status == "disabled" and client.degraded_reason == "disabled"
    with pytest.raises(LLMUnavailable) as err:
        await _json(client)
    assert err.value.reason == "disabled"
    assert records == []


async def test_budget_exceeded_raises_and_degrades() -> None:
    provider = FakeProvider()
    client = _client(provider, budget=1.0)
    await _json(client)  # $2 spent: now over the $1 budget
    assert client.status == "degraded" and client.degraded_reason == "budget_exceeded"
    with pytest.raises(LLMUnavailable) as err:
        await _json(client)
    assert err.value.reason == "budget_exceeded"
    assert len(provider.calls) == 1
    zero = _client(FakeProvider(), budget=0.0)
    with pytest.raises(LLMUnavailable, match="budget_exceeded"):
        await _json(zero)


async def test_broken_provider_opens_circuit_on_fourth_call() -> None:
    records: list[LLMCallRecord] = []
    client = _client(BrokenProvider(), records=records)
    for _ in range(3):
        with pytest.raises(LLMCallError):
            await _json(client)
    assert client.status == "degraded" and client.degraded_reason == "circuit_open"
    with pytest.raises(LLMUnavailable) as err:
        await _json(client)
    assert err.value.reason == "circuit_open"
    assert len(records) == 3 and not any(r.ok for r in records)
    assert records[0].error is not None and "simulated provider outage" in records[0].error
    assert records[0].model == "rca-model" and records[0].cost_usd == 0.0


async def test_half_open_trial_success_closes_circuit() -> None:
    now = [0.0]
    breaker = CircuitBreaker(failure_threshold=1, open_s=60.0, clock=lambda: now[0])
    provider = FakeProvider(fail=LLMCallError("down", transient=True))
    client = _client(provider, breaker=breaker)
    with pytest.raises(LLMCallError):
        await _json(client)
    with pytest.raises(LLMUnavailable):
        await _json(client)
    now[0] = 60.0
    provider.fail = None
    await _json(client)
    assert client.status == "ok"


async def test_unexpected_provider_exception_is_wrapped_and_counted() -> None:
    client = _client(FakeProvider(fail=KeyError("content")))
    with pytest.raises(LLMCallError) as err:
        await _json(client)
    assert err.value.transient is False
    assert client.breaker.state == "closed"  # 1 failure of 3


async def test_recorder_failure_is_swallowed(caplog: pytest.LogCaptureFixture) -> None:
    async def bad_recorder(_rec: LLMCallRecord) -> None:
        raise RuntimeError("db down")

    client = LLMClient(
        FakeProvider(),
        model_rca="rca-model",
        model_fast="fast-model",
        breaker=CircuitBreaker(),
        meter=CostMeter(PRICES, daily_budget_usd=100),
        recorder=bad_recorder,
    )
    with caplog.at_level(logging.WARNING):
        text, _, _ = await _json(client)
    assert text == "{}"
    assert "db down" in caplog.text or "recorder" in caplog.text


async def test_aclose_closes_provider() -> None:
    provider = FakeProvider()
    await _client(provider).aclose()
    assert provider.closed
    await _client(None).aclose()


# ---------- factory ----------


def _settings(**kw: Any) -> BrainSettings:
    base = BrainSettings(
        db_url=None,
        prometheus_url="http://p",
        docker_url="http://d",
        services_path=Path("services.yaml"),
    )
    return replace(base, **kw)


def test_repo_llm_yaml_loads() -> None:
    cfg = load_llm_config(DEFAULT_LLM_CONFIG_PATH)
    assert cfg.effort == "medium" and cfg.refusal_fallback is True
    assert cfg.rca_timeout_s == 60 and cfg.tool_turn_timeout_s == 30
    assert cfg.failure_threshold == 3 and cfg.open_s == 60
    assert cfg.prices.price("claude-sonnet-5-5").input == 2.0


def test_missing_config_file_uses_defaults(tmp_path: Path) -> None:
    cfg = load_llm_config(tmp_path / "missing.yaml")
    assert cfg.effort == "medium" and cfg.failure_threshold == 3
    assert cfg.prices.price("claude-sonnet-5-5").output == 10.0


async def test_factory_none() -> None:
    gw = build_gateway(_settings(llm_provider="none"))
    assert gw.provider is None and gw.status == "disabled"


async def test_factory_anthropic_without_key_is_disabled(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        gw = build_gateway(_settings(llm_provider="anthropic", anthropic_api_key=None))
    assert gw.provider is None and gw.degraded_reason == "disabled"
    assert "ANTHROPIC_API_KEY" in caplog.text


async def test_factory_anthropic_with_key(caplog: pytest.LogCaptureFixture) -> None:
    secret = "sk-ant-test-secret-value"  # noqa: S105 - fake key for the redaction test
    with caplog.at_level(logging.DEBUG):
        gw = build_gateway(_settings(llm_provider="anthropic", anthropic_api_key=secret))
    assert isinstance(gw.provider, AnthropicProvider)
    assert gw.model_for("rca") == "claude-sonnet-5-5" and gw.status == "ok"
    assert gw.rca_timeout_s == 60 and gw.tool_turn_timeout_s == 30
    assert secret not in caplog.text and secret not in repr(gw)
    await gw.aclose()


async def test_factory_ollama_prices_unknown_models_free() -> None:
    gw = build_gateway(_settings(llm_provider="ollama", llm_model_rca="qwen2.5:7b"))
    assert isinstance(gw.provider, OllamaProvider)
    assert gw.meter.cost(LLMUsage(model="qwen2.5:7b", input_tokens=10**6)) == 0.0
    await gw.aclose()


async def test_factory_mock_default_and_custom_fixtures(tmp_path: Path) -> None:
    gw = build_gateway(_settings(llm_provider="mock"))
    assert isinstance(gw.provider, MockProvider)
    text, _, cost = await _json_gw(gw)
    assert '"root_service": "inventory"' in text and cost > 0
    with pytest.raises(FileNotFoundError):
        build_gateway(_settings(llm_provider="mock", llm_fixtures_dir=tmp_path / "missing"))


async def _json_gw(gw: LLMClient) -> tuple[str, LLMUsage, float]:
    return await gw.complete_json(
        agent="diagnoser",
        incident_id=1,
        prompt_version="diagnoser@1",
        system="sys",
        messages=MSGS,
        schema={},
    )


async def test_factory_broken_budget_and_recorder() -> None:
    records: list[LLMCallRecord] = []

    async def recorder(rec: LLMCallRecord) -> None:
        records.append(rec)

    gw = build_gateway(_settings(llm_provider="broken", llm_daily_budget_usd=3.0), recorder)
    assert isinstance(gw.provider, BrokenProvider)
    with pytest.raises(LLMCallError):
        await _json_gw(gw)
    assert len(records) == 1
    assert gw.meter.daily_budget_usd == 3.0


def test_unknown_provider_rejected() -> None:
    with pytest.raises(ValueError):
        build_gateway(_settings(llm_provider="openai"))
