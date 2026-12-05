"""Dependency graph: catalog (declared edges) merged with telemetry (discovered edges).

Pure functions over a `Catalog` and a `TelemetryStore`; the API and, later, the correlator use them.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Literal

from pydantic import BaseModel

from sentinel_brain.catalog import Catalog, Criticality, NodeKind, ServiceSpec
from sentinel_brain.collectors.model import EdgeSample, ServiceSnapshot
from sentinel_brain.collectors.store import TelemetryStore

NodeStatus = Literal["healthy", "degraded", "down", "unknown"]

# Undeclared dependencies discovered from telemetry are shown with this kind and criticality.
UNDECLARED_KIND: NodeKind = "service"
UNDECLARED_CRITICALITY: Criticality = "low"


class GraphNode(BaseModel):
    id: str
    kind: NodeKind
    status: NodeStatus
    criticality: Criticality
    version: str | None


class GraphEdge(BaseModel):
    source: str
    target: str
    declared: bool
    discovered: bool
    rps: float | None
    error_rate: float | None


class BlastRadius(BaseModel):
    incident_id: str
    root: str
    affected: list[str]


class Graph(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    blast_radius: BlastRadius | None = None


def round_or_none(value: float | None, digits: int) -> float | None:
    """Round for the API; None for missing or non-finite values (NaN is not valid JSON)."""
    if value is None or not math.isfinite(value):
        return None
    return round(value, digits)


def _container_status(snap: ServiceSnapshot | None) -> NodeStatus:
    """Status from Docker alone (databases, caches and undeclared nodes have no SLO)."""
    if snap is None or snap.health == "unknown":
        return "unknown"
    if snap.health == "down" or snap.replicas == 0:
        return "down"
    if snap.health in ("unhealthy", "starting"):
        return "degraded"
    return "healthy"


def derive_status(spec: ServiceSpec, snap: ServiceSnapshot | None) -> NodeStatus:
    """healthy | degraded | down | unknown for one catalog entry.

    unknown: no snapshot yet or Docker health unknown. down: container down or no running
    replicas. degraded: container unhealthy/starting or (app services only) p95 or error rate over
    the SLO. Values exactly at the SLO are within it.
    """
    status = _container_status(snap)
    if status != "healthy" or snap is None or spec.kind != "service" or spec.slo is None:
        return status
    p95 = snap.get("p95_ms")
    err = snap.get("error_rate")
    if p95 is not None and p95 > spec.slo.latency_p95_ms:
        return "degraded"
    if err is not None and err > spec.slo.error_rate:
        return "degraded"
    return "healthy"


def _aggregate(samples: list[EdgeSample]) -> tuple[float, float | None]:
    """Total rps and rps-weighted error rate of all observations of one (source, target) pair."""
    rps = sum(s.rps for s in samples if math.isfinite(s.rps) and s.rps > 0)
    rated = [
        (s.rps, s.error_rate)
        for s in samples
        if s.error_rate is not None and math.isfinite(s.error_rate) and math.isfinite(s.rps)
    ]
    if not rated:
        return rps, None
    weight = sum(max(r, 0.0) for r, _ in rated)
    if weight > 0:
        return rps, sum(max(r, 0.0) * e for r, e in rated) / weight
    return rps, sum(e for _, e in rated) / len(rated)


def _discovered(store: TelemetryStore, min_rps: float) -> dict[tuple[str, str], GraphEdge]:
    grouped: dict[tuple[str, str], list[EdgeSample]] = defaultdict(list)
    for sample in store.edges():
        if sample.source != sample.target:
            grouped[(sample.source, sample.target)].append(sample)
    out: dict[tuple[str, str], GraphEdge] = {}
    for (source, target), samples in grouped.items():
        rps, err = _aggregate(samples)
        if rps < min_rps:
            continue
        out[(source, target)] = GraphEdge(
            source=source,
            target=target,
            declared=False,
            discovered=True,
            rps=round_or_none(rps, 2),
            error_rate=round_or_none(err, 4),
        )
    return out


def build_graph(
    catalog: Catalog,
    store: TelemetryStore,
    *,
    blast_radius: BlastRadius | None = None,
    min_rps: float = 0.01,
) -> Graph:
    """One node per catalog entry (catalog order) plus any undeclared node seen in a discovered
    edge (sorted, after the catalog); edges are the union of declared and discovered ones, sorted
    by (source, target). Discovered edges below `min_rps` are ignored."""
    latest = store.latest_all()
    nodes: list[GraphNode] = []
    for spec in catalog.services:
        snap = latest.get(spec.name)
        nodes.append(
            GraphNode(
                id=spec.name,
                kind=spec.kind,
                status=derive_status(spec, snap),
                criticality=spec.criticality,
                version=snap.version if snap is not None and spec.kind == "service" else None,
            )
        )

    edges = _discovered(store, min_rps)
    for source, target in catalog.declared_edges():
        found = edges.get((source, target))
        if found is not None:
            edges[(source, target)] = found.model_copy(update={"declared": True})
        else:
            edges[(source, target)] = GraphEdge(
                source=source,
                target=target,
                declared=True,
                discovered=False,
                rps=None,
                error_rate=None,
            )

    known = set(catalog.names())
    extra = sorted({n for pair in edges for n in pair} - known)
    for name in extra:
        snap = latest.get(name)
        nodes.append(
            GraphNode(
                id=name,
                kind=UNDECLARED_KIND,
                status=_container_status(snap),
                criticality=UNDECLARED_CRITICALITY,
                version=snap.version if snap is not None else None,
            )
        )

    return Graph(
        nodes=nodes,
        edges=[edges[key] for key in sorted(edges)],
        blast_radius=blast_radius,
    )
