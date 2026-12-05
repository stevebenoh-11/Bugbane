"""Prometheus collector: one instant-query round per sample -> `PromPoll`.

Only the PromQL in `QUERY_TEMPLATES` is ever sent (an allowlist). None of it may reference the
`shoplite_chaos_*` metric families: those are the eval harness's answer key (D-023), and a test
checks the guarantee.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import Mapping
from datetime import datetime
from string import Template
from typing import Any, Final

import httpx

from sentinel_brain.collectors.model import EdgeKind, EdgeSample, PromPoll, PromServiceSample

log = logging.getLogger(__name__)


class CollectorError(Exception):
    """A collector could not produce a sample (transport failure or unusable response)."""


# Operational routes are not user traffic: they must not dilute rps, p95 or the error rate.
EXCLUDED_ROUTES: Final = "/health|/metrics|/chaos/.*|/admin/.*"
_SERVED: Final = f'job="shoplite",route!~"{EXCLUDED_ROUTES}"'

# name -> PromQL with `$window` for the rate window. The only queries this module can send.
QUERY_TEMPLATES: Final[Mapping[str, str]] = {
    "rps": f"sum by (service) (rate(http_requests_total{{{_SERVED}}}[$window]))",
    "errors": (f'sum by (service) (rate(http_requests_total{{{_SERVED},status=~"5.."}}[$window]))'),
    "p95_ms": (
        "histogram_quantile(0.95, sum by (service, le) "
        f"(rate(http_request_duration_seconds_bucket{{{_SERVED}}}[$window]))) * 1000"
    ),
    "db_pool_in_use": 'max by (service) (db_pool_in_use{job="shoplite"})',
    "http_edges": (
        "sum by (service, target, status) "
        '(rate(http_client_requests_total{job="shoplite"}[$window]))'
    ),
    "dependency_edges": (
        'sum by (service, target, status) (rate(dependency_calls_total{job="shoplite"}[$window]))'
    ),
    "targets_up": 'sum by (service) (up{job="shoplite"})',
}

MIN_EDGE_RPS: Final = 0.001
_WINDOW_RE: Final = re.compile(r"^[1-9][0-9]*(ms|s|m|h)$")
_HTTP_ERROR_STATUSES: Final = frozenset({"error", "timeout"})

Vector = list[tuple[dict[str, str], float | None]]


def render_queries(rate_window: str) -> dict[str, str]:
    """The allowlisted queries with the rate window filled in."""
    if not _WINDOW_RE.match(rate_window):
        raise ValueError(f"invalid PromQL rate window: {rate_window!r}")
    return {name: Template(t).substitute(window=rate_window) for name, t in QUERY_TEMPLATES.items()}


def _num(raw: object) -> float | None:
    try:
        value = float(str(raw))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


class PrometheusCollector:
    def __init__(self, client: httpx.AsyncClient, base_url: str, rate_window: str = "20s") -> None:
        self._client = client
        self._url = base_url.rstrip("/") + "/api/v1/query"
        self._queries = render_queries(rate_window)
        self._allowed = frozenset(self._queries.values())

    @property
    def queries(self) -> Mapping[str, str]:
        return dict(self._queries)

    async def poll(self, now: datetime) -> PromPoll:
        names = list(self._queries)
        results = await asyncio.gather(
            *(self._query(self._queries[n]) for n in names), return_exceptions=True
        )
        vectors: dict[str, Vector] = {}
        for name, result in zip(names, results, strict=True):
            if isinstance(result, BaseException):
                if isinstance(result, CollectorError):
                    raise result
                raise CollectorError(f"prometheus query {name!r} failed: {result!r}") from result
            vectors[name] = result
        return _assemble(now, vectors)

    async def _query(self, query: str) -> Vector:
        if query not in self._allowed:  # defence in depth: never send ad-hoc PromQL
            raise CollectorError("query is not in the allowlist")
        try:
            resp = await self._client.get(self._url, params={"query": query})
        except httpx.HTTPError as exc:
            raise CollectorError(f"prometheus unreachable: {exc!r}") from exc
        if resp.status_code != 200:
            raise CollectorError(f"prometheus returned HTTP {resp.status_code}")
        try:
            body: Any = resp.json()
        except ValueError as exc:
            raise CollectorError("prometheus returned invalid JSON") from exc
        if not isinstance(body, dict) or body.get("status") != "success":
            error = body.get("error") if isinstance(body, dict) else None
            raise CollectorError(f"prometheus query failed: {error!r}")
        data = body.get("data")
        if not isinstance(data, dict) or data.get("resultType") != "vector":
            raise CollectorError("prometheus returned a non-vector result")
        out: Vector = []
        for item in data.get("result") or []:
            if not isinstance(item, dict):
                continue
            metric = item.get("metric") or {}
            value = item.get("value")
            if not isinstance(metric, dict) or not isinstance(value, list) or len(value) != 2:
                continue
            out.append(({str(k): str(v) for k, v in metric.items()}, _num(value[1])))
        return out


def _by_service(vector: Vector) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    for labels, value in vector:
        service = labels.get("service")
        if service:
            out[service] = value
    return out


def _edges(vector: Vector, kind: EdgeKind) -> list[EdgeSample]:
    totals: dict[tuple[str, str], list[float]] = {}
    for labels, value in vector:
        source, target = labels.get("service"), labels.get("target")
        if not source or not target or value is None:
            continue
        status = labels.get("status", "")
        if kind == "http":
            is_error = status.startswith("5") or status in _HTTP_ERROR_STATUSES
        else:
            is_error = status == "error"
        acc = totals.setdefault((source, target), [0.0, 0.0])
        acc[0] += value
        if is_error:
            acc[1] += value
    edges: list[EdgeSample] = []
    for (source, target), (rps, errors) in sorted(totals.items()):
        if rps < MIN_EDGE_RPS:
            continue
        edges.append(
            EdgeSample(
                source=source,
                target=target,
                kind=kind,
                rps=rps,
                error_rate=min(1.0, max(0.0, errors / rps)),
            )
        )
    return edges


def _assemble(now: datetime, v: Mapping[str, Vector]) -> PromPoll:
    rps = _by_service(v["rps"])
    errors = _by_service(v["errors"])
    p95 = _by_service(v["p95_ms"])
    pool = _by_service(v["db_pool_in_use"])
    up = _by_service(v["targets_up"])
    names = set(rps) | set(p95) | set(pool) | set(up)
    services: dict[str, PromServiceSample] = {}
    for name in sorted(names):
        r = rps.get(name)
        error_rate: float | None = None
        if r is not None and r > 0:
            error_rate = min(1.0, max(0.0, (errors.get(name) or 0.0) / r))
        services[name] = PromServiceSample(
            service=name,
            rps=r,
            p95_ms=p95.get(name),
            error_rate=error_rate,
            db_pool_in_use=pool.get(name),
        )
    edges = _edges(v["http_edges"], "http") + _edges(v["dependency_edges"], "dependency")
    targets_up = {name: round(value) for name, value in up.items() if value is not None}
    return PromPoll(ts=now, services=services, edges=tuple(edges), targets_up=targets_up)
