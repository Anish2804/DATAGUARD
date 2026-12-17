# DATAGUARD — Enterprise Data Quality and Validation Platform

DATAGUARD ingests CSV, JSON / NDJSON and Parquet datasets, profiles them, runs configurable validation rules in
streaming chunks, computes an explainable 0–100 quality score and produces reports, invalid-record exports, schema
drift reports and cleaned datasets. Every figure in this repository was measured with the scripts in
`backend/benchmarks/`.

## Measured results (100,000 records, 21 rules, i5-1135G7 laptop)

| Metric | Target | Actual | Status |
|---|---|---|---|
| Records processed | 100K+ | 100,000 per format, end to end into PostgreSQL | PASS |
| Validation rules | 15+ | 21 (each with positive / negative / edge tests) | PASS |
| Throughput (validation, median of 10 runs) | 10K+/s | CSV 72,189 · Parquet 77,647 · JSON 37,681 · NDJSON 36,131 rec/s | PASS |
| Backend coverage | 80%+ | 96.25% | PASS |
| Precision / recall (labelled data) | measure | 0.9945 / 1.0000 (91 FP, all from the documented RFC 6531 email limitation; 0 FN) | measured |

Method, per-run numbers, memory and limitations: `BENCHMARKS.md`.

## What's inside

| Area | Implementation |
|---|---|
| Ingestion | Content-based format detection; PyArrow streaming CSV (malformed rows captured with line numbers); incremental JSON-array and NDJSON parser (stdlib `raw_decode`, depth / size limits); batched Parquet with column projection and footer metadata |
| Profiling | One streaming pass: types, nulls, blanks, distinct counts, top values, numeric quantiles + IQR outliers + histograms, string lengths + patterns, date ranges + monthly distribution. Approximations are flagged |
| Validation | 21 rules in a registry (Pydantic config schemas, record / column / dataset scope), chunked engine with cross-chunk uniqueness state, a column-projected pre-scan for statistical rules, exact counts, capped issue storage plus complete artifact files |
| Scoring | Five dimensions (completeness, uniqueness, validity, consistency, schema compliance) with configurable weights. A record failing several rules is counted once |
| Jobs | Celery + Redis (only job ids cross Redis), PostgreSQL job state, progress, cancellation, timeouts, retries, idempotent redelivery, persisted lifecycle logs |
| Schema drift | Versioned baselines; added / removed / type / nullability changes; rename *candidates* with evidence (never auto-applied) |
| Cleaning | Dedup, fill nulls (constant / mean / median / mode), whitespace, type conversion, date standardisation, filter invalid rows. Output is a new CSV / Parquet / JSON artifact; the original is untouched |
| Frontend | React 19 + TypeScript + Vite + Tailwind 4 + Recharts: Overview, Dataset Library, Explorer, Profiling, Validation Studio, Quality Report, Issue Explorer, Schema Monitor, Performance Center. All on the real API |
| Observability | Prometheus metrics from the API and workers; a provisioned Grafana dashboard (throughput, duration, quality, rule failures, memory, job health) |
| Delivery | Docker Compose (postgres, redis, migrate, api, worker, frontend, prometheus, grafana), GitHub Actions (lint, tests + 80% coverage gate, frontend typecheck / tests / build, image build + stack health) |

## Quick start (WSL Ubuntu / Linux)

```bash
cp .env.example .env                       # set passwords
docker compose up -d --build --wait
# UI http://localhost:8080 · API docs http://localhost:8000/api/v1/docs · Grafana http://localhost:3000
curl -F file=@data/samples/customer_data_sample.csv http://localhost:8000/api/v1/datasets/upload
```

Local development without containers for the app: see `DEPLOYMENT.md`.

## Public demo

**https://dataguard-beryl.vercel.app** opens with sample data, including a validated 100,000-record dataset. Uploads are private
to your browser. It is a smaller version without Celery, Redis and Grafana: [`DEPLOYMENT.md`](DEPLOYMENT.md#public-demo-vercel).

## Reproduce the results

```bash
docker compose up -d --wait postgres
cd backend && uv sync && uv run alembic upgrade head
uv run python -m benchmarks.generate_dataset --rows 100000          # labelled customer_data.* + labels + manifest
uv run python -m benchmarks.benchmark_report --reps 10 --warmups 2  # throughput, timings, memory, precision/recall
uv run python -m benchmarks.benchmark_memory --format csv           # chunk-size and rule-set comparison
uv run pytest -q --cov=app                                          # 100K end-to-end tests + coverage
```

## Documentation

| File | Contents |
|---|---|
| `ARCHITECTURE.md` | components, data flow, resource limits, security, observability |
| `DESIGN_DECISIONS.md` | decisions D1–D14 with trade-offs |
| `VALIDATION_RULES.md` | every rule, null / skip semantics, limitations, the scoring formula |
| `DATA_PROFILING.md` | profile statistics, type inference, exact vs approximate |
| `DATABASE.md` | tables, constraints, idempotency, migrations |
| `API.md` | endpoints, errors, pagination, cleaning operations |
| `BENCHMARKS.md` | hardware, workload, method, per-run results, precision / recall, limitations |
| `TESTING.md` | test suites and how to run them |
| `DEPLOYMENT.md` | Compose stack, local development, common errors |
| `PROJECT_STATUS.md` | phase status, test results, known defects |

All data in this repository is synthetic. No real personal data is used.
