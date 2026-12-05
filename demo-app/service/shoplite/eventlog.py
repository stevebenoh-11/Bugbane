"""Structured JSON logs.

Fields: ts, level, service, version, trace_id, msg, route, status, latency_ms, target.

Every line also increments `log_messages_total{level}`: log volume is a signal Sentinel can watch.
"""

import json
import logging
from datetime import UTC, datetime
from typing import Any

from prometheus_client import Counter

LOGGER_NAME = "shoplite"
EXTRA_FIELDS = ("trace_id", "route", "method", "status", "latency_ms", "target")


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str, version: str) -> None:
        super().__init__()
        self._service = service
        self._version = version

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, UTC)
        payload: dict[str, Any] = {
            "ts": timestamp.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "service": self._service,
            "version": self._version,
            "msg": record.getMessage(),
        }
        for field in EXTRA_FIELDS:
            value = record.__dict__.get(field)
            if value is not None:
                payload[field] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(service: str, version: str, level: str = "INFO") -> None:
    """Send every log line (ours and uvicorn's) to stdout as one JSON object per line."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter(service, version))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers = []
        uvicorn_logger.propagate = True
    logging.getLogger("uvicorn.access").disabled = True  # requests are logged by our middleware


class EventLog:
    """Thin wrapper: log with structured fields and count the line."""

    def __init__(self, counter: Counter, logger: logging.Logger | None = None) -> None:
        self._counter = counter
        self._logger = logger or logging.getLogger(LOGGER_NAME)

    def info(self, msg: str, **fields: object) -> None:
        self._emit(logging.INFO, msg, fields)

    def warning(self, msg: str, **fields: object) -> None:
        self._emit(logging.WARNING, msg, fields)

    def error(self, msg: str, **fields: object) -> None:
        self._emit(logging.ERROR, msg, fields)

    def emit(self, level: int, msg: str, **fields: object) -> None:
        self._emit(level, msg, fields)

    def _emit(self, level: int, msg: str, fields: dict[str, object]) -> None:
        self._counter.labels(logging.getLevelName(level)).inc()
        self._logger.log(level, msg, extra=fields)
