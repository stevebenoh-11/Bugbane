"""EWMA z-score baseline per (service, signal).

Exponentially weighted mean and variance (alpha = 0.1, so roughly the last 10 samples dominate).
The first samples use alpha = 1/n (an ordinary running mean/variance) so the baseline is not biased
toward the very first value. A sample is a breach only when, in the signal's bad direction:

    |z| >= z_threshold  and  |value - mean| >= min_abs_delta  (and value >= mean * min_ratio for up)

with z = (value - mean) / max(std, std_floor). The baseline is NOT updated with breaching samples,
nor while the caller says the key is open (`frozen`), so an ongoing anomaly is never absorbed;
`adapt` forces an update (re-baselining after a long-lived level shift).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from sentinel_brain.detection.config import EwmaSignalRule


@dataclass(slots=True)
class _State:
    mean: float
    var: float
    n: int


@dataclass(frozen=True, slots=True)
class EwmaResult:
    value: float
    mean: float  # baseline before this sample
    std: float  # raw baseline std before this sample
    z: float  # computed with the floored std
    breached: bool
    n: int  # samples in the baseline before this one


class EwmaBaseline:
    def __init__(self, alpha: float, z: float) -> None:
        self.alpha = alpha
        self.z_threshold = z
        self._states: dict[tuple[str, str], _State] = {}

    def stats(self, service: str, signal: str) -> tuple[float, float, int] | None:
        """(mean, std, n) of the current baseline, or None before the first sample."""
        st = self._states.get((service, signal))
        if st is None:
            return None
        return st.mean, math.sqrt(st.var), st.n

    def observe(
        self,
        service: str,
        signal: str,
        value: float,
        rule: EwmaSignalRule,
        *,
        detect: bool = True,
        frozen: bool = False,
        adapt: bool = False,
    ) -> EwmaResult:
        key = (service, signal)
        st = self._states.get(key)
        if st is None:
            self._states[key] = _State(mean=value, var=0.0, n=1)
            return EwmaResult(value=value, mean=value, std=0.0, z=0.0, breached=False, n=0)
        std = math.sqrt(st.var)
        delta = value - st.mean
        z = delta / max(std, rule.std_floor)
        breached = detect and self._breach(rule, value, st.mean, delta, z)
        result = EwmaResult(value=value, mean=st.mean, std=std, z=z, breached=breached, n=st.n)
        if adapt or not (frozen or breached):
            self._update(st, value)
        return result

    def _breach(
        self, rule: EwmaSignalRule, value: float, mean: float, delta: float, z: float
    ) -> bool:
        up = (
            z >= self.z_threshold
            and delta >= rule.min_abs_delta
            and (mean <= 0 or value >= mean * rule.min_ratio)
        )
        down = z <= -self.z_threshold and -delta >= rule.min_abs_delta
        if rule.direction == "up":
            return up
        if rule.direction == "down":
            return down
        return up or down

    def _update(self, st: _State, value: float) -> None:
        a = max(self.alpha, 1.0 / (st.n + 1))
        diff = value - st.mean
        incr = a * diff
        st.mean += incr
        st.var = (1 - a) * (st.var + diff * incr)
        st.n += 1
