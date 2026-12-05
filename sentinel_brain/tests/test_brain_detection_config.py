"""detection.yaml -> DetectionConfig."""

from __future__ import annotations

from pathlib import Path

import pytest

from sentinel_brain.detection.config import (
    DEFAULT_DETECTION_PATH,
    DetectionConfig,
    DetectionConfigError,
    load_detection_config,
    parse_detection_config,
)


def test_repo_yaml_matches_code_defaults() -> None:
    cfg = load_detection_config(DEFAULT_DETECTION_PATH)
    assert cfg == DetectionConfig()
    assert cfg.sample_interval_s == 5 and cfg.warmup_s == 180
    assert cfg.persistence_samples == 3 and cfg.close_after_samples == 6
    assert cfg.ewma.alpha == 0.1 and cfg.ewma.z == 3.0
    assert cfg.ewma.signals["rps"].severity_when_breached == "info"
    assert cfg.ewma.signals["p95_ms"].direction == "up"
    assert cfg.burn_rate.critical.short == 14.4 and cfg.burn_rate.warning.long == 3
    assert cfg.predictive.eta_fire_s == 300 and cfg.predictive.min_samples_s == 60
    assert cfg.log.new_error_template_severity == {"ERROR": "warning", "CRITICAL": "critical"}
    assert cfg.event.hold_s == 60


def test_empty_yaml_is_all_defaults() -> None:
    assert parse_detection_config("") == DetectionConfig()


def test_config_is_frozen() -> None:
    cfg = DetectionConfig()
    with pytest.raises(ValueError):
        cfg.warmup_s = 1  # type: ignore[misc]


@pytest.mark.parametrize(
    "text",
    [
        "warmup_s: -1",
        "unknown_key: 1",
        "ewma: {alpha: 1.5}",
        "ewma: {signals: {bogus: {min_abs_delta: 1, std_floor: 1}}}",
        "burn_rate: {short_window_s: 300, long_window_s: 60}",
        "burn_rate: {critical: {short: 1, long: 1}}",
        "predictive: {window_s: 30}",
        "- a list",
        "a: [",
    ],
)
def test_invalid_config_rejected(text: str) -> None:
    with pytest.raises(DetectionConfigError):
        parse_detection_config(text)


def test_missing_file_rejected(tmp_path: Path) -> None:
    with pytest.raises(DetectionConfigError):
        load_detection_config(tmp_path / "nope.yaml")
