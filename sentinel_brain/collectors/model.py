"""Telemetry value types shared by collectors, the ring buffer, detection and the API."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final, Literal, get_args

Signal = Literal[
    "rps", "p95_ms", "error_rate", "cpu_pct", "mem_pct", "mem_mb", "restarts", "db_pool_in_use"
]
SIGNALS: Final[tuple[Signal, ...]] = get_args(Signal)

# Docker health of a container: from State.Health.Status, `none` when no healthcheck is defined,
# `down` when the container is not running.
ContainerHealth = Literal["healthy", "unhealthy", "starting", "none", "down"]
# Rolled up per service (worst replica wins); `unknown` before the first Docker sample.
ServiceHealth = Literal["healthy", "unhealthy", "starting", "down", "unknown"]

EdgeKind = Literal["http", "dependency"]


@dataclass(frozen=True, slots=True)
class PromServiceSample:
    """Per-service request metrics from one Prometheus poll. None = no data (e.g. no traffic)."""

    service: str
    rps: float | None = None
    p95_ms: float | None = None
    error_rate: float | None = None
    db_pool_in_use: float | None = None


@dataclass(frozen=True, slots=True)
class EdgeSample:
    """Observed calls source -> target (http_client_requests_total or dependency_calls_total)."""

    source: str
    target: str
    kind: EdgeKind
    rps: float
    error_rate: float | None = None


@dataclass(frozen=True, slots=True)
class PromPoll:
    ts: datetime
    services: Mapping[str, PromServiceSample]
    edges: tuple[EdgeSample, ...] = ()
    targets_up: Mapping[str, int] = field(default_factory=dict)  # service -> number of UP targets


@dataclass(frozen=True, slots=True)
class ContainerSample:
    service: str
    container: str  # container name, e.g. sentinel-orders-1
    container_id: str
    version: str | None
    running: bool
    health: ContainerHealth
    restarts: int
    cpu_pct: float | None  # percent of ONE core (100 = one full core); None until two samples exist
    mem_mb: float | None
    mem_pct: float | None  # of the container memory limit
    exit_code: int | None = None
    oom_killed: bool = False


@dataclass(frozen=True, slots=True)
class DockerPoll:
    ts: datetime
    containers: tuple[ContainerSample, ...]


@dataclass(frozen=True, slots=True)
class DockerEvent:
    ts: datetime
    service: str | None
    container: str
    action: str  # start | stop | die | kill | oom | restart | health_status: healthy | ...
    exit_code: int | None = None
    attributes: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LogRecord:
    ts: datetime
    service: str
    container: str
    level: str  # DEBUG | INFO | WARNING | ERROR | CRITICAL (upper-case)
    msg: str
    trace_id: str | None = None
    fields: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LogTemplateHit:
    ts: datetime
    service: str
    template_id: int
    template: str
    level: str
    is_new: bool  # first time this template was seen for this service
    count: int  # total lines matched by this template so far (for this service)
    example: str  # the raw message that produced this hit (already size-capped)


@dataclass(frozen=True, slots=True)
class ServiceSnapshot:
    """One merged 5 s sample of a service: Prometheus + Docker. Stored in the ring buffer."""

    ts: datetime
    service: str
    values: Mapping[Signal, float | None]
    health: ServiceHealth
    replicas: int  # running containers
    version: str | None

    def get(self, signal: Signal) -> float | None:
        return self.values.get(signal)
