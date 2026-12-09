# SemaBridge Universal Image (API + Bundled React SPA + Queue Worker)
FROM node:20-bookworm-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim-bookworm AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 API_PORT=8002 SEMABRIDGE_DATA_DIR=/data \
    SEMABRIDGE_ENV=production
# Production: x-semabridge-* header impersonation stays off unless SEMABRIDGE_DEV_AUTH=1 is set explicitly.

RUN groupadd --system semabridge && useradd --system --gid semabridge --home-dir /data semabridge \
    && mkdir -p /data && chown semabridge:semabridge /data

WORKDIR /app
COPY pyproject.toml requirements.txt README.md ./
COPY src/ ./src/
COPY --from=ui /ui/dist ./src/semabridge/_ui
RUN pip install ".[postgres]"

COPY deploy/docker/entrypoint.sh /usr/local/bin/semabridge-entrypoint
RUN chmod 0755 /usr/local/bin/semabridge-entrypoint && chown -R semabridge:semabridge /app

USER semabridge
EXPOSE 8002
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8002/api/health/live', timeout=4).status == 200 else 1)"
ENTRYPOINT ["semabridge-entrypoint"]
CMD ["api"]
