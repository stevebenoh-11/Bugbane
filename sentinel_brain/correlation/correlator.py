"""Grouping (BUILD_PLAN 8.3): an anomaly joins an active incident if it started within `window_s`
of the incident's last activity and its service is within `max_hops` of an incident service;
otherwise it opens a new incident.

Whether an anomaly may *open* an incident at all (severity gate) is the caller's decision.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sentinel_brain.correlation.callgraph import CallGraph
from sentinel_brain.correlation.model import AnomalyRef, IncidentRef


def last_activity(incident: IncidentRef, now: datetime) -> datetime:
    """Latest end of the incident's anomalies; an open anomaly counts as active `now`."""
    if not incident.anomalies:
        return incident.opened_at
    return max(a.ended_at if a.ended_at is not None else now for a in incident.anomalies)


def _distance(service: str, incident: IncidentRef, graph: CallGraph) -> int | None:
    best: int | None = None
    for other in incident.services:
        hops = 0 if other == service else graph.hops(service, other)
        if hops is not None and (best is None or hops < best):
            best = hops
    return best


def assign(
    anomaly: AnomalyRef,
    incidents: Sequence[IncidentRef],
    graph: CallGraph,
    *,
    now: datetime,
    window_s: float = 120.0,
    max_hops: int = 2,
) -> int | None:
    """Id of the active incident `anomaly` joins, or None to open a new incident.

    Among several matches: fewest hops, then most recent activity, then lowest id.
    """
    best: tuple[int, float, int] | None = None
    for incident in incidents:
        if not incident.is_active:
            continue
        activity = last_activity(incident, now)
        if (anomaly.started_at - activity).total_seconds() > window_s:
            continue
        hops = _distance(anomaly.service, incident, graph)
        if hops is None or hops > max_hops:
            continue
        key = (hops, -activity.timestamp(), incident.id)
        if best is None or key < best:
            best = key
    return None if best is None else best[2]
