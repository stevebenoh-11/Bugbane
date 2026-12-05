FROM python:3.12.16-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore

WORKDIR /app
COPY requirements.lock /tmp/requirements.lock
RUN pip install -r /tmp/requirements.lock

COPY . /app/sentinel_executor
# Non-root. Docker access comes only from the mounted docker.sock plus the socket's group
# (compose `group_add`). /data holds the idempotency ledger (named volume, D-007): created here
# and owned by the runtime user so a fresh volume inherits that ownership.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin sentinel \
    && mkdir -p /data \
    && chown sentinel:sentinel /data
USER sentinel
VOLUME ["/data"]

EXPOSE 8100
# --factory: settings are read at startup; a missing/placeholder EXECUTOR_SHARED_SECRET stops it.
CMD ["uvicorn", "--factory", "sentinel_executor.main:create_app", "--host", "0.0.0.0", "--port", "8100"]
