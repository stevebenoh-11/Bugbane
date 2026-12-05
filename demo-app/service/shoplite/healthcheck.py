"""Docker HEALTHCHECK: `python -m shoplite.healthcheck` exits 0 when /health answers 200."""

import os
import sys
import urllib.request

from shoplite.settings import SERVICE_PORTS

TIMEOUT_S = 3


def main() -> int:
    port = SERVICE_PORTS[os.environ["SERVICE_NAME"]]
    url = f"http://127.0.0.1:{port}/health"
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT_S) as response:
            return 0 if response.status == 200 else 1
    except OSError:
        return 1


if __name__ == "__main__":
    sys.exit(main())
