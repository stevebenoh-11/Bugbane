"""Shared builders for the Phase 4 investigation tests (not a test module itself).

A synthetic TelemetryStore per scenario (S1 memory leak, S3 bad deploy, S4 crash, S5 latency
cascade), an `InvestigationContext` for it, an in-memory evidence sink and trace sink, and a
hand-written fake `LLMGateway` (no dependency on the real LLM client).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sentinel_brain.catalog import Catalog, load_catalog
from sentinel_brain.collectors.model import (
    ContainerSample,
    DockerEvent,
    DockerPoll,
    EdgeSample,
    LogTemplateHit,
    PromPoll,
    PromServiceSample,
)
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.correlation.model import (
    AnomalyRef,
    Category,
    ChangeEvent,
    IncidentAssessment,
    RootCandidate,
)
from sentinel_brain.detection.model import DetectorName
from sentinel_brain.investigation.model import (
    EvidenceDraft,
    EvidenceItem,
    InvestigationContext,
    TraceStep,
)
from sentinel_brain.investigation.precollect import build_inventory
from sentinel_brain.llm.gateway import GatewayStatus
from sentinel_brain.llm.provider import (
    LLMError,
    LLMUsage,
    Message,
    ModelTier,
    ToolCall,
    ToolSpec,
    ToolTurn,
)
from sentinel_brain.settings import DEFAULT_SERVICES_PATH

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
APPS = ("gateway", "orders", "payments", "inventory")
CATALOG: Catalog = load_catalog(DEFAULT_SERVICES_PATH)
EDGES = (
    EdgeSample("gateway", "orders", "http", 16.0, 0.0),
    EdgeSample("gateway", "inventory", "http", 4.0, 0.0),
    EdgeSample("orders", "payments", "http", 16.0, 0.0),
    EdgeSample("orders", "inventory", "http", 16.0, 0.0),
)
NORMAL: dict[str, float] = {
    "rps": 20.0,
    "p95_ms": 40.0,
    "error_rate": 0.0,
    "cpu_pct": 8.0,
    "mem_mb": 80.0,
    "mem_pct": 31.25,
    "db_pool_in_use": 1.0,
}


def at(tick: int) -> datetime:
    return T0 + timedelta(seconds=5 * tick)


class World:
    """Fills a TelemetryStore one 5 s tick at a time; `fault(tick)` gives per-service overrides."""

    def __init__(self) -> None:
        self.store = TelemetryStore(step_s=5)
        self.tick_no = 0
        self.versions: dict[str, str] = dict.fromkeys(APPS, "v1")
        self.down: set[str] = set()
        self.oom: set[str] = set()

    def run(
        self, n: int, fault: Callable[[int], Mapping[str, Mapping[str, float]]] | None = None
    ) -> None:
        for _ in range(n):
            self.tick((fault or (lambda _t: {}))(self.tick_no))

    def tick(self, overrides: Mapping[str, Mapping[str, float]]) -> None:
        ts = at(self.tick_no)
        self.tick_no += 1
        services = {}
        containers = []
        for s in APPS:
            v = {**NORMAL, **overrides.get(s, {})}
            services[s] = PromServiceSample(
                s,
                rps=v["rps"],
                p95_ms=v["p95_ms"],
                error_rate=v["error_rate"],
                db_pool_in_use=v["db_pool_in_use"],
            )
            running = s not in self.down
            containers.append(
                ContainerSample(
                    service=s,
                    container=f"sentinel-{s}-1",
                    container_id=f"id-{s}",
                    version=self.versions[s],
                    running=running,
                    health="healthy" if running else "down",
                    restarts=0,
                    cpu_pct=v["cpu_pct"] if running else None,
                    mem_mb=v["mem_mb"] if running else None,
                    mem_pct=v["mem_pct"] if running else None,
                    exit_code=None if running else 137,
                    oom_killed=s in self.oom,
                )
            )
        self.store.record_prom(PromPoll(ts=ts, services=services, edges=EDGES))
        self.store.record_docker(DockerPoll(ts=ts, containers=tuple(containers)))
        self.store.merge(ts, expected=APPS)

    @property
    def now(self) -> datetime:
        return at(self.tick_no - 1)

    def log(
        self, service: str, template_id: int, template: str, *, count: int, level: str = "ERROR",
        example: str | None = None, ts: datetime | None = None,
    ) -> None:  # fmt: skip
        self.store.record_log(
            LogTemplateHit(
                ts=ts or self.now,
                service=service,
                template_id=template_id,
                template=template,
                level=level,
                is_new=count == 1,
                count=count,
                example=example or template,
            )
        )

    def event(self, service: str, action: str, ts: datetime, exit_code: int | None = None) -> None:
        self.store.record_event(
            DockerEvent(
                ts=ts,
                service=service,
                container=f"sentinel-{service}-1",
                action=action,
                exit_code=exit_code,
            )
        )


def anomaly(
    aid: int,
    service: str,
    signal: str,
    tick: int,
    *,
    detector: DetectorName = "ewma",
    score: float = 0.9,
    kind: str = "observed",
) -> AnomalyRef:
    return AnomalyRef(
        id=aid,
        service=service,
        signal=signal,
        detector=detector,
        kind=kind,  # type: ignore[arg-type]
        severity="critical",
        score=score,
        started_at=at(tick),
    )


def assessment(
    root: str, category: Category, others: Sequence[str] = (), title: str = "incident"
) -> IncidentAssessment:
    candidates = [RootCandidate(root, 1, 0.9, ("earliest anomaly", "downstream-most"))]
    candidates += [RootCandidate(s, i + 2, 0.4, ("anomalous",)) for i, s in enumerate(others)]
    return IncidentAssessment(
        title=title,
        severity="critical",
        category=category,
        root_service=root,
        root_candidates=tuple(candidates),
        affected_services=(root, *sorted(others)),
        priority_score=80.0,
        priority_breakdown={},
    )


def context(
    world: World,
    anomalies: Sequence[AnomalyRef],
    explanations: Mapping[int, str],
    assess: IncidentAssessment,
    changes: Sequence[ChangeEvent] = (),
    incident_id: int = 7,
) -> InvestigationContext:
    return InvestigationContext(
        incident_id=incident_id,
        assessment=assess,
        anomalies=tuple(anomalies),
        anomaly_explanations=dict(explanations),
        changes=tuple(changes),
        inventory=build_inventory(CATALOG, world.store, changes),
        now=world.now,
    )


# ---------- scenarios ----------
def s5() -> tuple[World, InvestigationContext]:
    """inventory p95 spike (tick 60) cascading to orders (62) and gateway (63)."""
    w = World()
    w.run(60)

    def fault(t: int) -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {"inventory": {"p95_ms": 1200.0}}
        if t >= 62:
            out["orders"] = {"p95_ms": 1300.0}
        if t >= 63:
            out["gateway"] = {"p95_ms": 1400.0}
        return out

    w.run(12, fault)
    w.log(
        "orders",
        4,
        "timeout calling inventory <*>",
        count=37,
        example="timeout calling inventory /stock/42",
    )
    w.log("orders", 5, "slow request <*>", count=3, level="WARNING")
    w.event("inventory", "health_status: unhealthy", at(61))
    anomalies = [
        anomaly(1, "inventory", "p95_ms", 60),
        anomaly(2, "orders", "p95_ms", 62),
        anomaly(3, "gateway", "p95_ms", 63, detector="slo"),
    ]
    explanations = {
        1: "inventory p95 1200 ms vs baseline 40.0±0.5 ms (z=40.0, |z| >= 4).",
        2: "orders p95 1300 ms vs baseline 40.0±0.5 ms (z=42.0, |z| >= 4).",
        3: "gateway p95 1400 ms > SLO 500 ms for 3 samples.",
    }
    assess = assessment("inventory", "dependency_failure", ("orders", "gateway"))
    return w, context(w, anomalies, explanations, assess)


def s1() -> tuple[World, InvestigationContext]:
    """orders memory leak (0.5 MB/s), predictive anomaly."""
    w = World()
    w.run(60)
    w.run(60, lambda t: {"orders": {"mem_mb": 80.0 + 2.5 * (t - 59), "mem_pct": 40.0}})
    anomalies = [anomaly(11, "orders", "mem_mb", 100, detector="predictive", kind="predicted")]
    explanations = {11: "orders memory rising 0.50 MB/s (R²=0.99); limit 256 MB reached in ~3m40s."}
    return w, context(w, anomalies, explanations, assessment("orders", "resource_exhaustion"))


def s3() -> tuple[World, InvestigationContext]:
    """payments v1 -> v2 deploy, then payments errors and log errors."""
    w = World()
    w.run(60)
    w.versions["payments"] = "v2"
    w.run(20, lambda t: {"payments": {"error_rate": 0.3, "p95_ms": 340.0}})
    w.log("payments", 9, "unhandled exception in request handler: KeyError: <*>", count=55)
    changes = [ChangeEvent(at(59), "payments", "version_change", "v1 → v2")]
    anomalies = [
        anomaly(21, "payments", "error_rate", 63),
        anomaly(22, "payments", "log:9", 62, detector="log"),
        anomaly(23, "orders", "error_rate", 64),
    ]
    explanations = {
        21: "payments error rate 30.0% vs baseline 0.0±0.0% (z=50.0, |z| >= 4).",
        22: 'payments logged a new ERROR log template "unhandled exception" (1 line so far).',
        23: "orders error rate 12.0% vs baseline 0.0±0.0% (z=30.0, |z| >= 4).",
    }
    assess = assessment("payments", "bad_deployment", ("orders",))
    return w, context(w, anomalies, explanations, assess, changes)


def s4() -> tuple[World, InvestigationContext]:
    """inventory container dies (exit 137) and stays down; callers see errors."""
    w = World()
    w.run(60)
    w.down.add("inventory")
    w.event("inventory", "die", at(60), exit_code=137)
    w.run(10, lambda t: {"orders": {"error_rate": 0.5}})
    changes = [ChangeEvent(at(60), "inventory", "die", "exit 137")]
    anomalies = [
        anomaly(31, "inventory", "container", 60, detector="event"),
        anomaly(32, "orders", "error_rate", 62),
    ]
    explanations = {
        31: "inventory container sentinel-inventory-1 died with exit code 137.",
        32: "orders error rate 50.0% vs baseline 0.0±0.0% (z=60.0, |z| >= 4).",
    }
    assess = assessment("inventory", "crash", ("orders",))
    return w, context(w, anomalies, explanations, assess, changes)


# ---------- sinks and fake gateway ----------
class MemorySink:
    """EvidenceSink + TraceSink in memory."""

    def __init__(self, start_id: int = 1) -> None:
        self.items: list[EvidenceItem] = []
        self.steps: list[TraceStep] = []
        self._next = start_id

    async def add_evidence(
        self, incident_id: int, drafts: Sequence[EvidenceDraft]
    ) -> list[EvidenceItem]:
        out = []
        for d in drafts:
            out.append(
                EvidenceItem(
                    id=self._next,
                    kind=d.kind,
                    source=d.source,
                    summary=d.summary,
                    payload=d.payload,
                    captured_at=T0,
                    quarantined=d.quarantined,
                    service=d.service,
                )
            )
            self._next += 1
        self.items.extend(out)
        return out

    async def emit(self, incident_id: int, step: TraceStep) -> None:
        self.steps.append(step)


def store_now(drafts: Sequence[EvidenceDraft]) -> list[EvidenceItem]:
    return [
        EvidenceItem(
            id=i + 1,
            kind=d.kind,
            source=d.source,
            summary=d.summary,
            payload=d.payload,
            captured_at=T0,
            quarantined=d.quarantined,
            service=d.service,
        )
        for i, d in enumerate(drafts)
    ]


@dataclass
class FakeClock:
    t: float = 1000.0

    def __call__(self) -> float:
        return self.t


Script = Callable[[int, Sequence[Message]], ToolTurn]


def tool_turn(*calls: tuple[str, dict[str, Any]], text: str = "", n: int = 0) -> ToolTurn:
    return ToolTurn(
        assistant=Message(
            role="assistant",
            text=text,
            tool_calls=tuple(
                ToolCall(f"call-{n}-{i}", name, args) for i, (name, args) in enumerate(calls)
            ),
        ),
        stop_reason="tool_use" if calls else "end_turn",
        usage=LLMUsage(model="fake-model", input_tokens=100, output_tokens=10),
    )


@dataclass
class FakeGateway:
    """Hand-written LLMGateway: `script(round, messages)` returns the turn, or raises."""

    script: Script
    calls: list[dict[str, Any]] = field(default_factory=list)
    cost: float = 0.001
    on_call: Callable[[], None] | None = None
    error: LLMError | None = None
    fail_at: int = 0  # first round that raises `error`

    @property
    def status(self) -> GatewayStatus:
        return "ok"

    @property
    def degraded_reason(self) -> str | None:
        return None

    def model_for(self, tier: ModelTier) -> str:
        return "fake-model"

    async def complete_json(self, **kwargs: Any) -> tuple[str, LLMUsage, float]:
        raise NotImplementedError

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
        self.calls.append(
            {
                "agent": agent,
                "incident_id": incident_id,
                "prompt_version": prompt_version,
                "system": system,
                "messages": list(messages),
                "tools": list(tools),
                "tier": tier,
                "timeout_s": timeout_s,
            }
        )
        if self.on_call is not None:
            self.on_call()
        if self.error is not None and len(self.calls) - 1 >= self.fail_at:
            raise self.error
        return self.script(len(self.calls) - 1, messages), self.cost
