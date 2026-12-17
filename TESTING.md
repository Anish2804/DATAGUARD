# Testing

## Backend (pytest + pytest-cov, real PostgreSQL)

```bash
docker compose up -d --wait postgres          # tests create and migrate a separate `dataguard_test` database
cd backend
uv run pytest -q                               # everything, including the 100K-record end-to-end tests (~70 s)
uv run pytest -q -m "not slow"                 # skip the 100K tests (~30 s)
uv run pytest -q --cov=app --cov-report=term-missing --cov-fail-under=80
```

Override the database with `TEST_DATABASE_URL` (CI does this). Each session runs `alembic downgrade base` +
`upgrade head` (so the migration itself is tested) and truncates tables between tests. Jobs run inline.

| Suite | Files | What it proves |
|---|---|---|
| Rule unit tests | `tests/unit/test_rules_*.py` | every one of the 21 rules: positive, negative and edge cases, config validation, chunk-boundary behaviour |
| Ingestion | `tests/unit/test_ingestion.py` | content sniffing, encodings, quoting, malformed-row capture with line numbers, streaming JSON across buffer boundaries, depth limits, Parquet metadata / projection, path traversal, size limits |
| Profiler | `tests/unit/test_profiler_frames.py` | statistics vs NumPy, reservoir approximation flags, type inference rules, cross-dtype hashing |
| Engine & scoring | `tests/unit/test_engine_scoring.py` | invalid records counted once, results identical for chunk sizes 1…100, issue caps keep exact counts, cancel / timeout / progress, the score formula and weight renormalisation |
| Drift & cleaning | `tests/unit/test_drift_cleaning.py` | every drift kind, rename candidates are not applied, every cleaning operation, output writers, CSV-injection escaping |
| API integration | `tests/integration/test_api_datasets.py` | CSV / JSON / NDJSON / Parquet upload + auto-profiling, list / search / filter / history / delete, rejected uploads leave no files behind, error envelopes, CORS |
| Validation lifecycle | `tests/integration/test_api_validation.py` | job counts, issue filters / search / pagination, report + exports, cancellation (pending and running), **redelivery idempotency**, failure persistence, baselines + drift + SCHEMA_DRIFT rule, cleaning end to end, metrics endpoints, Celery dispatch sends only the job id, retention cleanup |
| Correctness | `tests/integration/test_correctness_and_scale.py` | labelled 20K dataset: recall = 1.0 and precision = 1.0 excluding documented limitations, for all 4 formats; identical results across formats |
| Scale (slow) | same file | **100,000 records** upload → profile → 21 rules → PostgreSQL for CSV, JSON and Parquet: exact record count, schema, invalid count = ground-truth union, per-rule counts = label counts, persisted issue count |

### Coverage
Measured with `--cov=app` over the whole `app` package. Nothing is excluded except the body of the Celery
`worker_process_init` signal handler (`pragma: no cover`). That handler only runs inside a real Celery worker
process (it starts the metrics HTTP server) and is exercised by the Docker stack instead.
Latest result: see `PROJECT_STATUS.md`.

### Correctness benchmark
```bash
cd backend
uv run python -m benchmarks.generate_dataset --rows 100000
uv run python -m benchmarks.correctness --format csv --out ../data/generated/correctness_csv.json
```

## Frontend (Vitest + Testing Library)
```bash
cd frontend
npm ci
npm run typecheck && npm test && npm run build
```
Tests cover the API client (query strings, error envelopes), formatting, the chart table view (accessibility), the
schema-driven rule form (anyOf / $ref resolution, typed inputs) and two pages rendered against real API response shapes.

**Windows note:** run Vitest from a path with an upper-case drive letter (`C:\Users\…`). From a shell whose
working directory is `c:\…` (some Git Bash setups), Vite resolves modules twice and Vitest fails with
"failed to find the current suite". WSL and CI are unaffected.

## Browser tests (Playwright)
`frontend/e2e/` drives the real application in Google Chrome: upload -> validate -> report -> issue filters, rejection
of a non-dataset file, schema drift, and every page rendering with no browser errors. CI runs it against the Compose stack.
```bash
cd frontend
npm run test:e2e                                        # against http://localhost:8080
E2E_BASE_URL=http://localhost:8180 npm run test:e2e     # against another stack
```
The tests delete the datasets they upload, but leave one schema baseline named `e2e-<timestamp>` and the job history. To
keep your own data clean, use a separate stack:
```bash
export POSTGRES_HOST_PORT=5534 REDIS_HOST_PORT=6481 API_PORT=8100 FRONTEND_PORT=8180
docker compose -p dataguard-test up -d --build --wait api worker frontend
docker compose -p dataguard-test down -v               # removes only the test stack and its data
```

## Load test (Locust)
`backend/benchmarks/locustfile.py` exercises the read APIs and validation job submission against a running stack:
```bash
cd backend
uv run locust -f benchmarks/locustfile.py --host http://localhost:8000 --headless -u 20 -r 5 -t 1m
```
