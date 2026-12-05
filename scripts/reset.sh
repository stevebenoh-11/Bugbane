#!/usr/bin/env bash
# Return the whole stack to a clean state: containers, networks and every volume (Sentinel DB,
# shop DB, Prometheus). ShopLite comes back on v1 with no faults. Phase 10 calls this between runs.
set -euo pipefail
cd "$(dirname "$0")/.."

./scripts/init_env.sh
docker compose down --volumes --remove-orphans
./scripts/build_images.sh
docker compose up -d --build --wait
echo "Reset complete."
