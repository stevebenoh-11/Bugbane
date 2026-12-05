#!/usr/bin/env python3
"""Run the dashboard's Playwright tests in the official Playwright image (D-056).

Usage: python scripts/run_e2e.py [playwright args...]   (e.g. `e2e/smoke.spec.ts`, `-g smoke`)

- Target: SENTINEL_UI_URL (default http://127.0.0.1:3000, the compose dashboard) and, for
  e2e/companion.spec.ts, SENTINEL_COMPANION_URL (default http://127.0.0.1:3001); the container
  uses the host network, so 127.0.0.1 is the WSL host.
- Credentials: the admin account from the environment or `.env` via scripts/_auth.py. They are
  handed to the container by name only (`-e NAME`), so they never appear in a command line or log.
- The image tag follows the installed @playwright/test version, so browser and library match.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _auth

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "dashboard"


def playwright_version() -> str:
    pkg = DASHBOARD / "node_modules" / "@playwright" / "test" / "package.json"
    if not pkg.exists():
        sys.exit("dashboard/node_modules missing: run `npm ci` in dashboard/ first")
    return str(json.loads(pkg.read_text())["version"])


def main(argv: list[str]) -> int:
    env = dict(os.environ)
    env.setdefault("SENTINEL_UI_URL", "http://127.0.0.1:3000")
    creds = _auth.credentials()
    if creds is not None:
        env["SENTINEL_E2E_USER"], env["SENTINEL_E2E_PASSWORD"] = creds
    image = f"mcr.microsoft.com/playwright:v{playwright_version()}-noble"
    passed = [
        "SENTINEL_UI_URL",
        "SENTINEL_COMPANION_URL",
        "SENTINEL_E2E_USER",
        "SENTINEL_E2E_PASSWORD",
        "SENTINEL_E2E_S1",
        "CI",
    ]
    cmd = ["docker", "run", "--rm", "--network", "host", "--ipc", "host", "--init"]
    cmd += ["--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp"]
    for name in passed:
        if env.get(name):
            cmd += ["-e", name]
    cmd += ["-v", f"{DASHBOARD}:/work", "-w", "/work", image, "npx", "playwright", "test", *argv]
    print(f"playwright {image} -> {env['SENTINEL_UI_URL']}", flush=True)
    return subprocess.run(cmd, env=env, check=False).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
