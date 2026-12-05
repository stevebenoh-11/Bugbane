"""GET /api/cost (viewer, Phase 9, D-066): the Overview's cost card.

`llm`: today's spend from `llm_calls` (UTC day) by model / agent / incident, the gateway's daily
budget, the model routing (tier per task) and what routing + prompt caching saved; `infra`: the
BUILD_PLAN 8.12 scale-in recommendations (idle replicas, estimated $ saving; recommendation only).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, datetime, time
from functools import cache
from pathlib import Path
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel_brain.api.auth import require_viewer
from sentinel_brain.api.ids import format_id
from sentinel_brain.api.state import AppState, get_state, iso_z
from sentinel_brain.db.models import Incident, LLMCall
from sentinel_brain.llm.cost import DEFAULT_PRICES, PriceTable
from sentinel_brain.optimization import (
    CallRow,
    CostConfig,
    cost_config_path,
    llm_summary,
    load_cost_config,
    routing_table,
    scale_in_recommendations,
)

log = logging.getLogger(__name__)

TOP_INCIDENTS: Final = 5

router = APIRouter(prefix="/api", tags=["cost"], dependencies=[Depends(require_viewer)])
StateDep = Annotated[AppState, Depends(get_state)]


class CostOut(BaseModel):
    generated_at: str
    llm: dict[str, Any]
    infra: dict[str, Any]


def utcnow() -> datetime:
    """Request clock; tests monkeypatch it."""
    return datetime.now(UTC)


@cache
def _cost_config(path: Path) -> CostConfig:
    return load_cost_config(path)


@cache
def _prices(path: Path) -> PriceTable:
    try:
        return PriceTable.load(path)
    except (OSError, ValueError):
        return PriceTable(DEFAULT_PRICES)


def _gateway(request: Request) -> Any:
    """The live LLM gateway (`app.state.runtime.gateway`), or None (not started, tests)."""
    return getattr(getattr(request.app.state, "runtime", None), "gateway", None)


async def _calls_since(
    sm: async_sessionmaker[AsyncSession], since: datetime
) -> tuple[list[CallRow], dict[int, str]]:
    async with sm() as session:
        rows = await session.scalars(select(LLMCall).where(LLMCall.created_at >= since))
        calls = [
            CallRow(
                created_at=r.created_at,
                incident_id=r.incident_id,
                agent=r.agent,
                model=r.model,
                input_tokens=r.input_tokens,
                output_tokens=r.output_tokens,
                cost_usd=r.cost_usd,
                ok=r.ok,
            )
            for r in rows
        ]
        ids = sorted({c.incident_id for c in calls if c.incident_id is not None})
        titles: dict[int, str] = {}
        if ids:
            for inc_id, title in await session.execute(
                select(Incident.id, Incident.title).where(Incident.id.in_(ids))
            ):
                titles[int(inc_id)] = str(title)
    return calls, titles


async def _all_time(sm: async_sessionmaker[AsyncSession], since: datetime) -> dict[str, Any]:
    async with sm() as session:
        calls, cost = (
            await session.execute(
                select(func.count(LLMCall.id), func.coalesce(func.sum(LLMCall.cost_usd), 0.0))
            )
        ).one()
        with_llm, incident_cost = (
            await session.execute(
                select(
                    func.count(Incident.id), func.coalesce(func.sum(Incident.llm_cost_usd), 0.0)
                ).where(Incident.tokens_used > 0)
            )
        ).one()
        opened_today = await session.scalar(
            select(func.count(Incident.id)).where(Incident.opened_at >= since)
        )
        deterministic = await session.scalar(
            select(func.count(Incident.id)).where(
                Incident.opened_at >= since,
                Incident.degraded_mode.is_(True),
                Incident.rca_status.is_not(None),
            )
        )
    n = int(with_llm or 0)
    return {
        "calls": int(calls or 0),
        "cost_usd": round(float(cost or 0.0), 6),
        "incidents_with_llm": n,
        "cost_per_incident_usd": round(float(incident_cost or 0.0) / n, 6) if n else None,
        "incidents_opened_today": int(opened_today or 0),
        "deterministic_rcas_today": int(deterministic or 0),
    }


def _top_incidents(calls: list[CallRow], titles: dict[int, str]) -> list[dict[str, Any]]:
    acc: dict[int, dict[str, Any]] = defaultdict(lambda: {"calls": 0, "tokens": 0, "cost_usd": 0.0})
    for c in calls:
        if c.incident_id is None:
            continue
        g = acc[c.incident_id]
        g["calls"] += 1
        g["tokens"] += c.input_tokens + c.output_tokens
        g["cost_usd"] += c.cost_usd
    ranked = sorted(acc.items(), key=lambda kv: (-kv[1]["cost_usd"], kv[0]))[:TOP_INCIDENTS]
    return [
        {
            "incident_id": format_id("INC", inc),
            "title": titles.get(inc),
            "calls": g["calls"],
            "tokens": g["tokens"],
            "cost_usd": round(g["cost_usd"], 6),
        }
        for inc, g in ranked
    ]


def _budget(gateway: Any, fallback_budget: float) -> dict[str, Any]:
    meter = getattr(gateway, "meter", None)
    daily = float(getattr(meter, "daily_budget_usd", fallback_budget))
    spent = float(getattr(meter, "today_total", 0.0))
    return {
        "daily_usd": daily,
        "spent_usd": round(spent, 6),
        "remaining_usd": round(max(0.0, daily - spent), 6),
        "used_ratio": round(min(1.0, spent / daily), 4) if daily > 0 else 1.0,
        "over_budget": bool(getattr(meter, "over_budget", daily <= 0)),
    }


@router.get("/cost", response_model=CostOut)
async def get_cost(request: Request, app_state: StateDep) -> CostOut:
    now = utcnow()
    settings = app_state.settings
    gateway = _gateway(request)
    model_rca = str(getattr(gateway, "model_rca", settings.llm_model_rca))
    model_fast = str(getattr(gateway, "model_fast", settings.llm_model_fast))
    meter = getattr(gateway, "meter", None)
    prices = getattr(meter, "prices", None)
    if not isinstance(prices, PriceTable):
        prices = _prices(settings.llm_config_path)
    status = getattr(gateway, "status", None) if gateway is not None else None

    llm: dict[str, Any] = {
        "status": status or "unknown",
        "degraded_reason": getattr(gateway, "degraded_reason", None),
        "budget": _budget(gateway, settings.llm_daily_budget_usd),
        "routing": routing_table(model_rca, model_fast),
        "today": llm_summary([], prices=prices, model_rca=model_rca, model_fast=model_fast),
        "top_incidents": [],
        "all_time": None,
    }
    sm = getattr(app_state.repo, "_sm", None) if app_state.repo is not None else None
    if sm is not None:
        midnight = datetime.combine(now.astimezone(UTC).date(), time.min, tzinfo=UTC)
        try:
            calls, titles = await _calls_since(sm, midnight)
            llm["today"] = llm_summary(
                calls, prices=prices, model_rca=model_rca, model_fast=model_fast
            )
            llm["top_incidents"] = _top_incidents(calls, titles)
            llm["all_time"] = await _all_time(sm, midnight)
        except SQLAlchemyError:
            log.exception("cost summary: llm_calls query failed")

    cfg = _cost_config(cost_config_path())
    recs, checked = scale_in_recommendations(app_state.store, app_state.catalog, cfg, now)
    infra = {
        "rates": cfg.rates,
        "idle_rule": {
            "window_s": cfg.idle_window_s,
            "cpu_pct_below": cfg.idle_cpu_pct,
            "mem_pct_below": cfg.idle_mem_pct,
            "min_replicas": 2,
        },
        "services_checked": checked,
        "recommendations": recs,
        "potential_savings_usd_month": round(
            sum(float(r["est_savings_usd_month"]) for r in recs), 2
        ),
    }
    return CostOut(generated_at=iso_z(now), llm=llm, infra=infra)
