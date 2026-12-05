"""Change the traffic profile from inside the container (used by scripts/chaos.sh).

python -m loadgen.ctl surge 120
python -m loadgen.ctl baseline
python -m loadgen.ctl status
"""

import json
import os
import sys
import urllib.error
import urllib.request

from loadgen.profiles import PROFILES

TIMEOUT_S = 5


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in (*PROFILES, "status"):
        print(f"usage: python -m loadgen.ctl <{'|'.join(PROFILES)}|status> [duration_s]")
        return 2
    base = f"http://127.0.0.1:{os.environ.get('LOADGEN_PORT', '8090')}"
    if argv[1] == "status":
        request = urllib.request.Request(f"{base}/status")  # noqa: S310 - fixed localhost URL
    else:
        body: dict[str, object] = {"profile": argv[1]}
        if len(argv) > 2:
            body["duration_s"] = float(argv[2])
        request = urllib.request.Request(  # noqa: S310 - fixed localhost URL
            f"{base}/profile",
            data=json.dumps(body).encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310
            print(response.read().decode())
            return 0
    except (urllib.error.URLError, OSError) as exc:
        print(f"request failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
