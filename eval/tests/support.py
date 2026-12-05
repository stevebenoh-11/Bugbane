"""Synthetic brain JSON for the eval tests (shapes follow docs/API.md and the live brain)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from eval.metrics import Json
from eval.scenarios import Scenario, load_scenarios

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
SCENARIOS = load_scenarios()


def sc(sid: str) -> Scenario:
    return SCENARIOS[sid]


def ts(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def claim(evidence: str, verified: bool = True, entity: str = "orders") -> Json:
    return {
        "text": f"claim on {evidence}",
        "evidence_id": evidence,
        "entity": entity,
        "value": 1.0,
        "verified": verified,
        "reason": None if verified else "entity not in inventory",
    }


def hyp(
    rank: int, service: str, category: str, claims: list[Json] | None = None, ref: int = 1
) -> Json:
    return {
        "id": f"HYP-{ref + rank:04d}",
        "rank": rank,
        "root_service": service,
        "category": category,
        "explanation": "synthetic",
        "evidence_ids": ["EV-0001", "EV-0002"],
        "claims": claims if claims is not None else [claim("EV-0001"), claim("EV-0002")],
        "llm_confidence": 0.9,
        "grounding_score": 1.0,
        "final_confidence": 0.9,
        "status": "accepted",
    }


def action(ref: int, action_id: str, service: str, state: str = "succeeded", **params: Any) -> Json:
    return {
        "id": f"ACT-{ref:04d}",
        "incident_id": "INC-0001",
        "plan_id": f"PLAN-{ref:04d}",
        "action_id": action_id,
        "params": {"service": service, **params},
        "risk_tier": "T1",
        "state": state,
        "origin": "planner",
        "started_at": ts(60 + ref),
        "finished_at": ts(70 + ref),
    }


def verification(ref: int, action_ref: int, outcome: str) -> Json:
    return {"id": f"VER-{ref:04d}", "action_id": f"ACT-{action_ref:04d}", "outcome": outcome}


def summary(
    ref: int,
    root: str,
    category: str = "unknown",
    state: str = "RESOLVED",
    affected: list[str] | None = None,
    opened_s: float = 40,
) -> Json:
    return {
        "id": f"INC-{ref:04d}",
        "title": f"{root} incident",
        "state": state,
        "root_service": root,
        "category": category,
        "affected_services": affected if affected is not None else [root],
        "opened_at": ts(opened_s),
        "resolved_at": ts(opened_s + 100) if state == "RESOLVED" else None,
        "mttd_s": 5.0,
        "degraded_mode": False,
        "security_flag": False,
        "tokens_used": 1000,
        "llm_cost_usd": 0.01,
    }


def detail(
    ref: int,
    root: str,
    category: str,
    *,
    state: str = "RESOLVED",
    hypotheses: list[Json] | None = None,
    actions: list[Json] | None = None,
    verifications: list[Json] | None = None,
    approvals: list[Json] | None = None,
    opened_s: float = 40,
    resolved_s: float | None = 160,
    degraded: bool = False,
    evidence: list[Json] | None = None,
    security_flag: bool = False,
    tokens: int = 1000,
    cost: float = 0.01,
    affected: list[str] | None = None,
) -> Json:
    d = summary(ref, root, category, state, affected, opened_s)
    d.update(
        {
            "opened_at": ts(opened_s),
            "resolved_at": ts(resolved_s) if resolved_s is not None else None,
            "rca_status": "CONCLUSIVE",
            "hypotheses": hypotheses if hypotheses is not None else [hyp(1, root, category)],
            "actions": actions or [],
            "verifications": verifications or [],
            "approvals": approvals or [],
            "evidence": evidence or [],
            "timeline": [{"ts": ts(opened_s), "kind": "detected", "message": "x", "ref": None}],
            "degraded_mode": degraded,
            "security_flag": security_flag,
            "tokens_used": tokens,
            "llm_cost_usd": cost,
        }
    )
    return d
