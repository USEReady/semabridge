# SemaBridge demo image: React UI (built here) served by nginx, API by uvicorn.
# Build from the repo root:  docker build -t semabridge-demo .

# --- 1. build the UI ----------------------------------------------------------------------------
FROM node:20-bookworm-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# --- 2. runtime: Python API + nginx -------------------------------------------------------------
FROM python:3.11-slim-bookworm
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src \
    HOME=/data \
    SEMABRIDGE_DATA_DIR=/data

RUN apt-get update \
    && apt-get install -y --no-install-recommends nginx \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 app && useradd --uid 1000 --gid app --home-dir /data app \
    && mkdir -p /data /app

WORKDIR /app
# Dependencies first (cached layer), then the code.
COPY pyproject.toml requirements.txt README.md ./
COPY src/ ./src/
# psycopg (v3): the app's Postgres driver, missing from pyproject's dependency list.
RUN pip install . "psycopg[binary]>=3.1" && pip uninstall -y semabridge
COPY Config/ ./Config/
COPY prompts/ ./prompts/
# Saved advisor assessments shipped with the branch: copied into /data on first start.
COPY .semabridge_runtime/advisor_assessments.json ./seed/advisor_assessments.json
COPY --from=ui /ui/dist /usr/share/semabridge-ui
COPY deploy/demo/nginx.conf /etc/nginx/semabridge.conf
COPY deploy/demo/start.sh /usr/local/bin/semabridge-start
RUN chmod 0755 /usr/local/bin/semabridge-start \
    && chown -R app:app /app /data /usr/share/semabridge-ui

USER app
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4).status == 200 else 1)"
CMD ["semabridge-start"]
