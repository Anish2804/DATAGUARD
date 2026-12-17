# Public demo: frontend, API and PostgreSQL in one small container (see DEPLOYMENT.md, "Public demo").
# The database is created, migrated and filled with samples at build time. Nothing is persisted: every restart
# returns to this clean state.
# Build from the repository root: docker build -f deploy/demo/Dockerfile -t dataguard-demo .
FROM node:24-alpine AS web
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.12.19 AS uv

FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-15 && rm -rf /var/lib/apt/lists/*
ENV PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:/usr/lib/postgresql/15/bin:$PATH" PGDATA=/pg \
    DATABASE_URL=postgresql+psycopg://dataguard@127.0.0.1:5432/dataguard \
    TASK_EXECUTION_MODE=inline ENVIRONMENT=production DATA_DIR=/data FRONTEND_DIR=/web PUBLIC_DEMO=true \
    MAX_UPLOAD_BYTES=12000000 MAX_RECORD_COUNT=100000 CHUNK_SIZE=25000 MAX_ISSUES_PER_RULE=1000 MALLOC_ARENA_MAX=2
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/alembic.ini ./
COPY backend/alembic ./alembic
COPY backend/benchmarks ./benchmarks
COPY backend/app ./app
COPY data/samples /samples
COPY deploy/demo/start.sh /start.sh
COPY --from=web /src/dist /web
# Precompiled bytecode: the free plan has 0.1 CPU, and the non-root user cannot cache it at runtime.
RUN python -m compileall -q app benchmarks
RUN useradd --system --uid 10001 --home /app dataguard && mkdir -p /pg /data \
    && chown dataguard /pg /data && chmod 700 /pg && chmod 755 /start.sh
USER dataguard
RUN initdb -U dataguard --auth=trust -E UTF8 --locale=C.UTF-8 >/dev/null \
    && printf '%s\n' "listen_addresses='127.0.0.1'" "unix_socket_directories='/tmp'" "max_connections=30" \
       "shared_buffers=24MB" "fsync=off" "full_page_writes=off" "synchronous_commit=off" >> "$PGDATA/postgresql.conf" \
    && pg_ctl start -w -o "-c logging_collector=off" >/dev/null \
    && createdb -h 127.0.0.1 -U dataguard dataguard \
    && alembic upgrade head && python -m app.demo_seed \
    && pg_ctl stop -w -m fast
EXPOSE 10000
CMD ["/start.sh"]
