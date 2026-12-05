"""Shared builders for the Phase 3 detection tests (not a test module itself)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from sentinel_brain.catalog import Catalog, load_catalog
from sentinel_brain.collectors.model import (
    SIGNALS,
    ContainerSample,
    DockerEvent,
    DockerPoll,
    LogTemplateHit,
    PromPoll,
    PromServiceSample,
    ServiceHealth,
    ServiceSnapshot,
    Signal,
)
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.detection.config import DetectionConfig
from sentinel_brain.detection.engine import DetectionEngine
from sentinel_brain.detection.model import AnomalyUpdate
from sentinel_brain.settings import DEFAULT_SERVICES_PATH

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
STEP_S = 5.0
APP_SERVICES = ("gateway", "orders", "payments", "inventory")
CATALOG: Catalog = load_catalog(DEFAULT_SERVICES_PATH)

NORMAL: dict[str, float] = {
    "rps": 20.0,
    "p95_ms": 40.0,
    "error_rate": 0.0,
    "cpu_pct": 8.0,
    "mem_mb": 80.0,
    "mem_pct": 31.25,
    "db_pool_in_use": 1.0,
}

Overrides = Mapping[str, Mapping[str, object]]


def at(i: int) -> datetime:
    return T0 + timedelta(seconds=STEP_S * i)


def snapshot(
    ts: datetime, service: str = "orders", health: ServiceHealth = "healthy", **values: float
) -> ServiceSnapshot:
    vals: dict[Signal, float | None] = dict.fromkeys(SIGNALS)
    for name, value in values.items():
        assert name in SIGNALS, name
        vals[name] = value
    return ServiceSnapshot(
        ts=ts, service=service, values=vals, health=health, replicas=1, version="v1"
    )


class Sim:
    """Drives a TelemetryStore + DetectionEngine one 5 s tick at a time, like the Monitor agent."""

    def __init__(self, config: DetectionConfig | None = None) -> None:
        self.config = config or DetectionConfig()
        self.store = TelemetryStore(retention_s=1800, step_s=STEP_S)
        self.engine = DetectionEngine(self.config, CATALOG)
        self.i = 0
        self.updates: list[AnomalyUpdate] = []

    @property
    def ts(self) -> datetime:
        """Timestamp of the NEXT tick."""
        return at(self.i)

    def tick(self, overrides: Overrides | None = None) -> list[AnomalyUpdate]:
        ts = at(self.i)
        services: dict[str, PromServiceSample] = {}
        containers: list[ContainerSample] = []
        for svc in APP_SERVICES:
            o: dict[str, object] = {**NORMAL, **(overrides or {}).get(svc, {})}
            services[svc] = PromServiceSample(
                svc,
                rps=_f(o["rps"]),
                p95_ms=_f(o["p95_ms"]),
                error_rate=_f(o["error_rate"]),
                db_pool_in_use=_f(o["db_pool_in_use"]),
            )
            containers.append(
                ContainerSample(
                    service=svc,
                    container=f"sentinel-{svc}-1",
                    container_id=f"id-{svc}",
                    version="v1",
                    running=bool(o.get("running", True)),
                    health=o.get("health", "healthy"),  # type: ignore[arg-type]
                    restarts=0,
                    cpu_pct=_f(o["cpu_pct"]),
                    mem_mb=_f(o["mem_mb"]),
                    mem_pct=_f(o["mem_pct"]),
                )
            )
        self.store.record_prom(PromPoll(ts=ts, services=services))
        self.store.record_docker(DockerPoll(ts=ts, containers=tuple(containers)))
        self.store.merge(ts, expected=APP_SERVICES)
        ups = self.engine.process(ts, self.store)
        self.updates.extend(ups)
        self.i += 1
        return ups

    def run(self, n: int, overrides: Overrides | None = None) -> list[AnomalyUpdate]:
        out: list[AnomalyUpdate] = []
        for _ in range(n):
            out.extend(self.tick(overrides))
        return out

    def warm(self) -> None:
        """Run normal ticks until the warm-up is complete (and then one more)."""
        n = int(self.config.warmup_s / STEP_S) + 1
        ups = self.run(n)
        assert ups == [], ups

    def event(self, action: str, service: str | None = "inventory", **kw: object) -> DockerEvent:
        ev = DockerEvent(
            ts=kw.pop("ts", self.ts - timedelta(seconds=2)),  # type: ignore[arg-type]
            service=service,
            container=f"sentinel-{service}-1",
            action=action,
            **kw,  # type: ignore[arg-type]
        )
        self.store.record_event(ev)
        return ev

    def log(
        self,
        template_id: int,
        count: int,
        *,
        service: str = "orders",
        level: str = "ERROR",
        template: str = "payment failed for order <NUM>",
    ) -> None:
        self.store.record_log(
            LogTemplateHit(
                ts=self.ts - timedelta(seconds=1),
                service=service,
                template_id=template_id,
                template=template,
                level=level,
                is_new=count == 1,
                count=count,
                example=template,
            )
        )


def _f(value: object) -> float | None:
    return None if value is None else float(value)  # type: ignore[arg-type]


def opened(updates: list[AnomalyUpdate], **match: str) -> list[AnomalyUpdate]:
    return [u for u in updates if u.kind == "opened" and _matches(u, match)]


def closed(updates: list[AnomalyUpdate], **match: str) -> list[AnomalyUpdate]:
    return [u for u in updates if u.kind == "closed" and _matches(u, match)]


def _matches(u: AnomalyUpdate, match: Mapping[str, str]) -> bool:
    c = u.candidate
    return all(getattr(c, k) == v for k, v in match.items())
