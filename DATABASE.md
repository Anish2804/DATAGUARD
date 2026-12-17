# Database

PostgreSQL 17, SQLAlchemy 2.x ORM (`backend/app/db/models.py`) and Alembic (`backend/alembic/versions/0001_initial_schema.py`).
Statuses are stored as `VARCHAR` with `CHECK` constraints (non-native enums), so adding a value is a simple migration.

| Table | Purpose | Key constraints / indexes |
|---|---|---|
| `datasets` | uploaded files: display name, server-generated `storage_filename`, path, format, size, SHA-256, record / column count, `schema` JSONB, `ingestion_report` JSONB, `profile_summary` JSONB, status, timestamps, soft-delete `deleted_at` | `storage_filename` unique; index on status, format, created_at |
| `dataset_columns` | one row per column with the full profile JSONB | FK → datasets (cascade); unique (dataset_id, column_name) |
| `profiling_jobs` | profiling executions | FK → datasets; index on status |
| `validation_rules` | catalogue mirrored from the code registry at startup | `rule_code` unique |
| `validation_jobs` | job state, counts (total/processed/valid/invalid/violations/malformed), quality score + breakdown, weights, chunk size, throughput, peak memory, timings, worker id, attempts | FK → datasets; index on status, created_at |
| `validation_job_rules` | configured rule + exact result counts + summary JSONB | FK → validation_jobs; **unique (validation_job_id, rule_index)** to prevent duplicate result sets |
| `validation_issues` | compact issue records (capped per rule) | indexes (job, rule_code), (job, column_name), (job, row_reference) |
| `schema_baselines` | versioned baselines per logical dataset name | unique (dataset_name, version) |
| `processing_jobs` | cleaning / export jobs with configuration and result | FK → datasets |
| `processing_artifacts` | files produced by jobs (invalid records, issues, report, cleaned data) | unique (job_id, artifact_type) |
| `processing_logs` | persisted job lifecycle events (started, skipped redelivery, cancelled, failed, completed); `GET /jobs/{id}/logs` | index on job_id |

`datasets`, the job tables, `schema_baselines` and `processing_artifacts` also have an `owner` (migration 0002). It is NULL in
normal use and holds an anonymous visitor token in the public demo. Baseline versions are unique per owner.

`stored_files` (migration 0003) holds compressed uploads and artifacts for the public demo, whose instances share no disk. It is
empty in normal use.

## Avoiding bloat
Successful rows are never stored. Exact counts live in `validation_job_rules`, and at most `MAX_ISSUES_PER_RULE`
(5,000) issue rows are stored per rule. The complete issue list is written to `issues.csv` and the invalid records
with their values to `invalid_records.csv`. Issues are bulk-loaded with PostgreSQL `COPY` inside the result
transaction.

## Idempotency
The result transaction locks the job row (`SELECT … FOR UPDATE`), deletes any issues and artifacts left by an
earlier attempt, then writes the new ones. Redelivering a finished job is a no-op. A stale `RUNNING` job (older than
the processing timeout) is taken over and its results are replaced, never duplicated. This is tested in
`tests/integration/test_api_validation.py::test_redelivery_is_idempotent`.

## Migrations
```bash
cd backend
uv run alembic upgrade head        # apply
uv run alembic downgrade base      # revert (tests do downgrade + upgrade on every run)
uv run alembic revision --autogenerate -m "describe change"
```
