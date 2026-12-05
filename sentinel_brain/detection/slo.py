"""Hard SLO rules (p95, error rate, health) and the multi-window SLO burn rate.

SLO breaches have a fixed base severity; the engine escalates SLO and burn-rate anomalies to
critical on `criticality: critical` services (fusion rule, BUILD_PLAN 8.2).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from statistics import fmean
from typing import Final

from sentinel_brain.catalog import ServiceSpec
from sentinel_brain.collectors.model import ServiceSnapshot, Signal
from sentinel_brain.detection.base import Finding, clamp01, fmt, fmt_baseline, label
from sentinel_brain.detection.config import BurnRateConfig, BurnThreshold, SloConfig
from sentinel_brain.detection.model import AnomalyCandidate, Severity

# (service, signal) -> (mean, std) of the current baseline, for explanations only.
BaselineLookup = Callable[[str, Signal], tuple[float, float] | None]

SLO_SIGNALS: Final[tuple[Signal, ...]] = ("p95_ms", "error_rate")


def _samples(n: int) -> str:
    return f"{n} sample" if n == 1 else f"{n} samples"


class SloDetector:
    """Stateful only for the "for N samples" wording; the persistence filter is the engine's."""

    def __init__(self, cfg: SloConfig) -> None:
        self._cfg = cfg
        self._streak: dict[tuple[str, str], int] = {}

    def _count(self, service: str, signal: str, breached: bool) -> int:
        n = self._streak.get((service, signal), 0) + 1 if breached else 0
        self._streak[(service, signal)] = n
        return n

    def check(
        self, ts: datetime, spec: ServiceSpec, snap: ServiceSnapshot, baseline: BaselineLookup
    ) -> list[Finding]:
        out: list[Finding] = []
        slo = spec.slo
        if slo is not None:
            rps = snap.get("rps")
            traffic = rps is not None and rps >= self._cfg.min_rps
            limits: dict[Signal, float] = {
                "p95_ms": slo.latency_p95_ms,
                "error_rate": slo.error_rate,
            }
            for signal in SLO_SIGNALS:
                value = snap.get(signal)
                limit = limits[signal]
                breached = traffic and value is not None and value > limit
                n = self._count(spec.name, signal, breached)
                if not breached or value is None:
                    continue
                out.append(self._slo_finding(ts, spec.name, signal, value, limit, n, baseline))
        health = snap.health
        n = self._count(spec.name, "health", health in ("down", "unhealthy"))
        if n:
            out.append(self._health_finding(ts, snap, n))
        return out

    def _slo_finding(
        self,
        ts: datetime,
        service: str,
        signal: Signal,
        value: float,
        limit: float,
        n: int,
        baseline: BaselineLookup,
    ) -> Finding:
        base = baseline(service, signal)
        tail = f" (baseline {fmt_baseline(signal, *base)})" if base else ""
        explanation = (
            f"{service} {label(signal)} {fmt(signal, value)} > SLO {fmt(signal, limit)}"
            f" for {_samples(n)}{tail}."
        )
        candidate = AnomalyCandidate(
            service=service,
            signal=signal,
            detector="slo",
            kind="observed",
            ts=ts,
            value=value,
            severity=self._cfg.severity,
            score=clamp01(value / (2 * limit)) if limit > 0 else 1.0,
            explanation=explanation,
            baseline_mean=base[0] if base else None,
            baseline_std=base[1] if base else None,
            threshold=limit,
            details={"slo": limit, "samples": n},
        )
        return Finding(candidate, persistence=self._cfg.persistence)

    def _health_finding(self, ts: datetime, snap: ServiceSnapshot, n: int) -> Finding:
        down = snap.health == "down"
        if down:
            what = f"is down ({snap.replicas} running containers)"
            severity = self._cfg.down_severity
        else:
            what = "is unhealthy (failing its Docker healthcheck)"
            severity = self._cfg.unhealthy_severity
        candidate = AnomalyCandidate(
            service=snap.service,
            signal="health",
            detector="slo",
            kind="observed",
            ts=ts,
            value=1.0,
            severity=severity,
            score=0.9 if down else 0.6,
            explanation=f"{snap.service} {what} for {_samples(n)}.",
            baseline_mean=0.0,
            baseline_std=0.0,
            threshold=1.0,
            details={"health": snap.health, "replicas": snap.replicas, "samples": n},
        )
        return Finding(candidate, persistence=self._cfg.health_persistence)


# ---------- burn rate ----------
def burn_severity(short: float, long: float, cfg: BurnRateConfig) -> Severity | None:
    """Multi-window rule: both the short- and the long-window burn rate must reach a tier."""

    def reached(t: BurnThreshold) -> bool:
        return short >= t.short and long >= t.long

    if reached(cfg.critical):
        return "critical"
    if reached(cfg.warning):
        return "warning"
    return None


def _window(seconds: float) -> str:
    return f"{seconds / 60:g} min" if seconds % 60 == 0 else f"{seconds:g} s"


def burn_rate(
    ts: datetime,
    spec: ServiceSpec,
    snaps: Sequence[ServiceSnapshot],
    cfg: BurnRateConfig,
    *,
    min_rps: float,
) -> Finding | None:
    """Burn rate = mean error rate over a window / SLO error rate. `snaps` covers the long window
    (oldest first, as `TelemetryStore.snapshots(service, long_window_s)` returns them)."""
    slo = spec.slo
    if slo is None or slo.error_rate <= 0 or not snaps:
        return None
    last = snaps[-1].ts

    def rates(window_s: float) -> list[float]:
        out: list[float] = []
        for s in snaps:
            er, rps = s.get("error_rate"), s.get("rps")
            age = (last - s.ts).total_seconds()
            if age < window_s and er is not None and rps is not None and rps >= min_rps:
                out.append(er)
        return out

    short_rates = rates(cfg.short_window_s)
    long_rates = rates(cfg.long_window_s)
    if len(short_rates) < cfg.min_samples:
        return None
    short = fmean(short_rates) / slo.error_rate
    long = fmean(long_rates) / slo.error_rate
    severity = burn_severity(short, long, cfg)
    if severity is None:
        return None
    tier = cfg.critical if severity == "critical" else cfg.warning
    explanation = (
        f"{spec.name} is burning its error budget {short:.1f}x ({_window(cfg.short_window_s)})"
        f" and {long:.1f}x ({_window(cfg.long_window_s)}) the sustainable rate"
        f" (error rate {fmt('error_rate', fmean(short_rates))}"
        f" vs SLO {fmt('error_rate', slo.error_rate)})."
    )
    candidate = AnomalyCandidate(
        service=spec.name,
        signal="error_budget",
        detector="burn_rate",
        kind="observed",
        ts=ts,
        value=short,
        severity=severity,
        score=clamp01(short / cfg.critical.short),
        explanation=explanation,
        baseline_mean=1.0,  # a burn rate of 1x spends exactly the budget: the sustainable rate
        baseline_std=0.0,
        threshold=tier.short,
        details={
            "burn_short": round(short, 3),
            "burn_long": round(long, 3),
            "short_window_s": cfg.short_window_s,
            "long_window_s": cfg.long_window_s,
            "threshold_long": tier.long,
            "slo_error_rate": slo.error_rate,
        },
    )
    return Finding(candidate, persistence=cfg.persistence)
