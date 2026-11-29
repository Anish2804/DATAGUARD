# DATAGUARD — Implementation Plan

Phases are executed in order. Each phase ends with tests run and `PROJECT_STATUS.md` updated.

| Phase | Scope | Exit criteria |
|---|---|---|
| 0 | Workspace inspection, architecture, plan, design decisions | Docs written, toolchain verified |
| 1 | Backend foundation: config, logging, error model, SQLAlchemy models, Alembic migration, health endpoint | `alembic upgrade head` on PostgreSQL, health test passes |
| 2 | Ingestion (CSV / JSON / NDJSON / Parquet), content sniffing, safe storage, dataset profiling | Reader + profiler unit tests, upload/profile API tests |
| 3 | Validation rule registry with 21 rules, config schemas, per-rule tests | Each rule: positive, negative, edge tests |
| 4 | Quality scoring model, reports (JSON + CSV issue exports), schema baselines + drift | Scoring unit tests, report API tests |
| 5 | Large-dataset processing: chunked engine, cross-chunk state, resource limits, timeouts | 100K-record end-to-end test, memory measurement |
| 6 | Celery + Redis jobs, idempotent persistence, progress, cancellation, cleaning jobs | Worker task tests, redelivery test |
| 7 | React + TypeScript + Vite + Tailwind + Recharts frontend (9 pages) on real APIs | `npm run build`, component tests |
| 8 | Test hardening, labelled correctness dataset, precision/recall | Coverage ≥ 80 %, correctness report |
| 9 | Benchmarks: CSV / JSON / Parquet, 10 reps + warm-up, chunk-size comparison, memory | `BENCHMARKS.md` from benchmark JSON |
| 10 | Prometheus metrics, Grafana dashboards, Docker Compose, GitHub Actions | `docker compose up` healthy, CI config valid |
| 11 | Documentation set and final audit with honest results table | All docs present, final report |

## Repository layout

```
DATAGUARD/
├── backend/
│   ├── app/
│   │   ├── api/v1/          FastAPI routers
│   │   ├── core/            config, logging, errors
│   │   ├── db/              SQLAlchemy models + session
│   │   ├── ingestion/       format detection, readers, storage
│   │   ├── profiling/       streaming column profiler
│   │   ├── validation/      rule registry, rules, engine, scoring
│   │   ├── schema_drift/    baseline diff
│   │   ├── cleaning/        cleaning operations
│   │   ├── services/        orchestration used by API + workers
│   │   ├── workers/         Celery app + tasks
│   │   └── observability/   Prometheus metrics, resource sampling
│   ├── alembic/             migrations
│   ├── benchmarks/          reproducible benchmark scripts + results
│   └── tests/               unit / integration / e2e / correctness
├── frontend/                React + TS + Vite
├── infra/                   prometheus, grafana provisioning
├── data/samples/            small synthetic demo datasets
└── docker-compose.yml
```
