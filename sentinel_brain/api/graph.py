"""GET /api/graph: the dependency graph (contract in docs/API.md)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from sentinel_brain.api.auth import require_viewer
from sentinel_brain.api.state import AppState, get_state
from sentinel_brain.correlation.graph import Graph, build_graph

router = APIRouter(prefix="/api", tags=["graph"], dependencies=[Depends(require_viewer)])


@router.get("/graph", response_model=Graph)
async def get_graph(state: Annotated[AppState, Depends(get_state)]) -> Graph:
    # blast_radius: highest-priority active incident, kept fresh by the Monitor agent (Phase 3).
    return build_graph(state.catalog, state.store, blast_radius=state.blast_radius)
