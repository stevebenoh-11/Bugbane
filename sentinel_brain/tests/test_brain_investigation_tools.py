"""Investigator read-only tools: strict schemas, input validation, evidence drafts (8.4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sentinel_brain.investigation.model import EvidenceDraft
from sentinel_brain.investigation.tools import TOOL_SPECS, InvestigationTools, ToolError
from sentinel_brain.llm.provider import ToolCall
from sentinel_brain.tests.investigation_support import CATALOG, s3, s4, s5


def _tools(tmp_path: Path | None = None) -> InvestigationTools:
    w, ctx = s5()
    if tmp_path is None:
        return InvestigationTools(w.store, CATALOG, ctx)
    return InvestigationTools(w.store, CATALOG, ctx, runbooks_dir=tmp_path)


async def _run(tools: InvestigationTools, name: str, **args: Any) -> EvidenceDraft | ToolError:
    return await tools.run(ToolCall(id="t1", name=name, input=args))


def test_tool_specs_are_strict() -> None:
    names = {s.name for s in TOOL_SPECS}
    assert names == {
        "get_metrics",
        "get_logs",
        "get_log_templates",
        "get_events",
        "get_deployments",
        "get_dependencies",
        "search_kb",
        "get_runbook",
    }
    for spec in TOOL_SPECS:
        schema = spec.input_schema
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        assert schema["required"] == list(schema["properties"])
        assert spec.description
    props = {s.name: s.input_schema["properties"] for s in TOOL_SPECS}
    assert props["get_metrics"]["window_s"]["type"] == ["integer", "null"]
    assert "p95_ms" in props["get_metrics"]["signal"]["enum"]
    assert None in props["get_logs"]["level"]["enum"]
    assert "dependency_failure" in props["get_runbook"]["category"]["enum"]


async def test_get_metrics_returns_a_metric_draft_and_caps_the_window() -> None:
    out = await _run(_tools(), "get_metrics", service="inventory", signal="p95_ms", window_s=99999)
    assert isinstance(out, EvidenceDraft)
    assert out.kind == "metric"
    assert out.service == "inventory"
    assert out.payload["window_s"] == 1800
    assert out.payload["values"]["max"] == 1200.0
    default = await _run(_tools(), "get_metrics", service="orders", signal="rps", window_s=None)
    assert isinstance(default, EvidenceDraft)
    assert default.payload["window_s"] == 300


@pytest.mark.parametrize(
    ("name", "args", "needle"),
    [
        ("get_metrics", {"service": "nginx", "signal": "p95_ms", "window_s": None}, "known"),
        ("get_metrics", {"service": "orders", "signal": "latency", "window_s": None}, "one of"),
        ("get_metrics", {"service": "orders", "signal": "rps", "window_s": "5m"}, "type"),
        ("get_metrics", {"service": "orders", "signal": "rps", "window_s": True}, "type"),
        ("get_metrics", {"service": "orders", "signal": "rps"}, "missing"),
        (
            "get_metrics",
            {"service": "orders", "signal": "rps", "window_s": 60, "x": 1},
            "unexpected",
        ),
        (
            "get_logs",
            {"service": "orders", "window_s": 60, "level": "FATAL", "template_id": None},
            "one of",
        ),
        ("get_runbook", {"category": "aliens"}, "one of"),
        ("drop_database", {}, "unknown tool"),
    ],
)
async def test_bad_input_returns_a_readable_error(
    name: str, args: dict[str, Any], needle: str
) -> None:
    out = await _tools().run(ToolCall(id="t1", name=name, input=args))
    assert isinstance(out, ToolError)
    assert needle in out.message


async def test_unknown_service_lists_known_ones() -> None:
    out = await _run(_tools(), "get_log_templates", service="payment")
    assert isinstance(out, ToolError)
    assert "gateway, orders, payments, inventory" in out.message


async def test_get_logs_filters_level_and_template() -> None:
    tools = _tools()
    out = await _run(
        tools, "get_logs", service="orders", window_s=600, level="WARNING", template_id=None
    )
    assert isinstance(out, EvidenceDraft)
    assert {t["template_id"] for t in out.payload["templates"]} == {4, 5}
    only = await _run(tools, "get_logs", service="orders", window_s=600, level=None, template_id=5)
    assert isinstance(only, EvidenceDraft)
    assert [t["template_id"] for t in only.payload["templates"]] == [5]
    none = await _run(
        tools, "get_logs", service="payments", window_s=60, level="ERROR", template_id=None
    )
    assert isinstance(none, ToolError)


async def test_get_log_templates() -> None:
    out = await _run(_tools(), "get_log_templates", service="orders")
    assert isinstance(out, EvidenceDraft)
    assert out.kind == "log"
    assert out.payload["values"]["template_4_count"] == 37.0


async def test_get_events_merges_container_state() -> None:
    w, ctx = s4()
    tools = InvestigationTools(w.store, CATALOG, ctx)
    out = await _run(tools, "get_events", service="inventory", window_s=1800)
    assert isinstance(out, EvidenceDraft)
    assert out.kind == "event"
    assert out.payload["values"]["die"] == 1.0
    assert out.payload["values"]["running"] == 0.0
    quiet = await _run(tools, "get_events", service="payments", window_s=None)
    assert isinstance(quiet, ToolError)


async def test_get_deployments() -> None:
    w, ctx = s3()
    tools = InvestigationTools(w.store, CATALOG, ctx)
    out = await _run(tools, "get_deployments", service="payments")
    assert isinstance(out, EvidenceDraft)
    assert out.kind == "deploy"
    assert "payments:v2" in out.payload["entities"]
    assert out.payload["running_versions"] == ["v2"]
    other = await _run(tools, "get_deployments", service="orders")
    assert isinstance(other, EvidenceDraft)
    assert other.payload["deployments"] == []


async def test_get_dependencies_and_kb_and_runbook(tmp_path: Path) -> None:
    (tmp_path / "crash.md").write_text("# Crash\nRestart the container.\n", encoding="utf-8")
    tools = _tools(tmp_path)
    deps = await _run(tools, "get_dependencies", service="inventory")
    assert isinstance(deps, EvidenceDraft)
    assert deps.kind == "graph"
    assert deps.payload["callers"]["inventory"] == ["gateway", "orders"]
    kb = await _run(tools, "search_kb", fingerprint="inventory dependency_failure p95_ms")
    assert isinstance(kb, EvidenceDraft)
    assert kb.kind == "kb"
    assert kb.summary == "No knowledge-base entries yet."
    rb = await _run(tools, "get_runbook", category="crash")
    assert isinstance(rb, EvidenceDraft)
    assert "Restart the container." in rb.payload["text"]
    missing = await _run(tools, "get_runbook", category="db_issue")
    assert isinstance(missing, ToolError)
