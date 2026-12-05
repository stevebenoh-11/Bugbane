"""Log anomalies on Drain3 templates (signal `log:<template_id>`).

Fed once per tick with `TelemetryStore.templates(service)` (the latest hit per template, carrying
the cumulative line `count`); per-tick deltas of that count drive everything:

* new template: first seen after the service's warm-up with a level listed in
  `new_error_template_severity` (ERROR -> warning, CRITICAL -> critical). It stays abnormal on every
  tick it recurs during `novelty_s`, so it closes once it stops.
* frequency spike: lines over the last `spike_window_s` >= `spike_ratio` x the template's baseline
  rate (and >= `min_spike_count`). ERROR/CRITICAL templates -> warning, others -> info. The baseline
  rate (lines/s) only learns from non-spiking ticks.
* instruction-like templates (prompt injection, `safety/injection.py`) are tracked but never
  reported (D-061).
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

from sentinel_brain.collectors.model import LogTemplateHit
from sentinel_brain.detection.base import Finding, clamp01, truncate
from sentinel_brain.detection.config import LogConfig
from sentinel_brain.detection.model import SEVERITY_RANK, AnomalyCandidate, Severity
from sentinel_brain.safety.injection import matched_rules

_ERROR_LEVELS: Final = frozenset({"ERROR", "CRITICAL"})


@dataclass(slots=True)
class _Template:
    template: str
    level: str
    count: int
    last_ts: datetime
    history: deque[tuple[datetime, int]] = field(default_factory=deque)
    base_lines: float = 0.0
    base_seconds: float = 0.0
    novel_until: datetime | None = None


def signal_for(template_id: int) -> str:
    return f"log:{template_id}"


def _instruction_like(hit: LogTemplateHit) -> bool:
    """Forged, instruction-like lines (prompt injection, BUILD_PLAN 8.9) are not health signals:
    they never become anomalies, so they cannot open an incident or steer root-cause ranking
    (D-061). Pre-collection's security sweep stores them as quarantined evidence instead."""
    return bool(matched_rules(hit.template) or matched_rules(hit.example))


class LogDetector:
    def __init__(self, cfg: LogConfig) -> None:
        self._cfg = cfg
        self._templates: dict[tuple[str, int], _Template] = {}

    def check(
        self, ts: datetime, service: str, hits: Sequence[LogTemplateHit], *, warm: bool
    ) -> list[Finding]:
        out: list[Finding] = []
        for hit in sorted(hits, key=lambda h: h.template_id):
            found = self._one(ts, service, hit, warm)
            if found is not None and not _instruction_like(hit):
                out.append(found)
        return out

    def _one(self, ts: datetime, service: str, hit: LogTemplateHit, warm: bool) -> Finding | None:
        cfg = self._cfg
        level = hit.level.upper()
        key = (service, hit.template_id)
        st = self._templates.get(key)
        if st is None:
            st = _Template(template=hit.template, level=level, count=hit.count, last_ts=ts)
            st.history.append((ts, hit.count))
            self._templates[key] = st
            severity = cfg.new_error_template_severity.get(level)
            if not warm or severity is None:
                return None  # learned (warm-up) or not an error-level template
            st.novel_until = ts + timedelta(seconds=cfg.novelty_s)
            return self._new_finding(ts, service, hit, severity)

        delta = max(0, hit.count - st.count)
        dt = max(0.0, (ts - st.last_ts).total_seconds())
        st.count, st.last_ts, st.level, st.template = hit.count, ts, level, hit.template
        st.history.append((ts, hit.count))
        cutoff = ts - timedelta(seconds=cfg.spike_window_s)
        while len(st.history) >= 2 and st.history[1][0] <= cutoff:
            st.history.popleft()
        window_lines = hit.count - st.history[0][1]

        spike = self._spike_finding(ts, service, hit, st, window_lines) if warm else None
        if spike is None and not self._hot(st, delta, dt):
            st.base_lines += delta
            st.base_seconds += dt
        novel = None
        if st.novel_until is not None and ts <= st.novel_until and delta > 0:
            severity = cfg.new_error_template_severity.get(level)
            if severity is not None:
                novel = self._new_finding(ts, service, hit, severity)
        if novel is None or spike is None:
            return novel or spike
        rank = SEVERITY_RANK
        return spike if rank[spike.candidate.severity] > rank[novel.candidate.severity] else novel

    def _hot(self, st: _Template, delta: int, dt: float) -> bool:
        """This tick alone already looks like a spike (the leading edge of one): don't learn it."""
        cfg = self._cfg
        if st.base_seconds < cfg.min_baseline_s or dt <= 0:
            return False
        rate = st.base_lines / st.base_seconds
        min_lines = cfg.min_spike_count * dt / cfg.spike_window_s
        return delta >= max(min_lines, cfg.spike_ratio * rate * dt)

    def _quote(self, hit: LogTemplateHit) -> str:
        return truncate(hit.template, self._cfg.max_template_chars)

    def _new_finding(
        self, ts: datetime, service: str, hit: LogTemplateHit, severity: Severity
    ) -> Finding:
        level = hit.level.upper()
        lines = "line" if hit.count == 1 else "lines"
        explanation = (
            f'{service} logged a new {level} log template "{self._quote(hit)}"'
            f" ({hit.count} {lines} so far)."
        )
        candidate = AnomalyCandidate(
            service=service,
            signal=signal_for(hit.template_id),
            detector="log",
            kind="observed",
            ts=ts,
            value=float(hit.count),
            severity=severity,
            score=0.9 if severity == "critical" else 0.6,
            explanation=explanation,
            baseline_mean=0.0,  # never seen before
            baseline_std=0.0,
            threshold=0.0,
            details={
                "template_id": hit.template_id,
                "template": self._quote(hit),
                "level": level,
                "example": truncate(hit.example, self._cfg.max_template_chars),
                "reason": "new_template",
            },
        )
        return Finding(candidate, persistence=1)

    def _spike_finding(
        self, ts: datetime, service: str, hit: LogTemplateHit, st: _Template, window_lines: int
    ) -> Finding | None:
        cfg = self._cfg
        if st.base_seconds < cfg.min_baseline_s:
            return None
        expected = st.base_lines / st.base_seconds * cfg.spike_window_s
        threshold = max(float(cfg.min_spike_count), cfg.spike_ratio * expected)
        if window_lines < threshold:
            return None
        ratio = window_lines / expected if expected > 0 else math.inf
        level = hit.level.upper()
        severity: Severity = "warning" if level in _ERROR_LEVELS else "info"
        ratio_txt = f"{ratio:.1f}x" if math.isfinite(ratio) else "no baseline"
        explanation = (
            f'{service} log template "{self._quote(hit)}" ({level}) logged {window_lines} lines'
            f" in the last {cfg.spike_window_s:g} s vs a baseline of {expected:.1f}"
            f" ({ratio_txt}, threshold {cfg.spike_ratio:g}x)."
        )
        candidate = AnomalyCandidate(
            service=service,
            signal=signal_for(hit.template_id),
            detector="log",
            kind="observed",
            ts=ts,
            value=float(window_lines),
            severity=severity,
            score=clamp01(ratio / (2 * cfg.spike_ratio)) if math.isfinite(ratio) else 1.0,
            explanation=explanation,
            baseline_mean=expected,
            baseline_std=math.sqrt(expected),  # Poisson
            threshold=threshold,
            details={
                "template_id": hit.template_id,
                "template": self._quote(hit),
                "level": level,
                "window_s": cfg.spike_window_s,
                "reason": "frequency_spike",
            },
        )
        return Finding(candidate, persistence=cfg.spike_persistence)
