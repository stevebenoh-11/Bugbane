"""Prometheus metrics. One registry per app instance, so tests can build many apps side by side.

Sentinel reads these through Prometheus. The `shoplite_chaos_*` families exist only for the
verification scripts and the eval harness: Sentinel's detectors must never use them (D-023).
"""

from dataclasses import dataclass

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram
from prometheus_client.gc_collector import GCCollector
from prometheus_client.process_collector import ProcessCollector

LATENCY_BUCKETS = (
    0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0, 10.0,
)  # fmt: skip


@dataclass(frozen=True)
class Metrics:
    registry: CollectorRegistry
    requests: Counter
    latency: Histogram
    in_flight: Gauge
    client_requests: Counter
    client_latency: Histogram
    dependency_calls: Counter
    db_pool_in_use: Gauge
    db_pool_size: Gauge
    log_messages: Counter
    chaos_active: Gauge
    chaos_leaked_bytes: Gauge


def create_metrics(version: str, bug_mode: str) -> Metrics:
    registry = CollectorRegistry()
    ProcessCollector(registry=registry)
    GCCollector(registry=registry)

    build_info = Gauge(
        "shoplite_build_info", "Running build", ["version", "bug_mode"], registry=registry
    )
    build_info.labels(version, bug_mode).set(1)

    return Metrics(
        registry=registry,
        requests=Counter(
            "http_requests",
            "HTTP requests served",
            ["route", "method", "status"],
            registry=registry,
        ),
        latency=Histogram(
            "http_request_duration_seconds",
            "HTTP request latency",
            ["route"],
            buckets=LATENCY_BUCKETS,
            registry=registry,
        ),
        in_flight=Gauge("http_requests_in_flight", "Requests in progress", registry=registry),
        client_requests=Counter(
            "http_client_requests",
            "Outgoing HTTP calls to other services (dependency discovery)",
            ["target", "status"],
            registry=registry,
        ),
        client_latency=Histogram(
            "http_client_request_duration_seconds",
            "Outgoing HTTP call latency",
            ["target"],
            buckets=LATENCY_BUCKETS,
            registry=registry,
        ),
        dependency_calls=Counter(
            "dependency_calls",
            "Calls to non-HTTP dependencies (database, cache)",
            ["target", "status"],
            registry=registry,
        ),
        db_pool_in_use=Gauge("db_pool_in_use", "DB connections checked out", registry=registry),
        db_pool_size=Gauge("db_pool_size", "DB pool maximum size", registry=registry),
        log_messages=Counter("log_messages", "Log lines written", ["level"], registry=registry),
        chaos_active=Gauge(
            "shoplite_chaos_active",
            "Injected fault active (1) or not (0)",
            ["fault"],
            registry=registry,
        ),
        chaos_leaked_bytes=Gauge(
            "shoplite_chaos_leaked_bytes", "Bytes held by the memory-leak fault", registry=registry
        ),
    )
