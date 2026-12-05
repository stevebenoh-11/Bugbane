"""Shared builders for the Phase 4 Diagnoser, grounding and RCA persistence tests."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sentinel_brain.correlation.model import Category, IncidentAssessment, RootCandidate
from sentinel_brain.investigation.model import (
    EvidenceItem,
    Inventory,
    InvestigationContext,
    TraceStep,
)
from sentinel_brain.llm.gateway import GatewayStatus
from sentinel_brain.llm.provider import (
    LLMError,
    LLMUsage,
    Message,
    ModelTier,
    ToolSpec,
    ToolTurn,
)

T0 = datetime(2026, 12, 5, 10, 15, 30, tzinfo=UTC)

INVENTORY = Inventory(
    services=frozenset({"gateway", "orders", "payments", "inventory", "shop-db", "redis"}),
    containers=frozenset({"sentinel-orders-1", "sentinel-payments-1"}),
    versions=frozenset({"v1", "v2", "payments:v1", "payments:v2", "orders:v1"}),
)


def evidence_items() -> list[EvidenceItem]:
    """EV-0001 orders memory metric, EV-0002 orders OOM event, EV-0003 payments deploy."""
    return [
        EvidenceItem(
            id=1,
            kind="metric",
            source="prometheus:mem_mb{service=orders}",
            summary="orders memory 80 -> 171 MB in 3 min, slope 0.5 MB/s",
            payload={"values": {"mem_mb": 171.0, "slope_mb_s": 0.5}, "entities": ["orders"]},
            captured_at=T0,
            service="orders",
        ),
        EvidenceItem(
            id=2,
            kind="event",
            source="docker:events",
            summary="sentinel-orders-1 oom",
            payload={"action": "oom", "entities": ["sentinel-orders-1"]},
            captured_at=T0,
            service="orders",
        ),
        EvidenceItem(
            id=3,
            kind="deploy",
            source="deployments",
            summary="payments v2 deployed",
            payload={"version": "v2", "entities": ["payments", "payments:v2"]},
            captured_at=T0,
            service="payments",
        ),
    ]


def context(
    *,
    root: str = "orders",
    category: Category = "resource_exhaustion",
    candidates: Sequence[str] = ("orders", "gateway"),
) -> InvestigationContext:
    return InvestigationContext(
        incident_id=1,
        assessment=IncidentAssessment(
            title="orders memory exhaustion",
            severity="critical",
            category=category,
            root_service=root,
            root_candidates=tuple(
                RootCandidate(service=s, rank=i, score=1.0 / i, reasons=("earliest anomaly",))
                for i, s in enumerate(candidates, start=1)
            ),
            affected_services=("orders", "gateway"),
            priority_score=80.0,
            priority_breakdown={},
        ),
        anomalies=(),
        anomaly_explanations={},
        changes=(),
        inventory=INVENTORY,
        now=T0,
    )


def claim(
    text: str, ev: str, entity: str | None = None, value: float | None = None
) -> dict[str, Any]:
    return {"text": text, "evidence_id": ev, "entity": entity, "value": value}


def hypothesis(
    root: str = "orders",
    category: str = "resource_exhaustion",
    *,
    claims: list[dict[str, Any]] | None = None,
    evidence_ids: list[str] | None = None,
    llm_confidence: float = 0.9,
    explanation: str = "orders leaks memory at 0.5 MB/s and was OOM-killed.",
) -> dict[str, Any]:
    return {
        "root_service": root,
        "category": category,
        "explanation": explanation,
        "evidence_ids": evidence_ids or ["EV-0001", "EV-0002"],
        "claims": claims
        if claims is not None
        else [
            claim("orders memory grows 0.5 MB/s", "EV-0001", "orders", 0.5),
            claim("sentinel-orders-1 was OOM-killed", "EV-0002", "sentinel-orders-1"),
        ],
        "llm_confidence": llm_confidence,
    }


def rca_json(*hyps: dict[str, Any], status: str = "CONCLUSIVE", **kw: Any) -> str:
    body: dict[str, Any] = {
        "status": status,
        "summary": "orders is leaking memory.",
        "hypotheses": list(hyps) or [hypothesis()],
        "missing_information": [],
    }
    body.update(kw)
    return json.dumps(body)


@dataclass
class FakeGateway:
    """Returns the queued replies in order (str -> text, LLMError -> raised)."""

    replies: list[str | LLMError]
    calls: list[dict[str, Any]] = field(default_factory=list)
    model: str = "fake-rca"

    @property
    def status(self) -> GatewayStatus:
        return "ok"

    @property
    def degraded_reason(self) -> str | None:
        return None

    def model_for(self, tier: ModelTier) -> str:
        return self.model

    async def complete_json(
        self,
        *,
        agent: str,
        incident_id: int | None,
        prompt_version: str,
        system: str,
        messages: Sequence[Message],
        schema: dict[str, Any],
        tier: ModelTier = "rca",
        max_tokens: int = 4096,
        timeout_s: float = 60.0,
    ) -> tuple[str, LLMUsage, float]:
        self.calls.append(
            {
                "agent": agent,
                "incident_id": incident_id,
                "prompt_version": prompt_version,
                "system": system,
                "messages": list(messages),
                "schema": schema,
                "tier": tier,
            }
        )
        reply = self.replies.pop(0)
        if isinstance(reply, LLMError):
            raise reply
        usage = LLMUsage(model=self.model, input_tokens=1000, output_tokens=200, latency_ms=12.0)
        return reply, usage, 0.01

    async def chat_tools(
        self,
        *,
        agent: str,
        incident_id: int | None,
        prompt_version: str,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec],
        tier: ModelTier = "rca",
        max_tokens: int = 4096,
        timeout_s: float = 60.0,
    ) -> tuple[ToolTurn, float]:
        raise NotImplementedError


@dataclass
class RecordingTrace:
    steps: list[tuple[int, TraceStep]] = field(default_factory=list)

    async def emit(self, incident_id: int, step: TraceStep) -> None:
        self.steps.append((incident_id, step))
