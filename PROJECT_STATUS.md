# Project Status

**Current phase:** 11 complete. Final audit done on 2026-11-29.

## Final results

| Metric | Target | Actual | Status | Evidence |
|---|---|---|---|---|
| Records processed | 100K+ | 100,000 per format, end to end into PostgreSQL (CSV, JSON, NDJSON, Parquet) | PASS | `test_100k_records_end_to_end_persisted`, BENCHMARKS.md |
| Validation rules | 15+ | 21 implemented and tested (all 20 specified + CROSS_FIELD_COMPARISON) | PASS | `app/validation/registry.py`, `tests/unit/test_rules_*.py` |
| Throughput | 10K+/s | validation median 72,189 (CSV) · 77,647 (Parquet) · 37,681 (JSON) · 36,131 (NDJSON); slowest single run 29,712 | PASS | `benchmarks/results/latest.json` |
| Backend coverage | 80%+ | 96.19% (CI gate `--cov-fail-under=80`) | PASS | `pytest --cov=app` |
| Precision / recall | measure | precision 0.9945 (1.0 excluding the documented RFC 6531 limitation), recall 1.0; FP 91, FN 0 | measured | BENCHMARKS.md |
| Peak memory | measure | 300–362 MiB RSS for 100K records, 21 rules | measured | BENCHMARKS.md |
| End-to-end time | measure | 4.7 s (CSV) … 7.1 s (NDJSON) median, upload → profile → validate → persist | measured | BENCHMARKS.md |

## Completed features
- **Ingestion:** CSV, JSON, NDJSON and Parquet ingestion with content sniffing and safe storage.
- **Profiling:** streaming profiling with exactness flags.
- **Rules and scoring:** 21 rules; an explainable 5-dimension score with configurable weights.
- **Engine:** chunked execution with a column-projected pre-scan and cross-chunk uniqueness, giving identical
  results for any chunk size and any format.
- **Issues and reports:** invalid-record exploration (filters, search, pagination), complete CSV/JSON exports,
  quality report and recommendations.
- **Schema:** baselines and drift (incl. rename candidates).
- **Cleaning:** six operations, non-destructive.
- **Background processing:** Celery + Redis jobs with progress, cancellation, timeout, retries, idempotent
  redelivery and persisted lifecycle logs.
- **API:** the specified endpoints plus records, history, export and job logs.
- **Frontend:** React frontend, 9 pages, all on the live API.
- **Observability:** Prometheus metrics (API + worker), provisioned Grafana dashboard.
- **Delivery:** Docker Compose stack with health checks; GitHub Actions CI; documentation set.

## Tests executed (latest run)

| Suite | Result |
|---|---|
| Backend: pytest (unit + integration + correctness + 100K scale) | **183 passed**, 0 failed |
| Backend: ruff lint + format check | clean |
| Frontend: `tsc --noEmit`, Vitest | clean, **10 passed** |
| Frontend: browser tests (Playwright, real Chrome) | **4 passed**: upload-to-issues journey, file rejection, schema drift, all pages without browser errors |
| Concurrent jobs | 6 simultaneous 100K jobs with 1, 2 and 3 workers: all correct, first attempt (BENCHMARKS.md) |
| Load (Locust) | 20 users, 744 requests, 0 failures, p95 89 ms |
| Frontend: production build | OK (largest chunk 449 kB, Recharts) |
| GitHub Actions (github.com/Anish2804/DATAGUARD) | backend-lint, backend-tests (183 tests on Linux + PostgreSQL service, 80% gate), frontend, docker (build + stack health): **all passing** |
| Docker Compose | all 8 services healthy; upload → Celery profiling → Celery validation → report verified through nginx; Prometheus targets `dataguard-api` and `dataguard-worker` up with real values; Grafana dashboard provisioned |

## Deployment
Deployed locally with Docker Compose (WSL2): UI http://localhost:8080, API http://localhost:8000/api/v1/docs,
Grafana http://localhost:3000, Prometheus http://localhost:9090. The full 100K dataset was run through the
deployed Celery worker: 100,000 records, 13,535 invalid (matches the ground truth), score 94.95. Engine throughput
was 41,018 rec/s and the job took 4.6 s (a single observation inside a Linux container, not a benchmark).

## Defects found and fixed during the final audit
- The first CI run on Linux exposed a platform difference in `safe_join` (a backslash is not a separator on Linux).
  Backslashes and NUL bytes are now rejected on every OS.
- nginx cached the API container's IP at startup and returned 502 after the API was recreated. It now
  re-resolves through Docker DNS (`resolver 127.0.0.11`).

- A pretty-printed JSON config file was accepted as NDJSON and marked READY with 2 junk records. Multi-line single
  objects are now rejected at upload, and any file with more malformed than valid rows ends as FAILED.
- The Performance Center showed no benchmark in Docker because the image left out the results file. Found by looking at
  the browser-test screenshots; `latest.json` is now included and the browser test checks for it.

## Public demo
https://dataguard-beryl.vercel.app (Vercel container + Neon PostgreSQL): per-visitor isolation, read-only samples and usage limits.
CI runs the browser tests against two copies behind a proxy (DEPLOYMENT.md). The first version kept its database inside the
container, and uploads disappeared because Vercel runs several copies; state now lives only in PostgreSQL.

## Known defects and limitations
- The `EMAIL_FORMAT` rule rejects internationalised (RFC 6531) addresses (documented and measured). `PHONE_FORMAT`
  has no per-country numbering plans.
- The API process exposes `dataguard_quality_score = 0` (gauge default; only workers set it). The Grafana panel uses
  `max()`, so it shows correctly.
- The chunk-size throughput comparison was too noisy on this laptop to rank chunk sizes (BENCHMARKS.md).
- Profiling is the slowest pipeline stage (≈ 2.5 s per 100K CSV records).
- The project was built and measured on Windows + WSL2 Docker. Linux-native numbers may differ.

## Next actions
1. Speed up profiling (skip pattern analysis on identifier-like columns, cache date parsing).
2. Optional: an IDN-aware email mode; libphonenumber-based phone validation.
