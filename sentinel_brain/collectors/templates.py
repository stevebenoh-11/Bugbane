"""Log template mining with Drain3: one miner per service, configured in code (no drain3.ini)."""

from __future__ import annotations

import logging
from typing import Any, Final

from drain3 import TemplateMiner  # type: ignore[import-untyped]
from drain3.masking import MaskingInstruction  # type: ignore[import-untyped]
from drain3.template_miner_config import TemplateMinerConfig  # type: ignore[import-untyped]

from sentinel_brain.collectors.model import LogRecord, LogTemplateHit

log = logging.getLogger(__name__)

MAX_MESSAGE_CHARS: Final = 2000
MAX_EXAMPLE_CHARS: Final = 500

# Order matters: the most specific patterns first, plain numbers last.
MASKS: Final[tuple[tuple[str, str], ...]] = (
    (r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?(?![\w.])", "IP"),
    (
        r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b",
        "UUID",
    ),
    (r"\b(?:0x)?[0-9a-fA-F]{8,}\b", "HEX"),
    (r"(?<![\w.])\d+(?:\.\d+)?\s?(?:ns|us|µs|ms|s|m|h)\b", "DURATION"),
    (r"(?<![\w.])[-+]?\d+(?:\.\d+)?(?!\w|\.\d)", "NUM"),
)


def _config(sim_th: float, depth: int, max_clusters: int) -> Any:
    config = TemplateMinerConfig()  # built directly: never reads (or complains about) an .ini
    config.profiling_enabled = False
    config.drain_sim_th = sim_th
    config.drain_depth = depth
    config.drain_max_clusters = max_clusters
    config.parametrize_numeric_tokens = True
    config.mask_prefix = "<"
    config.mask_suffix = ">"
    config.masking_instructions = [MaskingInstruction(p, name) for p, name in MASKS]
    return config


class LogTemplateMiner:
    def __init__(self, *, sim_th: float = 0.4, depth: int = 4, max_clusters: int = 1000) -> None:
        self._params = (sim_th, depth, max_clusters)
        self._miners: dict[str, Any] = {}
        self._counts: dict[tuple[str, int], int] = {}

    def _miner(self, service: str) -> Any:
        miner = self._miners.get(service)
        if miner is None:
            miner = self._miners[service] = TemplateMiner(config=_config(*self._params))
        return miner

    def add(self, record: LogRecord) -> LogTemplateHit:
        msg = record.msg[:MAX_MESSAGE_CHARS]
        result = self._miner(record.service).add_log_message(msg)
        template_id = int(result["cluster_id"])
        key = (record.service, template_id)
        count = self._counts.get(key, 0) + 1
        self._counts[key] = count
        return LogTemplateHit(
            ts=record.ts,
            service=record.service,
            template_id=template_id,
            template=str(result["template_mined"]),
            level=record.level,
            is_new=count == 1,
            count=count,
            example=msg[:MAX_EXAMPLE_CHARS],
        )

    def template_count(self, service: str) -> int:
        return sum(1 for svc, _ in self._counts if svc == service)
