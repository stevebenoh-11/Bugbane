"""DetectionEngine: runs every detector once per 5 s tick and turns their verdicts into anomaly
lifecycle updates (opened / updated / closed) keyed by (service, signal, detector).

Call `process(ts, store)` once per tick AFTER the store merged that tick's snapshot. Pure and
synchronous: time only comes from `ts` and the data, never from the wall clock.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from sentinel_brain.catalog import Catalog, ServiceSpec
from sentinel_brain.collectors.model import ServiceSnapshot, Signal
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.detection.base import Finding, clamp01, fmt, fmt_baseline, label
from sentinel_brain.detection.config import DetectionConfig
from sentinel_brain.detection.events import EventDetector
from sentinel_brain.detection.ewma import EwmaBaseline, EwmaResult
from sentinel_brain.detection.logs import LogDetector
from sentinel_brain.detection.model import (
    SEVERITY_RANK,
    AnomalyCandidate,
    AnomalyUpdate,
    DetectorName,
)
from sentinel_brain.detection.predictive import predict_memory
from sentinel_brain.detection.slo import SloDetector, burn_rate

Key = tuple[str, str, str]

SCORE_DELTA = 0.15  # an open anomaly is re-reported when its score moves this much
ETA_DELTA_S = 30.0  # ... or its predicted ETA moves this much
_ESCALATED: frozenset[DetectorName] = frozenset({"slo", "burn_rate"})
_MAX_EVENTS = 10_000


@dataclass(slots=True)
class _Track:
    streak: int = 0  # consecutive abnormal ticks
    first_abnormal: datetime | None = None
    is_open: bool = False
    started_at: datetime | None = None
    normal: int = 0  # consecutive normal ticks while open
    close_after: int = 1
    last: AnomalyCandidate | None = None  # latest abnormal candidate
    reported: AnomalyCandidate | None = None  # last candidate sent in opened/updated


class DetectionEngine:
    def __init__(self, config: DetectionConfig, catalog: Catalog) -> None:
        self.config = config
        self.catalog = catalog
        self._ewma = EwmaBaseline(alpha=config.ewma.alpha, z=config.ewma.z)
        self._slo = SloDetector(config.slo)
        self._logs = LogDetector(config.log)
        self._events = EventDetector(config.event)
        self._tracks: dict[Key, _Track] = {}
        self._started: datetime | None = None
        self._first_seen: dict[str, datetime] = {}
        self._last_snapshot: dict[str, datetime] = {}
        # EWMA needs this many samples of a signal before judging it (half the warm-up).
        self._min_points = max(2, int(config.warmup_s / config.sample_interval_s / 2))

    # ---------- public API ----------
    def warmup_progress(self, ts: datetime) -> float:
        """0..1 share of the baseline warm-up elapsed since the first processed tick."""
        if self._started is None:
            return 0.0
        if self.config.warmup_s <= 0:
            return 1.0
        return clamp01((ts - self._started).total_seconds() / self.config.warmup_s)

    def open_keys(self) -> frozenset[Key]:
        return frozenset(k for k, t in self._tracks.items() if t.is_open)

    def process(self, ts: datetime, store: TelemetryStore) -> list[AnomalyUpdate]:
        if self._started is None:
            self._started = ts
        findings: dict[Key, Finding] = {}
        for f in self._collect(ts, store):
            key = f.candidate.key
            prev = findings.get(key)
            if prev is None or _rank(f) > _rank(prev):
                findings[key] = f
        return self._lifecycle(ts, findings)

    # ---------- detectors ----------
    def _is_warm(self, service: str, ts: datetime) -> bool:
        first = self._first_seen.setdefault(service, ts)
        return (ts - first).total_seconds() >= self.config.warmup_s

    def _collect(self, ts: datetime, store: TelemetryStore) -> list[Finding]:
        out: list[Finding] = []
        latest = store.latest_all()
        for spec in self.catalog.app_services():
            snap = latest.get(spec.name)
            if snap is None or self._last_snapshot.get(spec.name) == snap.ts:
                continue  # no data yet, or this snapshot was already judged
            self._last_snapshot[spec.name] = snap.ts
            warm = self._is_warm(spec.name, ts)
            out.extend(self._ewma_findings(ts, spec, snap, warm))
            out.extend(self._slo.check(ts, spec, snap, self._baseline))
            cfg = self.config
            long = store.snapshots(spec.name, cfg.burn_rate.long_window_s)
            burn = burn_rate(ts, spec, long, cfg.burn_rate, min_rps=cfg.slo.min_rps)
            if burn is not None:
                out.append(burn)
            recent = store.snapshots(spec.name, cfg.predictive.window_s)
            predicted = predict_memory(ts, spec.name, recent, cfg.predictive)
            if predicted is not None:
                out.append(predicted)
        for name in self.catalog.names():
            hits = store.templates(name)
            if not hits and name not in self._first_seen:
                continue
            out.extend(self._logs.check(ts, name, hits, warm=self._is_warm(name, ts)))
        out.extend(self._events.check(ts, store.events(limit=_MAX_EVENTS)))
        return [self._escalate(f) for f in out]

    def _baseline(self, service: str, signal: Signal) -> tuple[float, float] | None:
        stats = self._ewma.stats(service, signal)
        return None if stats is None or stats[2] < 2 else (stats[0], stats[1])

    def _ewma_findings(
        self, ts: datetime, spec: ServiceSpec, snap: ServiceSnapshot, warm: bool
    ) -> list[Finding]:
        cfg = self.config
        out: list[Finding] = []
        rps = snap.get("rps")
        has_traffic = rps is not None and rps >= cfg.slo.min_rps
        for signal, rule in cfg.ewma.signals.items():
            value = snap.get(signal)
            if value is None or (signal in ("p95_ms", "error_rate") and not has_traffic):
                continue
            track = self._tracks.get((spec.name, signal, "ewma"))
            is_open = track is not None and track.is_open
            adapt = (
                is_open
                and track is not None
                and track.started_at is not None
                and (ts - track.started_at).total_seconds() >= cfg.ewma.rebaseline_after_s
            )
            stats = self._ewma.stats(spec.name, signal)
            detect = warm and stats is not None and stats[2] >= self._min_points
            res = self._ewma.observe(
                spec.name, signal, value, rule, detect=detect, frozen=is_open, adapt=adapt
            )
            if res.breached:
                out.append(self._ewma_finding(ts, spec.name, signal, res))
        return out

    def _ewma_finding(self, ts: datetime, service: str, signal: Signal, res: EwmaResult) -> Finding:
        cfg = self.config
        rule = cfg.ewma.signals[signal]
        severity = rule.severity_when_breached
        std = max(res.std, rule.std_floor)
        threshold = res.mean + cfg.ewma.z * std if res.z >= 0 else res.mean - cfg.ewma.z * std
        base = fmt_baseline(signal, res.mean, res.std)
        surge = signal == "rps" and res.mean > 0 and res.value >= cfg.surge_ratio * res.mean
        if surge:
            severity = "warning" if severity == "info" else severity
            explanation = (
                f"{service} traffic surge: {fmt(signal, res.value)} is"
                f" {res.value / res.mean:.1f}x the baseline {base} (z={res.z:.1f})."
            )
        else:
            explanation = (
                f"{service} {label(signal)} {fmt(signal, res.value)} vs baseline {base}"
                f" (z={res.z:.1f}, |z| >= {cfg.ewma.z:g})."
            )
        candidate = AnomalyCandidate(
            service=service,
            signal=signal,
            detector="ewma",
            kind="observed",
            ts=ts,
            value=res.value,
            severity=severity,
            score=clamp01(abs(res.z) / (2 * cfg.ewma.z)),
            explanation=explanation,
            baseline_mean=res.mean,
            baseline_std=res.std,
            threshold=threshold,
            details={"z": round(res.z, 3), "surge": surge},
        )
        return Finding(candidate, persistence=cfg.persistence_samples)

    def _escalate(self, f: Finding) -> Finding:
        """Fusion rule: an SLO / burn-rate breach on a critical service is critical."""
        c = f.candidate
        if c.detector not in _ESCALATED or c.severity == "critical":
            return f
        spec = self.catalog.get(c.service)
        if spec is None or spec.criticality != "critical":
            return f
        explanation = c.explanation.removesuffix(".") + f"; {c.service} is a critical service."
        details = {**c.details, "escalated_from": c.severity}
        candidate = replace(c, severity="critical", explanation=explanation, details=details)
        return replace(f, candidate=candidate)

    # ---------- lifecycle ----------
    def _lifecycle(self, ts: datetime, findings: dict[Key, Finding]) -> list[AnomalyUpdate]:
        updates: list[AnomalyUpdate] = []
        default_close = self.config.close_after_samples
        for key in sorted(set(self._tracks) | set(findings)):
            f = findings.get(key)
            track = self._tracks.get(key)
            if f is not None:
                if track is None:
                    track = self._tracks[key] = _Track()
                if track.streak == 0 and not track.is_open:
                    track.first_abnormal = f.started_at or ts
                track.streak += 1
                track.normal = 0
                track.last = f.candidate
                track.close_after = f.close_after or default_close
                if not track.is_open and track.streak >= f.persistence:
                    track.is_open = True
                    track.started_at = track.first_abnormal or ts
                    track.reported = f.candidate
                    updates.append(AnomalyUpdate("opened", f.candidate, track.started_at))
                elif track.is_open and _changed(track.reported, f.candidate):
                    track.reported = f.candidate
                    started = track.started_at or ts
                    updates.append(AnomalyUpdate("updated", f.candidate, started))
                continue
            if track is None:
                continue
            if not track.is_open:  # a pending blip that did not persist
                del self._tracks[key]
                continue
            track.streak = 0
            track.normal += 1
            if track.normal >= track.close_after and track.last is not None:
                started = track.started_at or ts
                updates.append(AnomalyUpdate("closed", track.last, started, ended_at=ts))
                del self._tracks[key]
        return updates


def _rank(f: Finding) -> tuple[int, float]:
    return SEVERITY_RANK[f.candidate.severity], f.candidate.score


def _changed(old: AnomalyCandidate | None, new: AnomalyCandidate) -> bool:
    if old is None:
        return True
    if old.severity != new.severity:
        return True
    if abs(old.score - new.score) >= SCORE_DELTA:
        return True
    if (old.eta_s is None) != (new.eta_s is None):
        return True
    return (
        old.eta_s is not None
        and new.eta_s is not None
        and abs(old.eta_s - new.eta_s) >= (ETA_DELTA_S)
    )
