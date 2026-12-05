#!/usr/bin/env bash
# Build both ShopLite versions. v2 carries the "bad deploy" bug (S3, S8).
set -euo pipefail
cd "$(dirname "$0")/.."

docker build --quiet -t shoplite:v1 --build-arg VERSION=v1 --build-arg BUG_MODE=none demo-app >/dev/null
docker build --quiet -t shoplite:v2 --build-arg VERSION=v2 --build-arg BUG_MODE=slow_query_and_500s demo-app >/dev/null
echo "Built shoplite:v1 and shoplite:v2"
