"""Phase 9 item 3: cost optimization (BUILD_PLAN 8.12, D-066) and GET /api/cost."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from sentinel_brain.api import cost as cost_api
from sentinel_brain.api.cost import router as cost_router
from sentinel_brain.catalog import load_catalog
from sentinel_brain.collectors.model import ServiceSnapshot
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.db.incident_repo import IncidentRepo
from sentinel_brain.db.migrate import upgrade_to_head
from sentinel_brain.db.session import create_engine, make_sessionmaker
from sentinel_brain.llm.breaker import CircuitBreaker
from sentinel_brain.llm.client import LLMClient
from sentinel_brain.llm.cost import CostMeter, ModelPrice, PriceTable
from sentinel_brain.llm.gateway import LLMCallRecord
from sentinel_brain.optimization import (
    CallRow,
    CostConfig,
    llm_summary,
    load_cost_config,
    routing_table,
    scale_in_recommendations,
)
from sentinel_brain.settings import CONFIG_DIR, DEFAULT_SERVICES_PATH
from sentinel_brain.tests.brain_api_support import make_app, make_state
from sentinel_brain.tests.incidents_support import assessment, candidate, sqlite_url

CATALOG = load_catalog(DEFAULT_SERVICES_PATH)
NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
PRICES = PriceTable(
    {"rca-model": ModelPrice(2.0, 10.0, 0.1, 2.5), "fast-model": ModelPrice(0.1, 0.5, 0.01, 0.125)}
)


def _snap(
    ts: datetime, service: str, *, cpu: float, mem_pct: float, replicas: int
) -> ServiceSnapshot:
    mem_mb = mem_pct * 256 / 100
    return ServiceSnapshot(
        ts=ts,
        service=service,
        values={"cpu_pct": cpu, "mem_pct": mem_pct, "mem_mb": mem_mb},
        health="healthy",
        replicas=replicas,
        version="v1",
    )


class FakeStore(TelemetryStore):
    """A TelemetryStore whose `snapshots()` returns prepared series."""

    def __init__(self, series: dict[str, list[ServiceSnapshot]]) -> None:
        super().__init__(step_s=5)
        self._prepared = series

    def snapshots(self, service: str, window_s: float | None = None) -> list[ServiceSnapshot]:
        return list(self._prepared.get(service, []))


def _series(
    service: str, *, minutes: float = 11, cpu: float = 2.0, mem_pct: float = 20.0, replicas: int = 2
) -> list[ServiceSnapshot]:
    n = int(minutes * 60 / 5)
    return [
        _snap(
            NOW - timedelta(seconds=5 * (n - 1 - i)),
            service,
            cpu=cpu,
            mem_pct=mem_pct,
            replicas=replicas,
        )
        for i in range(n)
    ]


# --- 8.12 scale-in recommendations ----------------------------------------------------------------


def test_idle_scaled_out_service_gets_a_scale_in_recommendation() -> None:
    store = FakeStore(
        {
            "payments": _series("payments"),  # idle, 2 replicas, 11 min -> recommend
            "orders": _series("orders", replicas=1),  # one replica: nothing to remove
            "inventory": _series("inventory", cpu=9.0),  # busy CPU
            "gateway": _series("gateway", mem_pct=45.0),  # busy memory
        }
    )
    cfg = CostConfig()
    recs, checked = scale_in_recommendations(store, CATALOG, cfg, NOW)
    assert checked == len(CATALOG.app_services())
    assert [r["service"] for r in recs] == ["payments"]
    rec = recs[0]
    assert (rec["action_id"], rec["params"]) == ("scale_in", {"service": "payments"})
    assert (rec["replicas"], rec["replicas_after"]) == (2, 1)
    hourly = 0.5 * cfg.vcpu_hour_usd + 0.25 * cfg.gb_hour_usd  # 0.5 vCPU + 256 MB
    assert rec["est_savings_usd_hour"] == pytest.approx(hourly, rel=1e-4)
    assert rec["est_savings_usd_month"] == pytest.approx(round(hourly * 730, 2))
    assert "payments ran 2 replicas for 10 min" in rec["reason"]


@pytest.mark.parametrize(
    "series",
    [
        _series("payments", minutes=8),  # not idle long enough
        [*_series("payments")[:-10]],  # stale: no sample in the last 50 s
        [
            *_series("payments")[:-1],
            _snap(NOW, "payments", cpu=2.0, mem_pct=20.0, replicas=1),
        ],  # scaled in already
        [],
    ],
)
def test_no_recommendation_without_a_full_idle_window(series: list[ServiceSnapshot]) -> None:
    recs, _ = scale_in_recommendations(FakeStore({"payments": series}), CATALOG, CostConfig(), NOW)
    assert recs == []


def test_cost_config_file_matches_code_defaults(tmp_path: Path) -> None:
    assert load_cost_config(CONFIG_DIR / "cost.yaml") == CostConfig()
    assert load_cost_config(tmp_path / "missing.yaml") == CostConfig()
    bad = tmp_path / "bad.yaml"
    bad.write_text("vcpu_hour_usd: -1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="vcpu_hour_usd"):
        load_cost_config(bad)
    bad.write_text("nope: 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown keys"):
        load_cost_config(bad)


# --- LLM spend ------------------------------------------------------------------


def _row(
    model: str,
    inp: int,
    out: int,
    cost: float,
    *,
    agent: str = "diagnoser",
    incident: int | None = 1,
    ok: bool = True,
) -> CallRow:
    return CallRow(NOW, incident, agent, model, inp, out, cost, ok)


def test_llm_summary_groups_and_savings() -> None:
    rows = [
        # RCA call that read 900k of its 1M prompt tokens from the cache: actual 0.39 $
        _row("rca-model", 1_000_000, 10_000, 0.1 * 2.0 + 0.9 * 0.1 + 0.01 * 10.0),
        _row("fast-model", 100_000, 10_000, 0.015, agent="ask"),  # list price exactly
        _row("rca-model", 0, 0, 0.0, agent="investigator", ok=False),
    ]
    out = llm_summary(rows, prices=PRICES, model_rca="rca-model", model_fast="fast-model")
    assert (out["calls"], out["failed_calls"]) == (3, 1)
    assert out["cost_usd"] == pytest.approx(0.405)
    models = {g["model"]: g for g in out["by_model"]}
    assert models["rca-model"]["tier"] == "rca" and models["fast-model"]["tier"] == "fast"
    assert models["rca-model"]["calls"] == 2 and models["rca-model"]["failed"] == 1
    assert [g["agent"] for g in out["by_agent"]] == ["diagnoser", "ask", "investigator"]
    # cache: list 2.0 + 0.1 = 2.1 $ vs actual 0.39 $ -> 1.71 $ saved
    assert out["savings"]["prompt_cache_usd"] == pytest.approx(1.71)
    # routing: the ask call on the RCA model would cost 0.2 + 0.1 = 0.3 $ instead of 0.015 $
    assert out["savings"]["routing_usd"] == pytest.approx(0.285)


def test_routing_table_names_the_configured_models() -> None:
    table = routing_table("rca-model", "fast-model")
    tasks = {t["task"]: (t["tier"], t["model"]) for t in table["tasks"]}
    assert tasks["diagnoser"] == ("rca", "rca-model")
    assert tasks["ask"] == ("fast", "fast-model")


# --- GET /api/cost ------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    url = sqlite_url(tmp_path)
    upgrade_to_head(url)
    engine: AsyncEngine = create_engine(url)
    repo = IncidentRepo(make_sessionmaker(engine))
    state = make_state(store=FakeStore({"payments": _series("payments")}))
    state.repo = repo
    app: FastAPI = make_app(state)
    app.include_router(cost_router)
    meter = CostMeter(PRICES, daily_budget_usd=2.0, clock=lambda: NOW)
    meter.add(1, 0.5)
    app.state.runtime = SimpleNamespace(
        gateway=LLMClient(
            None,
            model_rca="rca-model",
            model_fast="fast-model",
            breaker=CircuitBreaker(),
            meter=meter,
        )
    )
    monkeypatch.setattr(cost_api, "utcnow", lambda: NOW)

    async def seed() -> None:
        a = await repo.open_anomaly(candidate("orders", "mem_mb"), NOW - timedelta(minutes=5))
        inc = await repo.create_incident(
            assessment(title="orders memory"), [a.id], NOW - timedelta(minutes=5), 5.0
        )

        def rec(model: str, cost: float, agent: str, incident: int | None) -> LLMCallRecord:
            return LLMCallRecord(agent, incident, model, "p@1", 1000, 100, cost, 50.0, True)

        await repo.record_llm_call(rec("rca-model", 0.3, "diagnoser", inc.id), NOW)
        await repo.record_llm_call(rec("fast-model", 0.01, "ask", inc.id), NOW)
        await repo.record_llm_call(rec("rca-model", 0.2, "diagnoser", None), NOW)
        # yesterday: counted in all_time only
        await repo.record_llm_call(
            rec("rca-model", 1.0, "diagnoser", inc.id), NOW - timedelta(days=1)
        )

    with TestClient(app) as tc:
        assert tc.portal is not None
        tc.portal.call(seed)
        try:
            yield tc
        finally:
            tc.portal.call(engine.dispose)


def test_cost_endpoint(client: TestClient) -> None:
    resp = client.get("/api/cost")
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    assert body["generated_at"] == "2026-12-05T12:00:00Z"
    llm = body["llm"]
    assert (llm["status"], llm["degraded_reason"]) == ("disabled", "disabled")
    assert llm["budget"] == {
        "daily_usd": 2.0,
        "spent_usd": 0.5,
        "remaining_usd": 1.5,
        "used_ratio": 0.25,
        "over_budget": False,
    }
    assert llm["today"]["calls"] == 3
    assert llm["today"]["cost_usd"] == pytest.approx(0.51)
    assert llm["top_incidents"] == [
        {
            "incident_id": "INC-0001",
            "title": "orders memory",
            "calls": 2,
            "tokens": 2200,
            "cost_usd": 0.31,
        }
    ]
    assert llm["all_time"]["calls"] == 4
    assert llm["all_time"]["cost_usd"] == pytest.approx(1.51)
    assert llm["all_time"]["incidents_with_llm"] == 1
    assert llm["all_time"]["cost_per_incident_usd"] == pytest.approx(1.31)
    assert llm["all_time"]["incidents_opened_today"] == 1
    assert {t["task"]: t["model"] for t in llm["routing"]["tasks"]}["ask"] == "fast-model"
    infra = body["infra"]
    assert [r["service"] for r in infra["recommendations"]] == ["payments"]
    assert (
        infra["potential_savings_usd_month"] == infra["recommendations"][0]["est_savings_usd_month"]
    )
    assert infra["idle_rule"]["window_s"] == 600


def test_cost_endpoint_without_db_or_gateway() -> None:
    state = make_state()
    app = make_app(state)
    app.include_router(cost_router)
    with TestClient(app) as tc:
        body = tc.get("/api/cost").json()
    assert body["llm"]["status"] == "unknown"
    assert body["llm"]["today"]["calls"] == 0 and body["llm"]["all_time"] is None
    assert body["infra"]["recommendations"] == []
