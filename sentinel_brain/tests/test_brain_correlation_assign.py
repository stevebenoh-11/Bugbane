"""Correlation grouping: anomalies within 120 s and 2 hops join one active incident (8.3)."""

from __future__ import annotations

from datetime import datetime, timedelta

from sentinel_brain.catalog import load_catalog
from sentinel_brain.correlation.assess import assess
from sentinel_brain.correlation.callgraph import CallGraph
from sentinel_brain.correlation.correlator import assign
from sentinel_brain.correlation.model import AnomalyRef, IncidentRef
from sentinel_brain.detection.model import DetectorName, Severity
from sentinel_brain.settings import DEFAULT_SERVICES_PATH
from sentinel_brain.tests.brain_api_support import T0

CATALOG = load_catalog(DEFAULT_SERVICES_PATH)
GRAPH = CallGraph.from_catalog(CATALOG)


def _at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _anomaly(
    id_: int,
    service: str,
    signal: str = "p95_ms",
    *,
    start: float = 0.0,
    end: float | None = None,
    detector: DetectorName = "ewma",
    severity: Severity = "warning",
) -> AnomalyRef:
    return AnomalyRef(
        id=id_,
        service=service,
        signal=signal,
        detector=detector,
        kind="observed",
        severity=severity,
        score=0.8,
        started_at=_at(start),
        ended_at=None if end is None else _at(end),
    )


def _incident(id_: int, *anomalies: AnomalyRef, state: str = "OPEN") -> IncidentRef:
    return IncidentRef(
        id=id_, state=state, opened_at=min(a.started_at for a in anomalies), anomalies=anomalies
    )


def test_dependency_chain_correlates_into_one_incident_with_downstream_root() -> None:
    """S5: inventory slow -> orders slow -> gateway slow; one incident, root inventory."""
    inventory = _anomaly(1, "inventory", start=0)
    assert assign(inventory, [], GRAPH, now=_at(0)) is None  # opens incident 7
    incident = _incident(7, inventory)

    orders = _anomaly(2, "orders", start=10)
    assert assign(orders, [incident], GRAPH, now=_at(10)) == 7
    incident = _incident(7, inventory, orders)

    gateway = _anomaly(3, "gateway", start=15)
    assert assign(gateway, [incident], GRAPH, now=_at(15)) == 7
    incident = _incident(7, inventory, orders, gateway)

    result = assess(incident.anomalies, GRAPH, CATALOG, [], now=_at(20))
    assert result.root_service == "inventory"
    assert result.category == "dependency_failure"
    assert "inventory" in result.title
    assert result.title == "inventory latency degradation affecting orders, gateway"
    assert result.affected_services == ("inventory", "gateway", "orders")
    root = result.root_candidates[0]
    assert root.rank == 1 and root.service == "inventory"
    assert root.reasons == ("downstream-most of 3 anomalous services", "earliest anomaly")
    assert [c.service for c in result.root_candidates] == ["inventory", "orders", "gateway"]
    assert result.root_candidates[1].reasons[1] == "first anomaly +10s after inventory"


def test_anomaly_long_after_closed_incident_opens_a_new_one() -> None:
    incident = _incident(1, _anomaly(1, "inventory", start=0, end=60))
    late = _anomaly(2, "inventory", start=60 + 600)
    assert assign(late, [incident], GRAPH, now=_at(660)) is None


def test_anomaly_within_window_of_last_activity_joins() -> None:
    incident = _incident(1, _anomaly(1, "inventory", start=0, end=60))
    soon = _anomaly(2, "orders", start=60 + 120)
    assert assign(soon, [incident], GRAPH, now=_at(180)) == 1
    too_late = _anomaly(3, "orders", start=60 + 121)
    assert assign(too_late, [incident], GRAPH, now=_at(181)) is None


def test_open_anomalies_keep_incident_active() -> None:
    incident = _incident(1, _anomaly(1, "inventory", start=0))  # still open
    later = _anomaly(2, "gateway", start=900)
    assert assign(later, [incident], GRAPH, now=_at(900)) == 1


def test_terminal_incidents_never_match() -> None:
    for state in ("RESOLVED", "ESCALATED", "FAILED"):
        incident = _incident(1, _anomaly(1, "inventory", start=0), state=state)
        assert assign(_anomaly(2, "inventory", start=5), [incident], GRAPH, now=_at(5)) is None


def test_services_too_far_apart_do_not_group() -> None:
    graph = CallGraph.from_edges([("a", "b"), ("b", "c"), ("c", "d")])
    incident = _incident(1, _anomaly(1, "a"))
    assert assign(_anomaly(2, "c", start=5), [incident], graph, now=_at(5)) == 1
    assert assign(_anomaly(3, "d", start=5), [incident], graph, now=_at(5)) is None


def test_unknown_services_match_only_themselves() -> None:
    incident = _incident(1, _anomaly(1, "mystery"))
    assert assign(_anomaly(2, "mystery", start=5), [incident], GRAPH, now=_at(5)) == 1
    assert assign(_anomaly(3, "gateway", start=5), [incident], GRAPH, now=_at(5)) is None


def test_best_match_prefers_fewer_hops_then_recent_activity_then_lowest_id() -> None:
    far = _incident(1, _anomaly(1, "shop-db", start=0))  # gateway -> shop-db = 2 hops
    near = _incident(2, _anomaly(2, "orders", start=0, end=5))  # 1 hop
    anomaly = _anomaly(3, "gateway", start=10)
    assert assign(anomaly, [far, near], GRAPH, now=_at(10)) == 2

    older = _incident(5, _anomaly(4, "orders", start=0, end=5))
    newer = _incident(6, _anomaly(5, "inventory", start=0, end=8))
    assert assign(anomaly, [older, newer], GRAPH, now=_at(10)) == 6

    a = _incident(9, _anomaly(6, "orders", start=0, end=5))
    b = _incident(8, _anomaly(7, "inventory", start=0, end=5))
    assert assign(anomaly, [a, b], GRAPH, now=_at(10)) == 8
