"""Container entry point: `python -m shoplite` (role from SERVICE_NAME)."""

import os

import uvicorn

from shoplite.app import create_app
from shoplite.eventlog import configure_logging
from shoplite.settings import Settings

ALL_INTERFACES = "0.0.0.0"  # noqa: S104 - container-internal; exposure is decided by compose


def main() -> None:
    settings = Settings.from_env()
    configure_logging(settings.service, settings.version, os.environ.get("LOG_LEVEL", "INFO"))
    uvicorn.run(
        create_app(settings),
        host=ALL_INTERFACES,
        port=settings.port,
        access_log=False,
        log_config=None,
    )


if __name__ == "__main__":
    main()
