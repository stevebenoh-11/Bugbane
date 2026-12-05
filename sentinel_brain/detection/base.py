"""What a detector hands the engine for one tick, plus number formatting for explanations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sentinel_brain.detection.model import SEVERITY_RANK, AnomalyCandidate, Severity


@dataclass(frozen=True, slots=True)
class Finding:
    """One abnormal verdict at one tick, with how the engine should treat its lifecycle."""

    candidate: AnomalyCandidate
    persistence: int = 1  # consecutive abnormal ticks before the anomaly opens
    close_after: int | None = None  # consecutive normal ticks before it closes (None = default)
    started_at: datetime | None = None  # when the abnormality began, if known better than the tick


def max_severity(a: Severity, b: Severity) -> Severity:
    return a if SEVERITY_RANK[a] >= SEVERITY_RANK[b] else b


def clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


# ---------- explanation formatting ----------
LABELS: Final[dict[str, str]] = {
    "rps": "traffic",
    "p95_ms": "p95",
    "error_rate": "error rate",
    "cpu_pct": "CPU",
    "mem_pct": "memory",
    "mem_mb": "memory",
    "restarts": "restarts",
    "db_pool_in_use": "DB pool in use",
}
_UNITS: Final[dict[str, str]] = {
    "rps": " rps",
    "p95_ms": " ms",
    "error_rate": "%",
    "cpu_pct": "%",
    "mem_pct": "%",
    "mem_mb": " MB",
    "db_pool_in_use": " conns",
}


def label(signal: str) -> str:
    return LABELS.get(signal, signal)


def num(signal: str, value: float) -> str:
    """The bare number as shown for `signal` (error rate as a percentage)."""
    if signal == "error_rate":
        return f"{value * 100:.1f}"
    if signal == "p95_ms":
        return f"{value:.0f}" if abs(value) >= 100 else f"{value:.1f}"
    if signal in {"mem_mb", "restarts"}:
        return f"{value:.0f}"
    return f"{value:.1f}"


def fmt(signal: str, value: float) -> str:
    return num(signal, value) + _UNITS.get(signal, "")


def fmt_baseline(signal: str, mean: float, std: float) -> str:
    return f"{num(signal, mean)}±{num(signal, std)}{_UNITS.get(signal, '')}"


def fmt_duration(seconds: float) -> str:
    """290 -> '4m50s', 45 -> '45s', 3600 -> '60m00s'."""
    total = max(0, round(seconds))
    minutes, secs = divmod(total, 60)
    return f"{minutes}m{secs:02d}s" if minutes else f"{secs}s"


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
