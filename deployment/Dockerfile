# kb-service image (plan 13.5, D-038 item 4): Python + the built web app + the embedding model, downloaded at build
# so a container starts without network access. Build from the repository root:
#   docker build -f deployment/Dockerfile -t kb-service .

# ---- the web app
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---- the service
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git curl && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 kb
WORKDIR /app
COPY pyproject.toml README.md ./
COPY kb/ kb/
COPY config.yaml ./
RUN pip install --no-cache-dir ".[local-embed]"
COPY --from=web /web/dist web/dist
ENV FASTEMBED_CACHE_PATH=/models \
    KB_ROOT=/app
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5')" && chown -R kb /models

# Everything a deployment changes comes from the environment (KB__<SECTION>__<KEY>, plan 13.5).
ENV KB__SERVER__HOST=0.0.0.0 \
    KB__SERVER__PORT=8765 \
    KB__AUTH__MODE=token \
    KB_USERS_ROOT=/data/users \
    KB_BACKUPS_ROOT=/backups \
    KB_TOKENS_FILE=/data/tokens.json \
    KB__STORAGE__EXPORTS_ROOT=/data/exports \
    KB__STORAGE__IMPORTS_ROOT=/data/imports
RUN mkdir -p /data /backups && chown kb /data /backups
USER kb
VOLUME ["/data", "/backups"]
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD curl -fsS http://127.0.0.1:8765/ready || exit 1
# SIGTERM: requests in progress and a running sweep finish first (server.shutdown_seconds)
STOPSIGNAL SIGTERM
CMD ["kb", "serve"]
