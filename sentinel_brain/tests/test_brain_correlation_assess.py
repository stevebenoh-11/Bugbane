"""Correlation assessment: root candidates, category, title, severity and priority (8.3)."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta

import pytest

from sentinel_brain.catalog import load_catalog
from sentinel_brain.correlation.assess import assess
from sentinel_brain.correlation.callgraph import CallGraph
from sentinel_brain.correlation.model import AnomalyRef, ChangeEvent
from sentinel_brain.detection.model import AnomalyKind, DetectorName, Severity
from sentinel_brain.settings import DEFAULT_SERVICES_PATH
from sentinel_brain.tests.brain_api_support import T0

CATALOG = load_catalog(DEFAULT_SERVICES_PATH)
GRAPH = CallGraph.from_catalog(CATALOG)
_IDS = itertools.count(1)


def _at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _anomaly(
    service: str,
    signal: str,
    *,
    start: float = 0.0,
    detector: DetectorName = "ewma",
    severity: Severity = "warning",
    kind: AnomalyKind = "observed",
) -> AnomalyRef:
    return AnomalyRef(
        id=next(_IDS),
        service=service,
        signal=signal,
        detector=detector,
        kind=kind,
        severity=severity,
        score=0.8,
        started_at=_at(start),
    )


def test_s5_priority_math_is_exact() -> None:
    anomalies = [
        _anomaly("inventory", "p95_ms", start=0),
        _anomaly("orders", "p95_ms", start=10),
        _anomaly("gateway", "p95_ms", start=15),
    ]
    result = assess(anomalies, GRAPH, CATALOG, [], now=_at(20))
    # 35*0.6 + 25*0.75 (inventory high) + 20*(2/3: gateway, orders call it) + 20*1 (gateway)
    assert result.priority_breakdown == {
        "severity": 21.0,
        "criticality": 18.8,
        "blast_radius": 13.3,
        "user_facing": 20.0,
    }
    assert result.priority_score == 73.1
    assert result.severity == "warning"
    scores = [c.score for c in result.root_candidates]
    assert scores == sorted(scores, reverse=True)
    assert scores[0] == pytest.approx(0.8)


def test_s1_predicted_memory_exhaustion() -> None:
    anomalies = [
        _anomaly("orders", "mem_mb", detector="predictive", kind="predicted", start=0),
        _anomaly("orders", "mem_mb", start=5),
    ]
    result = assess(anomalies, GRAPH, CATALOG, [], now=_at(10))
    assert result.root_service == "orders"
    assert result.category == "resource_exhaustion"
    assert result.title == "orders memory exhaustion predicted"
    assert result.affected_services == ("orders",)
    assert result.root_candidates[0].reasons[0] == "only anomalous service"
    # 35*0.6 + 25*0.75 + 20*(1/3: gateway) + 0 (orders is not user-facing)
    assert result.priority_score == 46.4
    assert result.priority_breakdown["user_facing"] == 0.0


def test_s3_errors_after_version_change_are_a_bad_deployment() -> None:
    anomalies = [
        _anomaly("payments", "error_rate", start=0, detector="slo"),
        _anomaly("orders", "error_rate", start=6),
        _anomaly("gateway", "error_rate", start=9),
    ]
    changes = [
        ChangeEvent(ts=_at(-180), service="payments", kind="version_change", detail="v1 → v2"),
        ChangeEvent(ts=_at(-400), service="orders", kind="restart", detail="restarted"),
    ]
    result = assess(anomalies, GRAPH, CATALOG, changes, now=_at(0))
    assert result.root_service == "payments"
    assert result.category == "bad_deployment"
    assert result.title == "payments errors after deploy v1 → v2"
    root = result.root_candidates[0]
    assert "recent deploy v1 → v2 (3m ago)" in root.reasons
    assert root.score == pytest.approx(1.0)
    orders = next(c for c in result.root_candidates if c.service == "orders")
    assert "container restarted" in orders.reasons


def test_deploy_outside_window_is_ignored() -> None:
    anomalies = [_anomaly("payments", "error_rate", start=0)]
    changes = [ChangeEvent(ts=_at(-601), service="payments", kind="deploy", detail="v1 → v2")]
    result = assess(anomalies, GRAPH, CATALOG, changes, now=_at(0))
    assert result.category == "unknown"
    assert result.title == "payments errors"


def test_s4_container_crash_is_root() -> None:
    anomalies = [
        _anomaly("inventory", "container", start=0, detector="event", severity="critical"),
        _anomaly("orders", "error_rate", start=5),
        _anomaly("gateway", "error_rate", start=8),
    ]
    changes = [ChangeEvent(ts=_at(-1), service="inventory", kind="die", detail="exit 1")]
    result = assess(anomalies, GRAPH, CATALOG, changes, now=_at(10))
    assert result.root_service == "inventory"
    assert result.category == "crash"
    assert result.title == "inventory crashed (exit 1)"
    assert result.severity == "critical"
    assert "container died (exit 1)" in result.root_candidates[0].reasons
    assert result.affected_services == ("inventory", "gateway", "orders")


def test_s6_db_pool_exhaustion() -> None:
    anomalies = [
        _anomaly("orders", "db_pool_in_use", start=0),
        _anomaly("gateway", "error_rate", start=5),
    ]
    result = assess(anomalies, GRAPH, CATALOG, [], now=_at(10))
    assert result.root_service == "orders"
    assert result.category == "db_issue"
    assert result.title == "orders database connection pool exhausted"


def test_s2_traffic_surge() -> None:
    anomalies = [
        _anomaly("gateway", "rps", start=0),
        _anomaly("gateway", "p95_ms", start=10),
    ]
    result = assess(anomalies, GRAPH, CATALOG, [], now=_at(20))
    assert result.root_service == "gateway"
    assert result.category == "traffic_surge"
    assert result.title == "gateway traffic surge"


def test_traffic_with_errors_is_not_a_surge() -> None:
    anomalies = [
        _anomaly("gateway", "rps", start=0),
        _anomaly("gateway", "error_rate", start=5),
    ]
    result = assess(anomalies, GRAPH, CATALOG, [], now=_at(20))
    assert result.category == "unknown"


def test_slo_on_critical_service_escalates_severity() -> None:
    payments = [_anomaly("payments", "error_rate", detector="slo", severity="warning")]
    assert assess(payments, GRAPH, CATALOG, [], now=_at(5)).severity == "critical"
    burn = [_anomaly("payments", "error_budget", detector="burn_rate", severity="info")]
    assert assess(burn, GRAPH, CATALOG, [], now=_at(5)).severity == "critical"
    orders = [_anomaly("orders", "error_rate", detector="slo", severity="warning")]
    assert assess(orders, GRAPH, CATALOG, [], now=_at(5)).severity == "warning"
    ewma = [_anomaly("payments", "error_rate", detector="ewma", severity="warning")]
    assert assess(ewma, GRAPH, CATALOG, [], now=_at(5)).severity == "warning"


def test_database_root_and_unknown_service() -> None:
    db = [_anomaly("shop-db", "health", detector="event"), _anomaly("orders", "p95_ms", start=4)]
    result = assess(db, GRAPH, CATALOG, [], now=_at(10))
    assert result.root_service == "shop-db"
    assert result.category == "db_issue"
    assert result.priority_breakdown["blast_radius"] == 20.0  # every app service calls it
    mystery = [_anomaly("mystery", "p95_ms")]
    unknown = assess(mystery, GRAPH, CATALOG, [], now=_at(10))
    assert unknown.priority_breakdown["criticality"] == 6.2  # 25 * 0.25 = 6.25 -> 6.2
    assert unknown.priority_breakdown["blast_radius"] == 0.0


def test_title_is_capped() -> None:
    graph = CallGraph.from_edges([(f"svc-{i:02d}-with-a-long-name", "core") for i in range(20)])
    anomalies = [_anomaly("core", "p95_ms")] + [
        _anomaly(f"svc-{i:02d}-with-a-long-name", "p95_ms", start=i + 1) for i in range(20)
    ]
    result = assess(anomalies, graph, CATALOG, [], now=_at(30))
    assert result.root_service == "core"
    assert len(result.title) <= 120
    assert result.title.endswith("…")


def test_empty_anomalies_rejected() -> None:
    with pytest.raises(ValueError, match="at least one anomaly"):
        assess([], GRAPH, CATALOG, [], now=T0)
