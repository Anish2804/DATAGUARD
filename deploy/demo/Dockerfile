# Public demo for Vercel (see DEPLOYMENT.md, "Public demo"): the API also serves the built frontend.
# Instances keep nothing: data and files live in PostgreSQL (DATABASE_URL). Build context: repository root.
FROM node:24-alpine AS web
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.12.19 AS uv

FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" MALLOC_ARENA_MAX=2 \
    TASK_EXECUTION_MODE=inline ENVIRONMENT=production DATA_DIR=/data FRONTEND_DIR=/web \
    PUBLIC_DEMO=true STATELESS_INSTANCES=true MAX_RECORD_COUNT=100000 MAX_ISSUES_PER_RULE=1000
# Vercel refuses request bodies over 4.5 MB.
ENV MAX_UPLOAD_BYTES=4300000
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/alembic.ini ./
COPY backend/alembic ./alembic
COPY backend/benchmarks ./benchmarks
COPY backend/app ./app
COPY data/samples /samples
COPY --from=web /src/dist /web
# Precompiled bytecode keeps cold starts short.
RUN python -m compileall -q app benchmarks alembic \
    && useradd --system --uid 10001 --home /app dataguard && mkdir /data && chown dataguard /data
USER dataguard
EXPOSE 10000
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000}"]
