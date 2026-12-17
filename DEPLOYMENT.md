# Deployment

## Full stack with Docker Compose (WSL Ubuntu or Linux)

```bash
cd ~/DATAGUARD            # or /mnt/c/Users/<you>/DATAGUARD
cp .env.example .env      # then change POSTGRES_PASSWORD and GRAFANA_ADMIN_PASSWORD
docker compose up -d --build --wait
```

| Service | URL | Notes |
|---|---|---|
| frontend (nginx) | http://localhost:8080 | proxies `/api` to the API |
| api (FastAPI) | http://localhost:8000/api/v1/docs | single uvicorn process (metrics registry is per-process) |
| worker (Celery) | — | `--pool=solo`, embedded beat for cleanup; metrics on :9100. Scale with `--scale worker=3` |
| migrate | — | one-shot `alembic upgrade head`; api and worker wait for it |
| postgres | localhost:5434 | volume `pgdata` |
| redis | localhost:6381 | broker / result backend only (no dataset bytes) |
| prometheus | http://localhost:9090 | scrapes api `/api/v1/metrics` and every worker via DNS discovery |
| grafana | http://localhost:3000 | dashboard "DATAGUARD — Processing & Quality" is provisioned automatically |

The host ports 5434 and 6381 avoid clashing with a local PostgreSQL or Redis. Change them in `.env`.
Uploaded files and artifacts live in the shared `appdata` volume (`/data`) that api and worker both mount.

Useful commands:
```bash
docker compose ps
docker compose logs -f api worker
docker compose exec api alembic current
docker compose down          # keep volumes
docker compose down -v       # also delete data
```

## Automatic restart

Every long-running service has `restart: unless-stopped`: Docker restarts it after a crash and when Docker itself starts.
Containers you stop yourself (`docker compose stop` or `down`) stay stopped until you run `docker compose up -d`.

**Linux:** enable Docker at boot with `sudo systemctl enable docker`.

**Windows + WSL2:** Windows does not start WSL by itself and shuts it down when idle. This script adds a shortcut to your
Startup folder that starts WSL at sign-in and keeps it running (no administrator rights needed):
```powershell
powershell -ExecutionPolicy Bypass -File scripts\windows\autostart.ps1 -Distro Ubuntu    # your name from: wsl -l
powershell -ExecutionPolicy Bypass -File scripts\windows\autostart.ps1 -Remove           # undo
```
Keeping WSL running also keeps its memory in use.

## Local development (no containers for the app)

```bash
# infrastructure only
docker compose up -d --wait postgres redis

# backend
cd backend
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload            # TASK_EXECUTION_MODE=inline by default (no worker needed)
# optional: real background workers
TASK_EXECUTION_MODE=celery uv run celery -A app.workers.celery_app worker --pool=solo -l INFO
TASK_EXECUTION_MODE=celery uv run uvicorn app.main:app

# frontend
cd ../frontend
npm ci
npm run dev                                     # http://localhost:5173, proxies /api to :8000
```

## Security notes
* Secrets come only from the environment (`.env` is git-ignored). Defaults in `docker-compose.yml` are for local
  development only.
* CORS allows only `CORS_ORIGINS`. The API never returns stack traces.
* Uploads are size-limited while streaming, type-checked by content, stored under random names and never executed.
  All file access goes through `safe_join` / `ensure_within`.
* Containers run as a non-root user (uid 10001).

## Common errors

| Symptom | Fix |
|---|---|
| `Bind for 0.0.0.0:5434 failed: port is already allocated` | set `POSTGRES_HOST_PORT` in `.env` |
| API health 503 `redis: unavailable` | Redis not running, or wrong `REDIS_URL` in celery mode |
| jobs stay `PENDING` in celery mode | no worker running: `docker compose logs worker` |
| upload returns 413 | raise `MAX_UPLOAD_BYTES` (and `client_max_body_size` in `frontend/nginx.conf`) |
