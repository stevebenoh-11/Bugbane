"""Call graph used by correlation (BUILD_PLAN 8.3): declared deps (services.yaml) + discovered
edges (http_client_requests_total / dependency_calls_total).

Edges point caller -> callee ("a calls b"). "Downstream" means towards the callees: a slow
database is downstream of every service that (transitively) calls it.
"""

from __future__ import annotations

import math
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping

from sentinel_brain.catalog import Catalog
from sentinel_brain.collectors.store import TelemetryStore

_EMPTY: frozenset[str] = frozenset()


def _reachable(start: str, adjacency: Mapping[str, frozenset[str]]) -> frozenset[str]:
    """Every node reachable from `start` in one or more steps, excluding `start` itself."""
    seen: set[str] = set()
    todo = deque(adjacency.get(start, _EMPTY))
    while todo:
        node = todo.popleft()
        if node in seen:
            continue
        seen.add(node)
        todo.extend(adjacency.get(node, _EMPTY))
    seen.discard(start)
    return frozenset(seen)


class CallGraph:
    """Immutable directed graph of service calls. Self-edges are ignored."""

    __slots__ = ("_callees", "_callers", "_edges", "_nodes")

    def __init__(self, edges: Iterable[tuple[str, str]] = (), nodes: Iterable[str] = ()) -> None:
        names = set(nodes)
        pairs: set[tuple[str, str]] = set()
        for source, target in edges:
            names.update((source, target))
            if source != target:
                pairs.add((source, target))
        callees: dict[str, set[str]] = defaultdict(set)
        callers: dict[str, set[str]] = defaultdict(set)
        for source, target in pairs:
            callees[source].add(target)
            callers[target].add(source)
        self._nodes = frozenset(names)
        self._edges = frozenset(pairs)
        self._callees: dict[str, frozenset[str]] = {n: frozenset(callees[n]) for n in names}
        self._callers: dict[str, frozenset[str]] = {n: frozenset(callers[n]) for n in names}

    @classmethod
    def from_edges(cls, edges: Iterable[tuple[str, str]], nodes: Iterable[str] = ()) -> CallGraph:
        return cls(edges, nodes)

    @classmethod
    def from_catalog(
        cls, catalog: Catalog, store: TelemetryStore | None = None, min_rps: float = 0.01
    ) -> CallGraph:
        """Catalog nodes and declared edges, plus discovered edges whose total rps >= `min_rps`
        (undeclared endpoints become nodes)."""
        edges = list(catalog.declared_edges())
        if store is not None:
            totals: dict[tuple[str, str], float] = defaultdict(float)
            for sample in store.edges():
                if math.isfinite(sample.rps) and sample.rps > 0:
                    totals[(sample.source, sample.target)] += sample.rps
            edges.extend(pair for pair, rps in sorted(totals.items()) if rps >= min_rps)
        return cls(edges, catalog.names())

    @property
    def nodes(self) -> frozenset[str]:
        return self._nodes

    @property
    def edges(self) -> frozenset[tuple[str, str]]:
        return self._edges

    def calls(self, service: str) -> frozenset[str]:
        """Direct callees of `service`."""
        return self._callees.get(service, _EMPTY)

    def callers_of(self, service: str) -> frozenset[str]:
        """Transitive upstream: every service that (indirectly) calls `service`."""
        return _reachable(service, self._callers)

    def callees_of(self, service: str) -> frozenset[str]:
        """Transitive downstream: every service `service` (indirectly) calls."""
        return _reachable(service, self._callees)

    def is_downstream_of(self, a: str, b: str) -> bool:
        """True if `a` is reachable from `b` by following calls (b -> ... -> a), a != b."""
        return a != b and a in self.callees_of(b)

    def hops(self, a: str, b: str) -> int | None:
        """Undirected shortest-path length; 0 for a == b, None if unknown or disconnected."""
        if a == b:
            return 0
        if a not in self._nodes or b not in self._nodes:
            return None
        seen = {a}
        frontier = [a]
        depth = 0
        while frontier:
            depth += 1
            nxt: list[str] = []
            for node in frontier:
                for neighbour in self._callees[node] | self._callers[node]:
                    if neighbour == b:
                        return depth
                    if neighbour not in seen:
                        seen.add(neighbour)
                        nxt.append(neighbour)
            frontier = nxt
        return None
