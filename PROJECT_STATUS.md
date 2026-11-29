# Project Status

**Current phase:** 11 complete. Final audit done on 2026-11-29.

## Final results

| Metric | Target | Actual | Status | Evidence |
|---|---|---|---|---|
| Records processed | 100K+ | 100,000 per format, end to end into PostgreSQL (CSV, JSON, NDJSON, Parquet) | PASS | `test_100k_records_end_to_end_persisted`, BENCHMARKS.md |
| Validation rules | 15+ | 21 implemented and tested (all 20 specified + CROSS_FIELD_COMPARISON) | PASS | `app/validation/registry.py`, `tests/unit/test_rules_*.py` |
| Throughput | 10K+/s | validation median 72,189 (CSV) · 77,647 (Parquet) · 37,681 (JSON) · 36,131 (NDJSON); slowest single run 29,712 | PASS | `benchmarks/results/latest.json` |
| Backend coverage | 80%+ | 97.09% (4,055 statements, CI gate `--cov-fail-under=80`) | PASS | `pytest --cov=app` |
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
| Backend: pytest (unit + integration + correctness + 100K scale) | **169 passed**, 0 failed (96 s) |
| Backend: ruff lint + format check | clean |
| Frontend: `tsc --noEmit`, Vitest | clean, **9 passed** |
| Frontend: production build | OK (largest chunk 449 kB, Recharts) |
| Docker Compose | all 8 services healthy; upload → Celery profiling → Celery validation → report verified through nginx; Prometheus targets `dataguard-api` and `dataguard-worker` up with real values; Grafana dashboard provisioned |

## Known defects and limitations
- The `EMAIL_FORMAT` rule rejects internationalised (RFC 6531) addresses (documented and measured). `PHONE_FORMAT`
  has no per-country numbering plans.
- The API process exposes `dataguard_quality_score = 0` (gauge default; only workers set it). The Grafana panel uses
  `max()`, so it shows correctly.
- The chunk-size throughput comparison was too noisy on this laptop to rank chunk sizes (BENCHMARKS.md).
- Profiling is the slowest pipeline stage (≈ 2.5 s per 100K CSV records).
- The frontend has not been tested in a browser by an automated UI test (Playwright etc.). Component tests run
  against real API response shapes, and the pages were exercised against the live API only through the backend
  integration tests and curl.
- GitHub Actions CI has been written but not yet run on GitHub at the time of this audit. The first push triggers it.
- The Locust load test exists but has not been run. Parallel-worker throughput has not been benchmarked.
- The project was built and measured on Windows + WSL2 Docker. Linux-native numbers may differ.

## Next actions
1. Check the first CI run on GitHub.
2. Add Playwright end-to-end UI tests.
3. Speed up profiling (skip pattern analysis on identifier-like columns, cache date parsing).
4. Optional: an IDN-aware email mode; libphonenumber-based phone validation.
