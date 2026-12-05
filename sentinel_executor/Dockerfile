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
# Non-root for now. Phase 5 mounts docker.sock and grants only the socket's group.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin sentinel
USER sentinel

EXPOSE 8100
CMD ["uvicorn", "sentinel_executor.main:app", "--host", "0.0.0.0", "--port", "8100"]
