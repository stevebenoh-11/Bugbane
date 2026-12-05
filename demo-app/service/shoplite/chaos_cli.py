"""Inject a fault into this container's own service.

Used by scripts/chaos.sh through `docker compose exec`:

python -m shoplite.chaos_cli memory-leak mb_per_s=0.5
python -m shoplite.chaos_cli status
"""

import os
import sys
import urllib.error
import urllib.parse
import urllib.request

from shoplite.settings import SERVICE_PORTS

FAULTS = (
    "memory-leak",
    "cpu-burn",
    "latency",
    "error-rate",
    "crash",
    "db-pool-exhaust",
    "log-inject",
    "reset",
    "status",
)
TIMEOUT_S = 10


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in FAULTS:
        print(f"usage: python -m shoplite.chaos_cli <{'|'.join(FAULTS)}> [key=value ...]")
        return 2
    fault = argv[1]
    params = dict(arg.split("=", 1) for arg in argv[2:])
    port = SERVICE_PORTS[os.environ["SERVICE_NAME"]]
    query = f"?{urllib.parse.urlencode(params)}" if params else ""
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/chaos/{fault}{query}",
        method="GET" if fault == "status" else "POST",
        headers={"X-Chaos-Token": os.environ.get("CHAOS_TOKEN", "")},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310
            print(response.read().decode())
            return 0
    except urllib.error.HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode()}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"request failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
