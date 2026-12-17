#!/bin/sh
set -e
rm -f "$PGDATA/postmaster.pid"   # left behind if the container was killed
pg_ctl start -w -t 120
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-10000}"
