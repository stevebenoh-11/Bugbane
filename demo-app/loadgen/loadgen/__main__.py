"""Container entry point: `python -m loadgen`."""

import logging
import os
import random

import httpx
import uvicorn

from loadgen.api import create_app
from loadgen.profiles import PROFILES
from loadgen.runner import MAX_IN_FLIGHT, LoadRunner

ALL_INTERFACES = "0.0.0.0"  # noqa: S104 - container-internal; not published by compose
REQUEST_TIMEOUT_S = 10.0


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    profile = os.environ.get("LOAD_PROFILE", "baseline")
    if profile not in PROFILES:
        raise SystemExit(f"LOAD_PROFILE must be one of {PROFILES}, got {profile!r}")
    client = httpx.AsyncClient(
        base_url=os.environ.get("GATEWAY_URL", "http://gateway:8080"),
        timeout=REQUEST_TIMEOUT_S,
        limits=httpx.Limits(max_connections=MAX_IN_FLIGHT),
    )
    runner = LoadRunner(client, random.Random())
    runner.set_profile(profile)
    uvicorn.run(
        create_app(runner, client),
        host=ALL_INTERFACES,
        port=int(os.environ.get("LOADGEN_PORT", "8090")),
        access_log=False,
    )


if __name__ == "__main__":
    main()
