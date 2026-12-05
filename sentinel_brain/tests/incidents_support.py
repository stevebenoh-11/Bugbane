"""Shared builders for the Phase 3 incident/anomaly persistence tests (not a test module itself)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sentinel_brain.correlation.model import IncidentAssessment, RootCandidate
from sentinel_brain.db.incident_repo import IncidentRepo
from sentinel_brain.db.migrate import upgrade_to_head
from sentinel_brain.db.session import create_engine, make_sessionmaker
from sentinel_brain.detection.model import AnomalyCandidate, AnomalyKind, DetectorName, Severity

T0 = datetime(2026, 12, 5, 10, 15, 30, tzinfo=UTC)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def sqlite_url(tmp_path: Path) -> str:
    return f"sqlite+aiosqlite:///{tmp_path}/incidents.db"


@asynccontextmanager
async def migrated_repo(tmp_path: Path) -> AsyncIterator[IncidentRepo]:
    url = sqlite_url(tmp_path)
    await asyncio.to_thread(upgrade_to_head, url)
    engine = create_engine(url)
    try:
        yield IncidentRepo(make_sessionmaker(engine))
    finally:
        await engine.dispose()


def candidate(
    service: str = "orders",
    signal: str = "mem_mb",
    *,
    detector: DetectorName = "ewma",
    kind: AnomalyKind = "observed",
    value: float = 171.0,
    severity: Severity = "critical",
    score: float = 0.91,
    explanation: str | None = None,
    baseline_mean: float | None = 80.0,
    baseline_std: float | None = 3.0,
    threshold: float | None = 3.0,
    eta_s: float | None = None,
    ts: datetime = T0,
    details: dict[str, Any] | None = None,
) -> AnomalyCandidate:
    return AnomalyCandidate(
        service=service,
        signal=signal,
        detector=detector,
        kind=kind,
        ts=ts,
        value=value,
        severity=severity,
        score=score,
        explanation=explanation or f"{service} {signal} {value} vs baseline {baseline_mean}",
        baseline_mean=baseline_mean,
        baseline_std=baseline_std,
        threshold=threshold,
        eta_s=eta_s,
        details=details or {},
    )


def assessment(
    *,
    title: str = "inventory latency spike cascading to orders, gateway",
    root: str | None = "inventory",
    affected: tuple[str, ...] = ("inventory", "gateway", "orders"),
    priority: float = 82.0,
    severity: Severity = "critical",
) -> IncidentAssessment:
    return IncidentAssessment(
        title=title,
        severity=severity,
        category="dependency_failure",
        root_service=root,
        root_candidates=(
            RootCandidate(
                service="inventory",
                rank=1,
                score=0.9,
                reasons=("earliest anomaly", "downstream-most"),
            ),
            RootCandidate(service="orders", rank=2, score=0.4, reasons=("calls inventory",)),
        ),
        affected_services=affected,
        priority_score=priority,
        priority_breakdown={
            "severity": 35.0,
            "criticality": 18.75,
            "blast_radius": 8.3,
            "user_facing": 20.0,
        },
    )
