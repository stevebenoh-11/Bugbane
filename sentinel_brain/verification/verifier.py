"""Post-action Verifier over the in-memory telemetry store (BUILD_PLAN 8.7, D-006).

`verify()` runs in three steps:

1. **Wait for health** (bounded by `health_timeout_s`): poll the store every `sample_interval_s`
   until every service with a health criterion has a snapshot newer than the start of the
   verification that says `healthy`. Never healthy -> `worse` if it was healthy before the action
   (and fresh snapshots show it is not), otherwise `failed` (also when no fresh snapshot arrived).
2. **Observe** `window_s`: every `sample_interval_s` collect the new snapshots of every criterion
   service and call `on_progress` with a partial result (`outcome: pending`).
3. **Decide** on the window samples only: p95/error rate = median of the last half of the window,
   health = last value, memory slope = least-squares slope of mem_mb (MB/s). `success` when every
   criterion passes; `worse` when a watched service is clearly worse than before the action (p95 or
   error rate > 1.5x its pre-action value AND above its SLO, or healthy before -> unhealthy/down
   now); `failed` otherwise.

`clock` and `sleep` are injectable so tests drive a synthetic store from the fake sleep.
"""

from __future__ import annotations

import asyncio
import logging
import math
import statistics
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final

from sentinel_brain.catalog import Catalog
from sentinel_brain.collectors.model import SIGNALS, ServiceSnapshot, Signal
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.verification.criteria import (
    BASELINE_GUARD_S,
    BASELINE_LOOKBACK_S,
    baseline_end,
    build_criteria,
    service_baseline,
)
from sentinel_brain.verification.model import (
    Criterion,
    CriterionResult,
    Outcome,
    PreAction,
    ProgressCallback,
    VerificationResult,
)

log = logging.getLogger("sentinel_brain.verification.verifier")

Clock = Callable[[], datetime]
Sleep = Callable[[float], Awaitable[None]]

WORSE_FACTOR: Final = 1.5
_BAD_HEALTH: Final = frozenset({"unhealthy", "down"})
# Criterion signal -> store signal sampled for it (`health` is sampled as 1.0 healthy / 0.0 not).
_SAMPLED: Final[dict[str, Signal]] = {
    "p95_ms": "p95_ms",
    "error_rate": "error_rate",
    "mem_pct": "mem_pct",
    "mem_mb": "mem_mb",
    "cpu_pct": "cpu_pct",
    "rps": "rps",
    "mem_slope": "mem_mb",
}
_DIGITS: Final[dict[str, int]] = {"error_rate": 4, "mem_slope": 3}


def _utcnow() -> datetime:
    return datetime.now(UTC)


def iso(ts: datetime) -> str:
    """ISO-8601 UTC, second precision, `Z` suffix (docs/API.md conventions)."""
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sample_key(c: Criterion) -> str:
    """`service.signal` key of the samples recorded for a criterion."""
    if c.signal == "health":
        return f"{c.service}.health"
    return f"{c.service}.{_SAMPLED.get(c.signal, c.signal)}"


def pre_action_json(pre: PreAction) -> dict[str, Any]:
    """Flat `{"service.signal": value, "service.health": "healthy", "ts": iso}` for the
    `pre_action` column; keys match the `samples` keys so the UI can draw before/after."""
    out: dict[str, Any] = {"ts": iso(pre.ts)}
    for svc, values in pre.services.items():
        for signal, v in values.items():
            if v is not None:
                out[f"{svc}.{signal}"] = v
    for svc, h in pre.health.items():
        out[f"{svc}.health"] = h
    return out


def pre_action_from_json(raw: Mapping[str, Any], fallback_ts: datetime) -> PreAction:
    """Inverse of `pre_action_json` (crash-resume of a pending verification, Phase 11). The
    baseline is not stored, so criteria rebuilt from the result fall back to the SLO targets."""
    ts = fallback_ts
    raw_ts = raw.get("ts")
    if isinstance(raw_ts, str):
        try:
            ts = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        except ValueError:
            ts = fallback_ts
    services: dict[str, dict[str, float | None]] = {}
    health: dict[str, str] = {}
    for key, value in raw.items():
        svc, sep, signal = key.rpartition(".")
        if not sep or not svc:
            continue
        if signal == "health":
            health[svc] = str(value)
        elif isinstance(value, int | float) and not isinstance(value, bool):
            services.setdefault(svc, {})[signal] = float(value)
    return PreAction(ts=ts, services=services, health=health, baseline={})


