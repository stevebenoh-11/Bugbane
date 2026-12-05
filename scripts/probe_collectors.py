"""Live probe of the streaming collectors (Docker events, log templates) in the brain container.

    docker compose exec -T sentinel-brain python - < scripts/probe_collectors.py

Runs the real DockerEventsCollector and LogCollector against the read-only socket proxy for
`PROBE_SECONDS` (default 25) and prints what they saw. Used for Phase 2 verification.
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime

import httpx

from sentinel_brain.collectors.docker_api import DockerClient
from sentinel_brain.collectors.docker_stats import DockerStatsCollector
from sentinel_brain.collectors.events import DockerEventsCollector
from sentinel_brain.collectors.logs import LogCollector
from sentinel_brain.collectors.model import DockerEvent, LogTemplateHit
from sentinel_brain.collectors.templates import LogTemplateMiner
from sentinel_brain.settings import BrainSettings


async def main() -> None:
    settings = BrainSettings.from_env()
    seconds = float(os.environ.get("PROBE_SECONDS", "25"))
    events: list[DockerEvent] = []
    hits: list[LogTemplateHit] = []
    async with httpx.AsyncClient(
        base_url=settings.docker_url, timeout=httpx.Timeout(10, read=None), trust_env=False
    ) as client:
        docker = DockerClient(client)
        ev = DockerEventsCollector(docker, events.append)
        logs = LogCollector(docker, LogTemplateMiner(), hits.append)
        poll = await DockerStatsCollector(docker).poll(datetime.now(UTC))
        await logs.sync(poll.containers)
        task = asyncio.create_task(ev.run())
        await asyncio.sleep(seconds)
        task.cancel()
        await logs.stop()
    print(f"containers followed: {sorted({c.service for c in poll.containers if c.running})}")
    print(f"events ({len(events)}):")
    for e in events:
        print(f"  {e.service:<10} {e.action:<26} exit={e.exit_code}")
    new = [h for h in hits if h.is_new]
    print(f"log lines mined: {len(hits)}, templates: {len(new)}")
    for h in new:
        if h.level in ("ERROR", "CRITICAL", "WARNING") or h.service in ("shop-db", "redis"):
            print(f"  [{h.service}] {h.level:<8} #{h.template_id} {h.template[:90]}")


if __name__ == "__main__":
    asyncio.run(main())
