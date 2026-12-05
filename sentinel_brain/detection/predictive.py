"""Predictive memory exhaustion (D-004): least squares over recent mem_mb -> time to the limit.

The fit is tried on every suffix of the window that spans at least `min_samples_s` and the most
linear one (highest R², longest on ties) wins, so a leak that starts after a flat period is caught
about `min_samples_s` after it starts instead of being diluted by the flat part.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sentinel_brain.collectors.model import ServiceSnapshot
from sentinel_brain.detection.base import Finding, clamp01, fmt_duration
from sentinel_brain.detection.config import PredictiveConfig
from sentinel_brain.detection.model import AnomalyCandidate, Severity

_EPS = 1e-9


@dataclass(frozen=True, slots=True)
class Fit:
    slope: float
    intercept: float
    r2: float
    n: int
    resid_std: float


def linear_fit(xs: Sequence[float], ys: Sequence[float]) -> Fit | None:
    """Ordinary least squares y = intercept + slope * x. None with < 2 points or constant x.
    R² is 0 for a constant y (no trend to explain)."""
    n = len(xs)
    if n < 2 or n != len(ys):
        return None
    mx = math.fsum(xs) / n
    my = math.fsum(ys) / n
    sxx = math.fsum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return None
    sxy = math.fsum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    syy = math.fsum((y - my) ** 2 for y in ys)
    slope = sxy / sxx
    intercept = my - slope * mx
    r2 = 0.0 if syy <= 0 else clamp01(sxy * sxy / (sxx * syy))
    sse = math.fsum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys, strict=True))
    return Fit(slope=slope, intercept=intercept, r2=r2, n=n, resid_std=math.sqrt(sse / n))


def predict_memory(
    ts: datetime, service: str, snapshots: Sequence[ServiceSnapshot], cfg: PredictiveConfig
) -> Finding | None:
    """A PREDICTED anomaly when memory will hit its limit within `eta_fire_s`, else None."""
    points = [(s.ts, s.get("mem_mb"), s.get("mem_pct")) for s in snapshots]
    usable = [(t, m, p) for t, m, p in points if m is not None]
    if len(usable) < 2:
        return None
    last_ts = usable[-1][0]
    usable = [u for u in usable if (last_ts - u[0]).total_seconds() <= cfg.window_s + _EPS]
    t0 = usable[0][0]
    xs = [(t - t0).total_seconds() for t, _, _ in usable]
    ys = [float(m) for _, m, _ in usable if m is not None]
    if xs[-1] - xs[0] < cfg.min_samples_s - _EPS:
        return None

    best: tuple[Fit, int] | None = None
    for k in range(len(xs)):
        if xs[-1] - xs[k] < cfg.min_samples_s - _EPS:
            break
        fit = linear_fit(xs[k:], ys[k:])
        if fit is not None and (best is None or fit.r2 > best[0].r2 + 1e-6):
            best = (fit, k)
    if best is None:
        return None
    fit, k = best
    if fit.slope <= 0 or fit.r2 < cfg.min_r2:
        return None

    _, mem_now, pct_now = usable[-1]
    limit = cfg.default_mem_limit_mb
    if mem_now is not None and pct_now is not None and pct_now > 0:
        limit = mem_now * 100.0 / pct_now
    current = fit.intercept + fit.slope * xs[-1]
    eta = max(0.0, (limit - current) / fit.slope)
    if eta >= cfg.eta_fire_s:
        return None

    severity: Severity = "critical" if eta < cfg.critical_eta_s else cfg.severity
    explanation = (
        f"{service} memory rising {fit.slope:.2f} MB/s (R²={fit.r2:.2f}); "
        f"limit {limit:.0f} MB reached in ~{fmt_duration(eta)}."
    )
    window = ys[k:]
    candidate = AnomalyCandidate(
        service=service,
        signal="mem_mb",
        detector="predictive",
        kind="predicted",
        ts=ts,
        value=current,
        severity=severity,
        score=clamp01(1 - eta / (2 * cfg.eta_fire_s)),
        explanation=explanation,
        baseline_mean=math.fsum(window) / len(window),
        baseline_std=fit.resid_std,
        threshold=limit,
        eta_s=eta,
        details={
            "slope_mb_s": round(fit.slope, 4),
            "r2": round(fit.r2, 4),
            "limit_mb": round(limit, 1),
            "fit_window_s": xs[-1] - xs[k],
            "fit_points": fit.n,
            # When `eta_s` was computed: exhaustion is expected at computed_at + eta_s (Phase 9).
            "computed_at": ts.isoformat(),
        },
    )
    return Finding(candidate, persistence=1)