def _compare(observed: float | str | None, op: str, target: float | str) -> bool:
    if observed is None:
        return False
    if op == "==":
        return observed == target
    if isinstance(observed, str) or isinstance(target, str):
        return False
    if op == "<=":
        return observed <= target
    if op == ">=":
        return observed >= target
    return False


def slope_per_s(points: Sequence[tuple[datetime, float]]) -> float | None:
    """Least-squares slope (units per second); None with fewer than 3 points or no time spread."""
    if len(points) < 3:
        return None
    t0 = points[0][0]
    xs = [(ts - t0).total_seconds() for ts, _ in points]
    ys = [v for _, v in points]
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx


def _observe(c: Criterion, snaps: Sequence[ServiceSnapshot]) -> float | str | None:
    """The value a criterion is judged on, over a window of snapshots (None = no data)."""
    if c.signal == "health":
        return snaps[-1].health if snaps else None
    if c.signal == "mem_slope":
        pts = [(s.ts, v) for s in snaps if (v := s.get("mem_mb")) is not None]
        slope = slope_per_s(pts)
        return round(slope, 3) if slope is not None else None
    signal = _SAMPLED.get(c.signal)
    if signal is None:
        return None
    vals = [v for s in snaps if (v := s.get(signal)) is not None]
    if not vals:
        return None
    return round(statistics.median(vals[len(vals) // 2 :]), _DIGITS.get(c.signal, 1))


def evaluate(
    criteria: Sequence[Criterion], window: Mapping[str, Sequence[ServiceSnapshot]]
) -> tuple[CriterionResult, ...]:
    """Judge every criterion on its service's window snapshots."""
    out: list[CriterionResult] = []
    for c in criteria:
        observed = _observe(c, window.get(c.service, ()))
        out.append(CriterionResult(c, observed, _compare(observed, c.op, c.target)))
    return tuple(out)


def _result_json(r: CriterionResult) -> dict[str, Any]:
    c = r.criterion
    return {
        "label": c.label,
        "service": c.service,
        "signal": c.signal,
        "op": c.op,
        "target": c.target,
        "observed": r.observed,
        "passed": r.passed,
    }


def _fmt(signal: str, v: float | str | None) -> str:
    if v is None:
        return "no data"
    if isinstance(v, str):
        return v
    if signal == "error_rate":
        return f"{v * 100:.1f}%"
    if signal == "p95_ms":
        return f"{v:.1f} ms"
    if signal == "mem_slope":
        return f"{v:.3f} MB/s"
    return f"{v:g}"


class _Recorder:
    """Collects every snapshot of the watched services that is newer than `since`."""

    def __init__(
        self, store: TelemetryStore, criteria: Sequence[Criterion], since: datetime
    ) -> None:
        self._store = store
        self._criteria = list(criteria)
        self.services = list(dict.fromkeys(c.service for c in criteria))
        self._last = dict.fromkeys(self.services, since)
        self._snaps: dict[str, list[ServiceSnapshot]] = {s: [] for s in self.services}
        self._mark = dict.fromkeys(self.services, 0)

    def poll(self) -> None:
        for svc in self.services:
            new = [s for s in self._store.snapshots(svc) if s.ts > self._last[svc]]
            if new:
                self._snaps[svc].extend(new)
                self._last[svc] = new[-1].ts

    def start_window(self) -> None:
        self._mark = {svc: len(snaps) for svc, snaps in self._snaps.items()}

    def window(self) -> dict[str, list[ServiceSnapshot]]:
        return {svc: snaps[self._mark[svc] :] for svc, snaps in self._snaps.items()}

    def all(self) -> dict[str, list[ServiceSnapshot]]:
        return self._snaps

    def last_health(self, service: str) -> str | None:
        snaps = self._snaps.get(service)
        return snaps[-1].health if snaps else None

    def samples(self) -> dict[str, list[tuple[str, float]]]:
        out: dict[str, list[tuple[str, float]]] = {}
        for c in self._criteria:
            key = sample_key(c)
            if key in out:
                continue
            series: list[tuple[str, float]] = []
            for s in self._snaps.get(c.service, ()):
                if c.signal == "health":
                    series.append((iso(s.ts), 1.0 if s.health == "healthy" else 0.0))
                elif (sig := _SAMPLED.get(c.signal)) is not None and (v := s.get(sig)) is not None:
                    series.append((iso(s.ts), v))
            out[key] = series
        return out


class StoreVerifier:
    """`verification.model.Verifier` over the brain's `TelemetryStore`."""

    def __init__(
        self,
        store: TelemetryStore,
        catalog: Catalog,
        *,
        clock: Clock = _utcnow,
        sleep: Sleep = asyncio.sleep,
        sample_interval_s: float = 5.0,
        health_timeout_s: float = 90.0,
        baseline_lookback_s: float = BASELINE_LOOKBACK_S,
        baseline_guard_s: float = BASELINE_GUARD_S,
    ) -> None:
        if sample_interval_s <= 0:
            raise ValueError("sample_interval_s must be > 0")
        self._store = store
        self._catalog = catalog
        self._clock = clock
        self._sleep = sleep
        self.sample_interval_s = sample_interval_s
        self.health_timeout_s = health_timeout_s
        self._lookback_s = baseline_lookback_s
        self._guard_s = baseline_guard_s

    # ---- contract -------------------------------------------------------------------------------

    def capture(
        self, services: Sequence[str], now: datetime, *, incident_start: datetime | None = None
    ) -> PreAction:
        """Latest values, health and baselines of `services` plus every user-facing catalog service
        (isolation verifies the upstream, so its pre-action state is always needed). The baseline
        window ends `baseline_guard_s` before `incident_start` (or before `now` when unknown)."""
        names = list(dict.fromkeys([*services, *self._user_facing()]))
        end = baseline_end(now, incident_start=incident_start, guard_s=self._guard_s)
        values: dict[str, dict[str, float | None]] = {}
        health: dict[str, str] = {}
        baseline: dict[str, dict[str, tuple[float, float]]] = {}
        for name in names:
            snap = self._store.latest(name)
            values[name] = {sig: (snap.get(sig) if snap else None) for sig in SIGNALS}
            health[name] = snap.health if snap else "unknown"
            baseline[name] = service_baseline(self._store, name, end, lookback_s=self._lookback_s)
        return PreAction(ts=now, services=values, health=health, baseline=baseline)

    def criteria_for(
        self, action_id: str, params: Mapping[str, Any], root_service: str, pre: PreAction
    ) -> list[Criterion]:
        return build_criteria(action_id, params, root_service, pre, self._catalog)

    async def verify(
        self,
        action_id: str,
        params: Mapping[str, Any],
        root_service: str,
        pre: PreAction,
        *,
        window_s: float,
        on_progress: ProgressCallback | None = None,
    ) -> VerificationResult:
        started = self._clock()
        criteria = self.criteria_for(action_id, params, root_service, pre)
        if not criteria:
            return VerificationResult(
                outcome="success",
                criteria=(),
                samples={},
                started_at=started,
                finished_at=self._clock(),
                reason=f"{action_id}: nothing to verify",
            )
        rec = _Recorder(self._store, criteria, started)
        health_services = list(dict.fromkeys(c.service for c in criteria if c.signal == "health"))

        # 1. wait until every health-checked service reports healthy (fresh snapshots only)
        def all_healthy() -> bool:
            return all(rec.last_health(s) == "healthy" for s in health_services)

        max_wait = math.ceil(self.health_timeout_s / self.sample_interval_s)
        polls = 0
        while not all_healthy() and polls < max_wait:
            await self._sleep(self.sample_interval_s)
            rec.poll()
            polls += 1
            await self._progress(
                on_progress, "waiting_for_health", criteria, rec, started, None, window_s
            )
        if not all_healthy():
            return self._health_timeout(criteria, rec, pre, started, health_services)

        # 2. observe the stability window
        rec.start_window()
        window_start = self._clock()
        for _ in range(max(1, math.ceil(window_s / self.sample_interval_s))):
            await self._sleep(self.sample_interval_s)
            rec.poll()
            await self._progress(
                on_progress, "observing", criteria, rec, started, window_start, window_s
            )

        # 3. decide
        window = rec.window()
        results = evaluate(criteria, window)
        failing = [r for r in results if not r.passed]
        outcome: Outcome
        if not failing:
            outcome = "success"
            reason = f"all {len(results)} criteria passed over {window_s:g} s"
        else:
            worse = self._worse(criteria, window, pre)
            outcome = "worse" if worse else "failed"
            reason = _failing_reason(failing)
            if worse:
                reason = f"worse than before the action: {'; '.join(worse)}; {reason}"
        return VerificationResult(
            outcome=outcome,
            criteria=results,
            samples=rec.samples(),
            started_at=started,
            finished_at=self._clock(),
            reason=reason,
        )

    # ---- internals ------------------------------------------------------------------------------

    def _user_facing(self) -> list[str]:
        return [s.name for s in self._catalog.app_services() if s.user_facing]

    def _slo_limit(self, service: str, signal: str) -> float | None:
        spec = self._catalog.get(service)
        if spec is None or spec.slo is None:
            return None
        if signal == "p95_ms":
            return spec.slo.latency_p95_ms
        if signal == "error_rate":
            return spec.slo.error_rate
        return None

    def _worse(
        self,
        criteria: Sequence[Criterion],
        window: Mapping[str, Sequence[ServiceSnapshot]],
        pre: PreAction,
    ) -> list[str]:
        """Why the watched services are clearly worse than right before the action (empty: not)."""
        out: list[str] = []
        seen: set[tuple[str, str]] = set()
        for c in criteria:
            key = (c.service, c.signal)
            if key in seen:
                continue
            seen.add(key)
            snaps = window.get(c.service, ())
            if c.signal == "health":
                now_h = snaps[-1].health if snaps else None
                if pre.health.get(c.service) == "healthy" and now_h in _BAD_HEALTH:
                    out.append(f"{c.service} was healthy, now {now_h}")
                continue
            if c.signal not in ("p95_ms", "error_rate"):
                continue
            observed = _observe(c, snaps)
            before = pre.services.get(c.service, {}).get(c.signal)
            if not isinstance(observed, float | int) or before is None:
                continue
            limit = self._slo_limit(c.service, c.signal)
            if limit is None and isinstance(c.target, float | int):
                limit = float(c.target)
            if limit is None:
                continue
            if observed > WORSE_FACTOR * before and observed > limit:
                out.append(
                    f"{c.service} {c.signal} {_fmt(c.signal, observed)} vs "
                    f"{_fmt(c.signal, before)} before (limit {_fmt(c.signal, limit)})"
                )
        return out

    def _health_timeout(
        self,
        criteria: Sequence[Criterion],
        rec: _Recorder,
        pre: PreAction,
        started: datetime,
        health_services: Sequence[str],
    ) -> VerificationResult:
        results = evaluate(criteria, rec.all())
        bad = [s for s in health_services if rec.last_health(s) != "healthy"]
        # No fresh data at all (collector outage) is not evidence that the action made it worse.
        was_healthy = [
            s for s in bad if pre.health.get(s) == "healthy" and rec.last_health(s) is not None
        ]
        detail = ", ".join(f"{s} (last: {rec.last_health(s) or 'no data'})" for s in bad)
        reason = f"not healthy after {self.health_timeout_s:g} s: {detail}"
        outcome: Outcome = "failed"
        if was_healthy:
            outcome = "worse"
            reason = f"worse than before the action: {', '.join(was_healthy)} was healthy; {reason}"
        return VerificationResult(
            outcome=outcome,
            criteria=results,
            samples=rec.samples(),
            started_at=started,
            finished_at=self._clock(),
            reason=reason,
        )

    async def _progress(
        self,
        cb: ProgressCallback | None,
        phase: str,
        criteria: Sequence[Criterion],
        rec: _Recorder,
        started: datetime,
        window_start: datetime | None,
        window_s: float,
    ) -> None:
        if cb is None:
            return
        now = self._clock()
        current = rec.window() if window_start is not None else rec.all()
        payload: dict[str, Any] = {
            "outcome": "pending",
            "phase": phase,
            "criteria": [_result_json(r) for r in evaluate(criteria, current)],
            "samples": {k: [list(p) for p in v] for k, v in rec.samples().items()},
            "elapsed_s": (
                round((now - window_start).total_seconds(), 1) if window_start is not None else 0.0
            ),
            "waited_s": round(
                ((window_start or now) - started).total_seconds(),
                1,
            ),
            "window_s": window_s,
        }
        try:
            await cb(payload)
        except Exception:  # progress is cosmetic (WebSocket); never let it break verification
            log.warning("verification progress callback failed", exc_info=True)


def _failing_reason(failing: Sequence[CriterionResult]) -> str:
    parts = [
        f"{r.criterion.label}: observed {_fmt(r.criterion.signal, r.observed)}" for r in failing
    ]
    return "failed " + "; ".join(parts)
