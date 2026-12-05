#!/usr/bin/env bash
# Return the whole stack to a clean state: containers, networks and Sentinel's database volume.
# Phase 1+ extends this to redeploy ShopLite v1 and clear chaos; Phase 10 calls it between eval runs.
set -euo pipefail
cd "$(dirname "$0")/.."

docker compose down --volumes --remove-orphans
docker compose up -d --build --wait
echo "Reset complete."
