"""WebSocket /ws: server -> client push of live state (contract in docs/API.md).

Phase 2 sends `metrics.tick` after every internal `telemetry.tick`. Phase 3 also forwards the bus
events `anomaly.new`, `incident.created`, `incident.updated` (Phase 4: `agent.trace`; Phase 5:
`approval.requested`, `action.executed`; Phase 6: `verification.update`) unchanged as
`{"type", "ts", "data"}` (their publishers put the API-shaped object in `data`). Each connection
owns one bounded bus subscription: the bus drops a slow client's oldest events, never blocks the
publisher or other clients; queued ticks are coalesced into one.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import datetime
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from sentinel_brain.api.auth import ws_user
from sentinel_brain.api.services import build_service_items
from sentinel_brain.api.state import AppState, get_ws_state, iso_z
from sentinel_brain.bus import Event, Subscription
from sentinel_brain.correlation.graph import build_graph

log = logging.getLogger(__name__)

TELEMETRY_TICK: Final = "telemetry.tick"
METRICS_TICK: Final = "metrics.tick"
# Bus events forwarded to clients as-is (docs/API.md "WebSocket").
FORWARDED_EVENTS: Final = (
    "anomaly.new",
    "incident.created",
    "incident.updated",
    "agent.trace",
    "approval.requested",
    "action.executed",
    "verification.update",  # Phase 6: verification object, partial while `pending`
)
# Ticks are coalesced, so the queue mostly buffers bursts of anomaly/incident events.
CLIENT_QUEUE_SIZE: Final = 64
WS_POLICY_VIOLATION: Final = 1008  # close code for a missing/invalid token

router = APIRouter(tags=["ws"])


def metrics_tick(state: AppState, ts: datetime) -> dict[str, Any]:
    """The `metrics.tick` message: services items + graph edges, JSON-ready."""
    graph = build_graph(state.catalog, state.store)
    return {
        "type": METRICS_TICK,
        "ts": iso_z(ts),
        "data": {
            "services": [item.model_dump(mode="json") for item in build_service_items(state)],
            "graph": {"edges": [edge.model_dump(mode="json") for edge in graph.edges]},
        },
    }


def _latest_data_ts(state: AppState) -> datetime | None:
    snaps = state.store.latest_all().values()
    return max((s.ts for s in snaps), default=None)


async def _send_tick(websocket: WebSocket, state: AppState, ts: datetime) -> bool:
    """Send one metrics.tick; False when the client is gone or the message cannot be built."""
    try:
        await websocket.send_json(metrics_tick(state, ts))
    except (WebSocketDisconnect, RuntimeError, OSError):
        return False  # client went away mid-send
    except Exception:
        log.exception("failed to build or send metrics.tick")
        return False
    return True


def event_message(event: Event) -> str | None:
    """A forwarded bus event as JSON text; None (logged) when its data is not JSON-serializable."""
    try:
        return json.dumps(
            {"type": event.type, "ts": iso_z(event.ts), "data": dict(event.data)},
            allow_nan=False,
        )
    except (TypeError, ValueError):
        log.exception("dropping %s: data is not JSON-serializable", event.type)
        return None


async def _send_event(websocket: WebSocket, event: Event) -> bool:
    """Forward one event; False when the client is gone. Unserializable events are skipped."""
    text = event_message(event)
    if text is None:
        return True
    try:
        await websocket.send_text(text)
    except (WebSocketDisconnect, RuntimeError, OSError):
        return False
    return True


def _drain(sub: Subscription, first: Event) -> list[Event]:
    batch = [first]
    while not sub.queue.empty():
        batch.append(sub.queue.get_nowait())
    return batch


async def _forward(websocket: WebSocket, state: AppState, sub: Subscription) -> None:
    """Events in order; all ticks queued at the same time collapse into one (the newest)."""
    while True:
        last_tick: Event | None = None
        for event in _drain(sub, await sub.get()):
            if event.type == TELEMETRY_TICK:
                last_tick = event
            elif not await _send_event(websocket, event):
                return
        if last_tick is not None and not await _send_tick(websocket, state, last_tick.ts):
            return


async def _wait_for_disconnect(websocket: WebSocket) -> None:
    """Server -> client only: drain (and ignore) anything the client sends until it disconnects."""
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return


@router.websocket("/ws")
async def ws_endpoint(
    websocket: WebSocket, state: Annotated[AppState, Depends(get_ws_state)]
) -> None:
    # The JWT comes as `?token=` (browsers cannot set headers on WebSockets). Checked before
    # subscribing or accepting: an invalid token is refused with 1008 (policy violation) and never
    # sees a message. With auth disabled (D-045) `ws_user` returns the admin user.
    if ws_user(websocket) is None:
        with contextlib.suppress(RuntimeError, OSError):
            await websocket.close(code=WS_POLICY_VIOLATION)
        return
    # Subscribe before accepting, so no event published right after the handshake is missed.
    sub = state.bus.subscribe(TELEMETRY_TICK, *FORWARDED_EVENTS, maxsize=CLIENT_QUEUE_SIZE)
    tasks: list[asyncio.Task[None]] = []
    try:
        await websocket.accept()
        data_ts = _latest_data_ts(state)
        if data_ts is not None and not await _send_tick(websocket, state, data_ts):
            return
        tasks = [
            asyncio.create_task(_forward(websocket, state, sub)),
            asyncio.create_task(_wait_for_disconnect(websocket)),
        ]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        sub.close()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if (
            websocket.client_state == WebSocketState.CONNECTED
            and websocket.application_state == WebSocketState.CONNECTED
        ):
            with contextlib.suppress(RuntimeError, OSError):
                await websocket.close()
