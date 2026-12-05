"""WebSocket /ws: server -> client push of live state (contract in docs/API.md).

Phase 2 sends `metrics.tick` after every internal `telemetry.tick`. Each connection owns a bounded
bus subscription: the bus drops a slow client's oldest ticks, never blocks the publisher or other
clients.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from sentinel_brain.api.services import build_service_items
from sentinel_brain.api.state import AppState, get_ws_state, iso_z
from sentinel_brain.bus import Subscription
from sentinel_brain.correlation.graph import build_graph

log = logging.getLogger(__name__)

TELEMETRY_TICK: Final = "telemetry.tick"
METRICS_TICK: Final = "metrics.tick"
# Ticks come every 5 s; a client more than a few behind only needs the newest state.
CLIENT_QUEUE_SIZE: Final = 4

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


async def _forward_ticks(websocket: WebSocket, state: AppState, sub: Subscription) -> None:
    while True:
        event = await sub.get()
        if not await _send_tick(websocket, state, event.ts):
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
    # Connections are accepted without credentials for now; Phase 5 (decision D-010) validates the
    # JWT passed as the `token` query parameter here and closes with 1008 when it is invalid.
    await websocket.accept()
    sub = state.bus.subscribe(TELEMETRY_TICK, maxsize=CLIENT_QUEUE_SIZE)
    tasks: list[asyncio.Task[None]] = []
    try:
        data_ts = _latest_data_ts(state)
        if data_ts is not None and not await _send_tick(websocket, state, data_ts):
            return
        tasks = [
            asyncio.create_task(_forward_ticks(websocket, state, sub)),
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
