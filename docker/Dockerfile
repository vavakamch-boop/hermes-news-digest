FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# System deps:
# - libpq-dev: for asyncpg / future psycopg
# - curl: for healthchecks
# - tini: PID 1 signal forwarder
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        libpq-dev \
        curl \
        tini \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

# Copy the rest of the project.
COPY . .

# Persistent volumes for Telethon sessions and logs.
RUN mkdir -p /app/sessions /app/logs

ENV HERMES_CONFIG=/app/configs/config.yaml \
    TZ=Europe/Berlin

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "app.main", "worker"]
