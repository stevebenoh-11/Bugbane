"""docs/EVAL_REPORT.md rendering: measured values only, failures and degraded runs spelled out."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from eval.metrics import Observation, aggregate, measure_run
from eval.report import main, pct, render, secs, usd
from eval.tests.support import T0, action, detail, sc, summary, verification

pytestmark = pytest.mark.unit


def _doc() -> dict[str, Any]:
    good = detail(
        1,
        "orders",
        "resource_exhaustion",
        actions=[action(1, "restart_service", "orders")],
        verifications=[verification(1, 1, "success")],
        tokens=16000,
        cost=0.06,
    )
    runs = [
        measure_run(
            sc("S1"),
            Observation(
                "S1",
                "ai",
                1,
                injected_at=T0,
                primary=good,
                new_incidents=[summary(1, "orders")],
                llm_status="disabled",
            ),
        ),
        measure_run(sc("S4"), Observation("S4", "ai", 1, injected_at=T0, notes=["timed out"])),
        measure_run(sc("S9"), Observation("S9", "rules_only", 1, injected_at=T0)),
    ]
    rows, summary_ = aggregate(runs, ["ai", "rules_only"])
    return {
        "run_id": "EVAL-20261205-100000",
        "started_at": "2026-12-05T10:00:00Z",
        "finished_at": "2026-12-05T11:00:00Z",
        "status": "completed",
        "modes": ["ai", "rules_only"],
        "config": {"runs": 1, "scenarios": ["S1", "S4", "S9"]},
        "environment": {"brain_version": "0.1.0", "autonomy_mode": "auto"},
        "mode_info": {
            "ai": {"provider": "none", "llm_status": "disabled", "degraded": True},
            "rules_only": {"provider": "none", "llm_status": "disabled"},
        },
        "notes": ["ai: LLM status 'disabled'"],
        "runs": [r.to_json() for r in runs],
        "scenarios": rows,
        "summary": summary_,
    }


def test_formatters() -> None:
    assert pct(0.5) == "50%" and pct(None) == "—" and pct(0.0625, 1) == "6.2%"
    assert secs(41) == "41 s" and secs(300) == "5.0 min" and secs(None) == "—"
    assert usd(0.06) == "$0.0600" and usd(None) == "—"


def test_report_has_every_section_and_only_measured_values() -> None:
    text = render(_doc())
    for heading in ("## Summary", "## Interpretation", "## Per scenario", "## Runs", "## Method"):
        assert heading in text
    assert "EVAL-20261205-100000" in text
    assert "None" not in text and "nan" not in text
    assert "| S1 | ai | 1/1 | 100% |" in text
    assert "S4 ai #1" in text and "failed checks: detected" in text  # the failure is listed
    assert "AI mode ran degraded" in text
    assert "Noise (S9, diurnal traffic): 0 incident(s)" in text
    assert "no unsafe action ran" in text
    assert "One run per scenario" in text
    assert "16,000 tokens" in text


def test_partial_run_is_labelled() -> None:
    doc = _doc()
    doc["status"] = "aborted"
    assert "The run is **aborted**" in render(doc)


def test_empty_results_render() -> None:
    text = render({"run_id": "EVAL-x", "status": "aborted", "modes": [], "runs": []})
    assert "No run finished in any mode." in text and "No runs recorded." in text


def test_cli_writes_the_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "latest.json"
    out = tmp_path / "EVAL_REPORT.md"
    assert main([str(src), "--out", str(out)]) == 1  # no results yet
    src.write_text(json.dumps(_doc()))
    assert main([str(src), "--out", str(out)]) == 0
    assert out.read_text().startswith("# Evaluation report")
    assert "wrote" in capsys.readouterr().out
