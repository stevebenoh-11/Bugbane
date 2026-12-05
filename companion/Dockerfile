# Sentinel companion (Flutter web): build with the pinned Flutter image, serve with unprivileged
# nginx (non-root, port 8080), like the dashboard. Renderer and fonts are bundled, no CDN.
# The app lives under /companion/ both here and in the cloud, where Caddy routes
# https://<domain>/companion/ to this container and everything else to the dashboard (D-088).
ARG FLUTTER_IMAGE=ghcr.io/cirruslabs/flutter:3.44.0@sha256:46691e311715845de03a3ba4753a475476936805b29431b1f00f1816981033f8
FROM ${FLUTTER_IMAGE} AS build
WORKDIR /app
ENV FLUTTER_SUPPRESS_ANALYTICS=true CI=true
COPY pubspec.yaml pubspec.lock ./
RUN flutter --disable-analytics >/dev/null 2>&1; flutter pub get --enforce-lockfile
COPY . .
RUN flutter build web --release --no-web-resources-cdn --base-href /companion/

FROM nginxinc/nginx-unprivileged:stable-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/build/web /usr/share/nginx/html/companion
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --retries=3 CMD wget -q -O /dev/null http://127.0.0.1:8080/companion/ || exit 1
