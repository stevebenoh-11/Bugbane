"""Detection thresholds: `config/detection.yaml` -> validated, immutable `DetectionConfig`.

Every field has a default equal to the shipped YAML, so `DetectionConfig()` is the demo tuning.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from sentinel_brain.collectors.model import Signal
from sentinel_brain.detection.model import Severity

# Repo layout: <repo>/sentinel_brain/detection/config.py -> <repo>/config/detection.yaml.
# In the brain container the package is /app/sentinel_brain, so this is /app/config/detection.yaml.
DEFAULT_DETECTION_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "detection.yaml"

Direction = Literal["up", "down", "both"]


class DetectionConfigError(ValueError):
    """detection.yaml is missing, unreadable or invalid."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EwmaSignalRule(_Frozen):
    """How one signal is judged against its EWMA baseline."""

    direction: Direction = "up"  # only deviations in this direction are anomalous
    min_abs_delta: float = Field(ge=0)  # |value - mean| must also reach this (signal units)
    std_floor: float = Field(gt=0)  # z is computed with max(std, std_floor)
    min_ratio: float = Field(default=1.0, ge=1.0)  # "up" only: value >= mean * min_ratio too
    severity_when_breached: Severity = "warning"


def _default_signals() -> dict[Signal, EwmaSignalRule]:
    return {
        # rps is info at 2x the baseline; the engine makes >= surge_ratio a warning "traffic surge".
        "rps": EwmaSignalRule(
            direction="up",
            min_abs_delta=5.0,
            std_floor=2.0,
            min_ratio=2.0,
            severity_when_breached="info",
        ),
        "p95_ms": EwmaSignalRule(direction="up", min_abs_delta=50.0, std_floor=5.0, min_ratio=1.5),
        "error_rate": EwmaSignalRule(direction="up", min_abs_delta=0.02, std_floor=0.005),
        "cpu_pct": EwmaSignalRule(direction="up", min_abs_delta=15.0, std_floor=2.0),
        "mem_pct": EwmaSignalRule(direction="up", min_abs_delta=20.0, std_floor=2.0),
        "db_pool_in_use": EwmaSignalRule(direction="up", min_abs_delta=3.0, std_floor=0.5),
    }


class EwmaConfig(_Frozen):
    alpha: float = Field(default=0.1, gt=0, lt=1)
    z: float = Field(default=3.0, gt=0)
    # An anomaly still open after this long is treated as the new normal: the baseline adapts again
    # (so a permanent level shift eventually closes instead of staying open forever).
    rebaseline_after_s: float = Field(default=900.0, gt=0)
    signals: dict[Signal, EwmaSignalRule] = Field(default_factory=_default_signals)


class SloConfig(_Frozen):
    persistence: int = Field(default=3, ge=1)  # consecutive breaching samples before opening
    health_persistence: int = Field(default=2, ge=1)
    min_rps: float = Field(default=0.5, ge=0)  # p95 / error rate ignored below this traffic
    severity: Severity = "warning"  # p95 / error rate above SLO
    unhealthy_severity: Severity = "warning"
    down_severity: Severity = "critical"


class BurnThreshold(_Frozen):
    short: float = Field(gt=0)  # burn rate over the short window (x sustainable rate)
    long: float = Field(gt=0)  # and over the long window, both must be reached


class BurnRateConfig(_Frozen):
    short_window_s: float = Field(default=60.0, gt=0)
    long_window_s: float = Field(default=300.0, gt=0)
    critical: BurnThreshold = BurnThreshold(short=14.4, long=6.0)
    warning: BurnThreshold = BurnThreshold(short=6.0, long=3.0)
    persistence: int = Field(default=2, ge=1)
    min_samples: int = Field(default=3, ge=1)  # samples with traffic in the short window

    @model_validator(mode="after")
    def _ordered(self) -> BurnRateConfig:
        if self.long_window_s <= self.short_window_s:
            raise ValueError("burn_rate.long_window_s must be > short_window_s")
        if self.critical.short < self.warning.short or self.critical.long < self.warning.long:
            raise ValueError("burn_rate.critical thresholds must be >= warning thresholds")
        return self


def _default_new_template_severity() -> dict[str, Severity]:
    return {"ERROR": "warning", "CRITICAL": "critical"}


class LogConfig(_Frozen):
    # Level of a template first seen after warm-up -> severity. Levels not listed are ignored.
    new_error_template_severity: dict[str, Severity] = Field(
        default_factory=_default_new_template_severity
    )
    novelty_s: float = Field(default=300.0, gt=0)  # a new template stays "new" this long
    spike_ratio: float = Field(default=5.0, gt=1)
    spike_window_s: float = Field(default=30.0, gt=0)
    min_spike_count: int = Field(default=10, ge=1)  # lines in the window, whatever the baseline
    min_baseline_s: float = Field(default=60.0, ge=0)  # baseline observed before spikes count
    spike_persistence: int = Field(default=2, ge=1)
    max_template_chars: int = Field(default=160, ge=20)


class PredictiveConfig(_Frozen):
    min_samples_s: float = Field(default=60.0, gt=0)  # D-004: start after 60 s of data
    window_s: float = Field(default=120.0, gt=0)  # regression over up to the last 2 min
    eta_fire_s: float = Field(default=300.0, gt=0)  # fire when exhaustion is < 5 min away
    critical_eta_s: float = Field(default=120.0, ge=0)
    min_r2: float = Field(default=0.8, ge=0, le=1)
    default_mem_limit_mb: float = Field(default=256.0, gt=0)
    severity: Severity = "warning"

    @model_validator(mode="after")
    def _ordered(self) -> PredictiveConfig:
        if self.window_s < self.min_samples_s:
            raise ValueError("predictive.window_s must be >= min_samples_s")
        return self


class EventConfig(_Frozen):
    hold_s: float = Field(default=60.0, gt=0)  # an event anomaly stays open this long
    # A `die` within this many seconds after a `kill` of the same container is an orderly stop
    # (docker stop / restart, e.g. a remediation) and is reported as info only.
    orderly_stop_window_s: float = Field(default=30.0, ge=0)


class DetectionConfig(_Frozen):
    sample_interval_s: float = Field(default=5.0, gt=0)
    warmup_s: float = Field(default=180.0, ge=0)
    persistence_samples: int = Field(default=3, ge=1)  # EWMA persistence filter
    close_after_samples: int = Field(default=6, ge=1)
    surge_ratio: float = Field(default=2.5, gt=1)  # rps >= ratio x EWMA mean -> traffic surge
    ewma: EwmaConfig = EwmaConfig()
    slo: SloConfig = SloConfig()
    burn_rate: BurnRateConfig = BurnRateConfig()
    log: LogConfig = LogConfig()
    predictive: PredictiveConfig = PredictiveConfig()
    event: EventConfig = EventConfig()


def parse_detection_config(text: str) -> DetectionConfig:
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise DetectionConfigError(f"detection.yaml is not valid YAML: {exc}") from exc
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise DetectionConfigError("detection.yaml must be a mapping")
    try:
        return DetectionConfig.model_validate(raw)
    except ValidationError as exc:
        raise DetectionConfigError(f"detection.yaml is invalid: {exc}") from exc


def load_detection_config(path: Path = DEFAULT_DETECTION_PATH) -> DetectionConfig:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DetectionConfigError(f"cannot read {path}: {exc}") from exc
    return parse_detection_config(text)
