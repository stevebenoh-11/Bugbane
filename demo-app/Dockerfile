# ShopLite image. Built twice by scripts/build_images.sh:
#   shoplite:v1  VERSION=v1 BUG_MODE=none                 (healthy)
#   shoplite:v2  VERSION=v2 BUG_MODE=slow_query_and_500s  (bad deploy: ~30% 500s + slow DB query)
FROM python:3.12.16-slim

ARG VERSION=v1
ARG BUG_MODE=none

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore \
    SERVICE_VERSION=${VERSION} \
    BUG_MODE=${BUG_MODE}

WORKDIR /app
COPY service/requirements.lock /tmp/requirements.lock
RUN pip install -r /tmp/requirements.lock

COPY service/shoplite /app/shoplite
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin shoplite
USER shoplite

LABEL org.opencontainers.image.title="shoplite" \
      org.opencontainers.image.version="${VERSION}"

# No EXPOSE: each role's port is declared in compose, so Prometheus' Docker discovery sees one port.
CMD ["python", "-m", "shoplite"]
