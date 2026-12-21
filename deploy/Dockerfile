# syntax=docker/dockerfile:1
# Cyber range platform image (task T58). Build from the repository root:
#   docker build -f deploy/Dockerfile -t cyberrange:local .
# Stage 1 builds the Vue single-page application, stage 2 is the Python runtime.

FROM node:20.18-alpine3.20 AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
# vite.config.ts writes the bundle to ../src/cyberrange/web/static
RUN mkdir -p /build/src/cyberrange/web && npx vite build

FROM python:3.12-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp \
    CYBERRANGE_STORAGE=sqlite \
    CYBERRANGE_DATA_DIR=/var/lib/cyberrange \
    CYBERRANGE_KNOWLEDGE_DIR=/var/lib/cyberrange-knowledge

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src/ ./src/
COPY --from=frontend /build/src/cyberrange/web/static/ ./src/cyberrange/web/static/
COPY deploy/entrypoint.py /app/entrypoint.py
# Editable install keeps the code (and the built static bundle) at /app/src, read-only at runtime.
RUN pip install -e . \
    && groupadd --gid 10001 cyberrange \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /tmp --shell /usr/sbin/nologin cyberrange \
    && mkdir -p /var/lib/cyberrange/iac-state /var/lib/cyberrange-knowledge \
    && chown -R 10001:10001 /var/lib/cyberrange /var/lib/cyberrange-knowledge

# Declared writable locations: database files, knowledge blob store, IaC engine state.
VOLUME ["/var/lib/cyberrange", "/var/lib/cyberrange-knowledge", "/var/lib/cyberrange/iac-state"]

USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=5 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=2)"]
ENTRYPOINT ["python", "/app/entrypoint.py"]
