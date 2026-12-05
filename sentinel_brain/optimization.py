"""Cost optimization (BUILD_PLAN 8.12, Phase 9, D-066): pure computations behind `GET /api/cost`.

* Infrastructure: a service whose replicas all stayed idle (CPU < 5 % of one core and memory < 30 %
  of the limit) for 10 min while it runs > 1 replica gets a `scale_in` *recommendation* with the
  estimated saving ($/vCPU-hour, $/GB-hour from `config/cost.yaml`). Nothing is executed.
* LLM spend: today's `llm_calls` grouped by model / agent / incident, the model routing (which tier
  runs which task), and what routing and prompt caching saved compared with list prices.
"""

from __future__ import annotations

import math
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final

import yaml

from sentinel_brain.catalog import Catalog
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.llm.cost import PriceTable
from sentinel_brain.settings import CONFIG_DIR

DEFAULT_COST_CONFIG_PATH: Final = CONFIG_DIR / "cost.yaml"
_PER_MILLION: Final = 1_000_000
# Which gateway tier each LLM-using agent runs on (BUILD_PLAN 8.10 "uses of GenAI").
TASK_TIERS: Final[dict[str, str]] = {
    "investigator": "rca",
    "diagnoser": "rca",
    "ask": "fast",
}


@dataclass(frozen=True, slots=True)
class CostConfig:
    vcpu_hour_usd: float = 0.04048
    gb_hour_usd: float = 0.004445
    container_vcpus: float = 0.5
    default_mem_limit_mb: float = 256.0
    idle_window_s: float = 600.0
    idle_cpu_pct: float = 5.0
    idle_mem_pct: float = 30.0
    hours_per_month: float = 730.0

    def __post_init__(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            if not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
                raise ValueError(f"cost.{f.name} must be a finite number >= 0, got {value!r}")

    @property
    def rates(self) -> dict[str, float]:
        return {"vcpu_hour_usd": self.vcpu_hour_usd, "gb_hour_usd": self.gb_hour_usd}


def cost_config_path() -> Path:
    return Path(os.environ.get("COST_CONFIG") or DEFAULT_COST_CONFIG_PATH)


def load_cost_config(path: Path) -> CostConfig:
    """The file's values over the code defaults; a missing file means all defaults."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return CostConfig()
    if not isinstance(raw, Mapping):
        raise ValueError(f"{path}: expected a mapping")
    known = {f.name for f in fields(CostConfig)}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ValueError(f"{path}: unknown keys {unknown}")
    return CostConfig(**{k: float(v) for k, v in raw.items()})


# --- infrastructure: scale-in recommendations ----------------------------------------------------


def _mem_limit_mb(mem_mb: float | None, mem_pct: float | None, default: float) -> float:
    if mem_mb is not None and mem_pct is not None and mem_pct > 0:
        return mem_mb * 100.0 / mem_pct
    return default


def scale_in_recommendations(
    store: TelemetryStore, catalog: Catalog, cfg: CostConfig, now: datetime
) -> tuple[list[dict[str, Any]], int]:
    """(recommendations, services checked). A service qualifies when its samples cover the whole
    idle window up to `now` (one missing tick tolerated at either end) and every sample has
    > 1 replica, CPU below `idle_cpu_pct` and memory below `idle_mem_pct`."""
    out: list[dict[str, Any]] = []
    checked = 0
    window = timedelta(seconds=cfg.idle_window_s)
    slack = timedelta(seconds=max(store.step_s, 1.0) * 2)
    for spec in catalog.app_services():
        snaps = [s for s in store.snapshots(spec.name) if s.ts >= now - window - slack]
        checked += 1
        if not snaps or snaps[0].ts > now - window + slack or snaps[-1].ts < now - slack:
            continue
        cpus = [s.get("cpu_pct") for s in snaps]
        mems = [s.get("mem_pct") for s in snaps]
        if any(v is None for v in (*cpus, *mems)):
            continue
        cpu = [float(v) for v in cpus if v is not None]
        mem = [float(v) for v in mems if v is not None]
        if min(s.replicas for s in snaps) <= 1:
            continue
        if max(cpu) >= cfg.idle_cpu_pct or max(mem) >= cfg.idle_mem_pct:
            continue
        last = snaps[-1]
        limit_mb = _mem_limit_mb(last.get("mem_mb"), last.get("mem_pct"), cfg.default_mem_limit_mb)
        hourly = cfg.container_vcpus * cfg.vcpu_hour_usd + (limit_mb / 1024.0) * cfg.gb_hour_usd
        minutes = round(cfg.idle_window_s / 60)
        out.append(
            {
                "service": spec.name,
                "action_id": "scale_in",
                "params": {"service": spec.name},
                "replicas": last.replicas,
                "replicas_after": last.replicas - 1,
                "cpu_pct_max": round(max(cpu), 2),
                "mem_pct_max": round(max(mem), 2),
                "idle_for_s": round((snaps[-1].ts - snaps[0].ts).total_seconds()),
                "est_savings_usd_hour": round(hourly, 6),
                "est_savings_usd_month": round(hourly * cfg.hours_per_month, 2),
                "reason": (
                    f"{spec.name} ran {last.replicas} replicas for {minutes} min with CPU "
                    f"<= {max(cpu):.1f}% and memory <= {max(mem):.1f}%: one replica can go"
                ),
            }
        )
    out.sort(key=lambda r: (-float(r["est_savings_usd_month"]), str(r["service"])))
    return out, checked


# --- LLM spend ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CallRow:
    """One `llm_calls` row (input tokens include cached prompt tokens, as recorded)."""

    created_at: datetime
    incident_id: int | None
    agent: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    ok: bool


def list_price_usd(prices: PriceTable, model: str, input_tokens: int, output_tokens: int) -> float:
    """Cost of the tokens at the model's uncached list price."""
    p = prices.price(model)
    return (input_tokens * p.input + output_tokens * p.output) / _PER_MILLION


def _group(rows: Iterable[CallRow], key: str) -> list[dict[str, Any]]:
    acc: dict[str, dict[str, Any]] = {}
    for r in rows:
        name = str(getattr(r, key))
        g = acc.setdefault(
            name,
            {
                key: name,
                "calls": 0,
                "failed": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cost_usd": 0.0,
            },
        )
        g["calls"] += 1
        g["failed"] += 0 if r.ok else 1
        g["input_tokens"] += r.input_tokens
        g["output_tokens"] += r.output_tokens
        g["cost_usd"] += r.cost_usd
    out = sorted(acc.values(), key=lambda g: (-g["cost_usd"], g[key]))
    for g in out:
        g["cost_usd"] = round(g["cost_usd"], 6)
    return out


def llm_summary(
    rows: Sequence[CallRow], *, prices: PriceTable, model_rca: str, model_fast: str
) -> dict[str, Any]:
    """Totals, per-model (with routing tier) and per-agent groups, and the savings of routing
    (fast-tier calls priced on the RCA model) and prompt caching (list price - actual cost)."""
    ok = [r for r in rows if r.ok]
    by_model = _group(rows, "model")
    for g in by_model:
        tiers = [t for t, m in (("rca", model_rca), ("fast", model_fast)) if m == g["model"]]
        g["tier"] = tiers[0] if tiers else None
    cache = sum(
        list_price_usd(prices, r.model, r.input_tokens, r.output_tokens) - r.cost_usd for r in ok
    )
    routing = 0.0
    if model_fast != model_rca:
        routing = sum(
            list_price_usd(prices, model_rca, r.input_tokens, r.output_tokens)
            - list_price_usd(prices, r.model, r.input_tokens, r.output_tokens)
            for r in ok
            if r.model == model_fast
        )
    return {
        "calls": len(rows),
        "failed_calls": len(rows) - len(ok),
        "input_tokens": sum(r.input_tokens for r in rows),
        "output_tokens": sum(r.output_tokens for r in rows),
        "cost_usd": round(sum(r.cost_usd for r in rows), 6),
        "by_model": by_model,
        "by_agent": _group(rows, "agent"),
        "savings": {
            "routing_usd": round(max(0.0, routing), 6),
            "prompt_cache_usd": round(cache, 6),
        },
    }


def routing_table(model_rca: str, model_fast: str) -> dict[str, Any]:
    """Which model runs which task (tiers from `config/llm.yaml` + `.env`, never hardcoded)."""
    models = {"rca": model_rca, "fast": model_fast}
    return {
        "rca_model": model_rca,
        "fast_model": model_fast,
        "tasks": [
            {"task": task, "tier": tier, "model": models[tier]} for task, tier in TASK_TIERS.items()
        ],
    }
