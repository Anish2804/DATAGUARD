# DATAGUARD Architecture

## Components

```
 Browser (React SPA)
      │  REST /api/v1 (JSON, multipart upload)
      ▼
 FastAPI (uvicorn) ──── PostgreSQL  (datasets, profiles, jobs, rule results, issues, artifacts)
      │   │
      │   └── /api/v1/metrics  ◄── Prometheus ◄── Grafana
      │ job_id only
      ▼
 Redis (Celery broker / result backend)
      │
      ▼
 Celery worker ── reads files from DATA_DIR/storage, writes artifacts to DATA_DIR/artifacts
      └── :9100 metrics ◄── Prometheus
```

* **Only references cross Redis**: job ids and small configuration payloads, never dataset bytes.
* **PostgreSQL is the source of truth** for job state. Redis only coordinates.
* **Files** live under `DATA_DIR` in server-generated names (`<uuid>.<ext>`). Every path is resolved
  and checked to be inside its approved directory before it is opened.

## Data flow of a validation job

1. `POST /datasets/{id}/validate` validates every rule config against its Pydantic schema and
   creates a `validation_jobs` row (`PENDING`) plus one `validation_job_rules` row per rule.
2. Dispatch: `celery.send_task("validate", job_id)` or an inline background task.
3. The worker locks the job, sets `RUNNING` and builds a `ValidationPlan`.
4. **Pre-scan** (only if statistical rules are present): read only the needed columns and compute
   the global statistics.
5. **Main pass**: the reader yields DataFrame chunks restricted to the union of the columns the
   rules need. Every RECORD rule returns a boolean failure mask per chunk. The engine ORs the
   masks into a per-chunk "any failure" mask, so each record is counted at most once.
6. After the last chunk, COLUMN and DATASET rules finalize from their accumulated state.
7. The engine computes the quality score, then persists rule results, capped issues and artifacts
   (full invalid-record CSV + JSON report) in one transaction. The job becomes `COMPLETED`.
8. Progress (`processed_records`) is updated after every chunk. Cancellation and the timeout are
   checked between chunks.

## Module map

| Package | Responsibility |
|---|---|
| `app.core` | settings (env), structured JSON logging, error model |
| `app.db` | SQLAlchemy 2.x models, session factory |
| `app.ingestion` | content sniffing, safe storage, CSV/JSON/Parquet chunk readers |
| `app.profiling` | streaming per-column accumulators → profile JSON |
| `app.validation` | rule base classes, registry, 21 rules, engine, scoring |
| `app.schema_drift` | schema baseline comparison |
| `app.cleaning` | non-destructive cleaning pipeline → new artifact |
| `app.services` | orchestration shared by the API and the workers |
| `app.workers` | Celery app and tasks |
| `app.observability` | Prometheus metrics, RSS sampling |
| `app.api.v1` | HTTP routers |

## Large datasets and resource limits

| Safeguard | Setting | Where |
|---|---|---|
| Upload size, enforced while streaming (and early via `Content-Length`) | `MAX_UPLOAD_BYTES` (512 MiB) | `ingestion/storage.py`, upload route |
| Record limit | `MAX_RECORD_COUNT` (20 M) | every reader (`ResourceLimitError`) |
| Chunk size (100 … 1,000,000) | `CHUNK_SIZE` (50,000), per job `chunk_size` | readers rechunk to exactly this size |
| CSV block size | `CSV_BLOCK_SIZE_BYTES` (8 MiB) | PyArrow streaming reader |
| JSON nesting depth / record size | `JSON_MAX_DEPTH` (5), 1 MiB per record | streaming JSON parser |
| Processing timeout | `PROCESSING_TIMEOUT_SECONDS` (1800) | checked between chunks; Celery hard/soft limits as backstop |
| Issue rows per rule | `MAX_ISSUES_PER_RULE` (5,000) | complete lists go to artifact files |
| Malformed samples kept | `MAX_MALFORMED_RECORDS_STORED` (1,000) | counts are always exact |
| Artifact retention / temp cleanup | `ARTIFACT_RETENTION_DAYS` (30); temp uploads > 24 h | `services/maintenance.py`, Celery beat every 6 h |

Memory: a job holds one chunk (plus the column projection), the hash sets of uniqueness rules (8 bytes and one dict
entry per distinct key) and, for IQR outlier rules, that column's numeric values. Measured peaks are in
`BENCHMARKS.md`. Peak RSS is sampled after every chunk (`observability/resources.py`).

Columnar processing: the main pass reads only the columns that the rules need. For Parquet that means only those
column chunks are decoded. Statistical rules get a pre-scan restricted to their own columns.

## Security
* Content-based format detection: Parquet magic bytes at the head and tail, binary-content rejection, a
  declared-vs-detected format check.
* Server-generated storage names (`<uuid4>.<ext>`). Client filenames are only displayed after sanitising. Every
  path is resolved and checked to be inside `DATA_DIR/storage` or `DATA_DIR/artifacts`.
* No unsafe deserialisation (no pickle). JSON is parsed with the standard decoder under depth and size limits.
  Uploaded content is never executed.
* CSV exports neutralise spreadsheet formulas (`'` prefix for `=`, `@`, `+x`, `-x`).
* CORS is restricted to `CORS_ORIGINS`, errors carry no stack traces, secrets come only from the environment, and
  containers run as non-root.

## Observability
Prometheus metrics (`observability/metrics.py`): `dataguard_datasets_uploaded_total`,
`dataguard_records_processed_total`, `dataguard_validation_jobs_total`, `dataguard_validation_failures_total`,
`dataguard_processing_duration_seconds` (histogram), `dataguard_records_per_second`, `dataguard_active_jobs`,
`dataguard_processing_memory_bytes`, `dataguard_rule_execution_duration_seconds` (histogram),
`dataguard_quality_score`, `dataguard_job_failures_total` and `dataguard_http_request_duration_seconds`.
Labels are bounded: format, job_type, status, rule_code (21 values), dimension, and the route *template*.
The API exposes `/api/v1/metrics`; each worker process exposes `:9100`. Logs are JSON lines with job and request ids.

## Concurrency model
* One validation job runs single-threaded inside one worker process. Parallelism comes from more workers
  (`--scale worker=N`).
* Several jobs for the same dataset may run concurrently. The dataset status is VALIDATING while any job runs.
* Celery uses `acks_late` with `prefetch=1`, so a job whose worker dies is redelivered. Idempotent persistence (D11)
  makes redelivery safe.
