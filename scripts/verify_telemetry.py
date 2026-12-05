"""Phase 2 acceptance: the brain sees the live system (BUILD_PLAN Phase 2).

Run with the stack up and loadgen running: `make verify-telemetry`.
Checks /api/health components, /api/graph (6 nodes, every expected edge declared AND discovered),
/api/services (live rps/p95/cpu/mem that update every 5 s), the metrics series endpoint, and one
`metrics.tick` over the WebSocket. Exits 1 if any check fails.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import websockets

BRAIN = "http://127.0.0.1:8000"
WS_URL = "ws://127.0.0.1:8000/ws"
APP_SERVICES = {"gateway", "orders", "payments", "inventory"}
NODE_KINDS = {
    "gateway": "service",
    "orders": "service",
    "payments": "service",
    "inventory": "service",
    "shop-db": "database",
    "redis": "cache",
}
EXPECTED_EDGES = {
    ("gateway", "orders"),
    ("gateway", "inventory"),
    ("orders", "payments"),
    ("orders", "inventory"),
    ("orders", "shop-db"),
    ("orders", "redis"),
    ("payments", "shop-db"),
    ("inventory", "shop-db"),
}
LIVE_METRICS = ("rps", "p95_ms", "cpu_pct", "mem_mb", "mem_pct")


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


def get(path: str) -> Any:
    with urllib.request.urlopen(BRAIN + path, timeout=10) as resp:
        return json.load(resp)


def check_health() -> Check:
    body = get("/api/health")
    comps = body.get("components", {})
    want = ("brain", "db", "prometheus", "collectors")
    bad = {k: comps.get(k) for k in want if comps.get(k) != "ok"}
    return Check("health", not bad, f"components={comps}" if bad else f"{want} all ok")


def check_graph() -> Check:
    g = get("/api/graph")
    kinds = {n["id"]: n["kind"] for n in g["nodes"]}
    problems: list[str] = []
    for node, kind in NODE_KINDS.items():
        if kinds.get(node) != kind:
            problems.append(f"node {node}: {kinds.get(node)!r} != {kind!r}")
    edges = {(e["source"], e["target"]): e for e in g["edges"]}
    for edge in sorted(EXPECTED_EDGES):
        e = edges.get(edge)
        if e is None:
            problems.append(f"missing edge {edge}")
        elif not (e["declared"] and e["discovered"]):
            problems.append(f"edge {edge} declared={e['declared']} discovered={e['discovered']}")
    extra = sorted(set(edges) - EXPECTED_EDGES)
    if extra:
        problems.append(f"unexpected edges {extra}")
    detail = (
        "; ".join(problems) or f"{len(kinds)} nodes, {len(edges)} edges, all declared+discovered"
    )
    return Check("graph", not problems, detail)


def _services() -> dict[str, dict[str, Any]]:
    return {s["name"]: s for s in get("/api/services")["items"]}


def check_services_live() -> Check:
    first = _services()
    time.sleep(6)
    second = _services()
    problems: list[str] = []
    if set(second) != APP_SERVICES:
        problems.append(f"services {sorted(second)}")
    for name in sorted(APP_SERVICES & set(second)):
        m = second[name]["metrics"]
        missing = [k for k in LIVE_METRICS if m.get(k) is None]
        if missing:
            problems.append(f"{name} null {missing}")
        if second[name]["updated_at"] == first.get(name, {}).get("updated_at"):
            problems.append(f"{name} updated_at did not advance")
    summary = ", ".join(
        f"{n}: {s['metrics']['rps']} rps p95 {s['metrics']['p95_ms']} ms "
        f"cpu {s['metrics']['cpu_pct']}% mem {s['metrics']['mem_mb']} MB [{s['status']}]"
        for n, s in sorted(second.items())
    )
    return Check("services_live", not problems, "; ".join(problems) or summary)


def check_series() -> Check:
    body = get("/api/services/orders/metrics?window=1m&signals=rps,p95_ms")
    pts = body["series"].get("rps", [])
    ok = body["step_s"] == 5 and len(pts) >= 5 and set(body["series"]) == {"rps", "p95_ms"}
    return Check("series", ok, f"{len(pts)} rps points in 1m, baseline={body.get('baseline')}")


def check_404_envelope() -> Check:
    try:
        get("/api/services/nope/metrics")
    except urllib.error.HTTPError as exc:
        body = json.load(exc)
        ok = exc.code == 404 and body.get("error", {}).get("code") == "not_found"
        return Check("error_envelope", ok, f"{exc.code} {body}")
    return Check("error_envelope", False, "expected 404")


async def _ws_tick() -> dict[str, Any]:
    async with websockets.connect(WS_URL, open_timeout=5) as ws:
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=12))
            if msg.get("type") == "metrics.tick":
                return dict(msg)


def check_websocket() -> Check:
    msg = asyncio.run(_ws_tick())
    services = {s["name"] for s in msg["data"]["services"]}
    edges = msg["data"]["graph"]["edges"]
    ok = services == APP_SERVICES and len(edges) >= len(EXPECTED_EDGES)
    return Check("websocket", ok, f"metrics.tick with {len(services)} services, {len(edges)} edges")


def main() -> int:
    checks: list[Callable[[], Check]] = [
        check_health,
        check_graph,
        check_services_live,
        check_series,
        check_404_envelope,
        check_websocket,
    ]
    failed = 0
    for fn in checks:
        try:
            result = fn()
        except Exception as exc:  # report every check, never stop at the first error
            result = Check(
                fn.__name__.removeprefix("check_"), False, f"{type(exc).__name__}: {exc}"
            )
        failed += not result.ok
        print(f"{'PASS' if result.ok else 'FAIL'}  {result.name:<15} {result.detail}")
    print(f"\n{len(checks) - failed}/{len(checks)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
