#!/usr/bin/env bash
# Run the Flutter tool for companion/ in the pinned Flutter image (no local SDK needed, like
# scripts/run_e2e.py does for Playwright). Usage: scripts/flutter.sh <flutter args...>
#   scripts/flutter.sh pub get | analyze | test | build web --release --no-web-resources-cdn
# Packages are cached in the `sentinel-pub-cache` volume; files written into companion/ are handed
# back to the calling user.
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE="${FLUTTER_IMAGE:-ghcr.io/cirruslabs/flutter:3.44.0@sha256:46691e311715845de03a3ba4753a475476936805b29431b1f00f1816981033f8}"
uid="$(id -u)"
gid="$(id -g)"
exec docker run --rm \
  -v "$PWD/companion:/app" -w /app \
  -v sentinel-pub-cache:/pub-cache -e PUB_CACHE=/pub-cache \
  -e FLUTTER_SUPPRESS_ANALYTICS=true -e CI=true \
  "$IMAGE" \
  bash -c 'flutter --disable-analytics >/dev/null 2>&1 || true
flutter "$@"; status=$?
chown -R '"$uid:$gid"' /app 2>/dev/null || true
exit $status' flutter "$@"
