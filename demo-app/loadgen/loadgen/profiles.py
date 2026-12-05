"""Traffic profiles: baseline (steady, +/-20%), surge (5x for a while), diurnal (sinusoid, S9)."""

import math
import random
from dataclasses import dataclass
from typing import Final, Literal

ProfileName = Literal["baseline", "surge", "diurnal"]
PROFILES: Final[tuple[ProfileName, ...]] = ("baseline", "surge", "diurnal")

BASE_RPS: Final = 20.0
BASELINE_JITTER: Final = 0.2
SURGE_MULTIPLIER: Final = 5.0
SURGE_JITTER: Final = 0.1
DIURNAL_PERIOD_S: Final = 300.0  # a compressed "day": one cycle every 5 minutes
DIURNAL_AMPLITUDE: Final = 0.6
DIURNAL_JITTER: Final = 0.1


@dataclass(frozen=True)
class ActiveProfile:
    name: ProfileName
    started_at: float
    duration_s: float | None = None

    def expired(self, now: float) -> bool:
        return self.duration_s is not None and now - self.started_at >= self.duration_s


def target_rps(
    profile: ActiveProfile, now: float, rng: random.Random, base_rps: float = BASE_RPS
) -> float:
    if profile.name == "surge":
        return base_rps * SURGE_MULTIPLIER * rng.uniform(1 - SURGE_JITTER, 1 + SURGE_JITTER)
    if profile.name == "diurnal":
        phase = 2 * math.pi * (now - profile.started_at) / DIURNAL_PERIOD_S
        level = 1 + DIURNAL_AMPLITUDE * math.sin(phase)
        return base_rps * level * rng.uniform(1 - DIURNAL_JITTER, 1 + DIURNAL_JITTER)
    return base_rps * rng.uniform(1 - BASELINE_JITTER, 1 + BASELINE_JITTER)
