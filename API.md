# API

Base path `/api/v1`. Interactive OpenAPI docs: `http://localhost:8000/api/v1/docs`.

## Conventions
* **Pagination:** `page` (≥ 1) and `page_size` (≤ 200; issues ≤ 500). The response is `{items, total, page, page_size}`.
* **Errors:** always `{"error": {"code", "message", "details", "request_id"}}`. Stack traces are never returned.

| HTTP | code | When |
|---|---|---|
| 404 | `not_found` | unknown id or rule |
| 409 | `conflict` | dataset not profiled yet, job already finished, delete while jobs run |
| 413 | `file_too_large` | upload > `MAX_UPLOAD_BYTES` |
| 415 | `unsupported_file` | binary, empty or content that doesn't match the declared format |
| 422 | `ingestion_error` / `invalid_configuration` / `request_validation_error` | parse errors, bad rule config (with `details`) |
| 500 | `internal_error` | unexpected error (logged with request_id) |

* **Request ids:** each response has an `X-Request-ID` header.

## Endpoints

| Method | Path | Description |
|---|---|---|
| GET | `/health` | DB (and Redis in celery mode) connectivity; 503 when degraded |
| POST | `/datasets/upload` | multipart `file`, optional `file_format` (csv/json/ndjson/parquet), `delimiter`, `encoding`. 201 + profiling job id; profiling starts automatically |
| GET | `/datasets` | `search`, `file_format`, `status`, pagination; includes the latest quality score |
| GET | `/datasets/{id}` | metadata, schema, ingestion report, profile summary |
| DELETE | `/datasets/{id}` | soft delete; removes the stored file and artifacts (409 while jobs are pending/running) |
| GET | `/datasets/{id}/schema` | current schema |
| GET | `/datasets/{id}/profile` | column profiles |
| POST | `/datasets/{id}/profile` | re-run profiling (202) |
| GET | `/datasets/{id}/records` | `offset`, `limit` ≤ 500, `columns[]`: raw records with row references |
| GET | `/datasets/{id}/history` | profiling, validation and cleaning jobs |
| GET | `/datasets/{id}/download` | original file |
| GET | `/profiling-jobs/{job_id}` | profiling job state |
| GET | `/validation-rules` | catalogue (`category`, `dimension` filters) |
| GET | `/validation-rules/{rule_code}` | one rule with its configuration JSON schema |
| POST | `/datasets/{id}/validate` | body `{rules: [{rule_code, config, severity?}], score_weights?, chunk_size?}`, returns 202 + job |
| GET | `/validation-jobs` | `dataset_id`, `status`, pagination |
| GET | `/validation-jobs/{job_id}` | state, progress %, counts, score breakdown, timings, artifacts |
| GET | `/validation-jobs/{job_id}/rules` | per-rule results |
| GET | `/validation-jobs/{job_id}/issues` | `rule_code`, `rule_index`, `column`, `severity`, `search` (message or value), `row_reference`, pagination |
| GET | `/validation-jobs/{job_id}/report` | full quality report incl. recommendations and definitions |
| GET | `/validation-jobs/{job_id}/export` | `kind=invalid_records|issues`, `format=csv|json`: complete, uncapped |
| POST | `/validation-jobs/{job_id}/cancel` | PENDING → CANCELLED immediately; RUNNING → CANCEL_REQUESTED, honoured between chunks |
| POST | `/datasets/{id}/schema-baselines` | body `{dataset_name?}`: saves the profiled schema as a new active version ("accept new baseline") |
| GET | `/schema-baselines` | `dataset_name`, pagination |
| GET | `/schema-baselines/{baseline_id}` | one baseline |
| POST | `/datasets/{id}/schema-diff` | body `{baseline_id}` or `{dataset_name}` (active version): structured diff |
| POST | `/datasets/{id}/clean` | body `{operations: [...], output_format: csv|parquet|json}`, returns 202 + processing job |
| GET | `/processing-jobs/{job_id}` | cleaning job state, per-operation counts, artifacts |
| GET | `/artifacts/{artifact_id}/download` | download an artifact (path is checked to be inside the artifact directory) |
| GET | `/jobs/{job_id}/logs` | lifecycle events of any profiling / validation / cleaning job |
| GET | `/metrics/summary` | dashboard counters from PostgreSQL |
| GET | `/metrics/quality` | quality trend, failures by rule / category / dimension |
| GET | `/metrics/performance` | job history, latest benchmark JSON, environment |
| GET | `/metrics` | Prometheus exposition format |

### Cleaning operations
`remove_duplicates {columns?}`, `fill_nulls {column, strategy: constant|mean|median|mode, value?}`,
`normalize_whitespace {columns?, collapse_internal}`, `convert_type {column, to: integer|float|string|boolean}`,
`standardize_dates {column, input_formats, output_format}` and `filter_invalid_rows {validation_job_id}`.
Operations run in order, chunk by chunk. Mean, median and mode come from the dataset profile, so fills are
deterministic. The original file is never modified.

### Example
```bash
curl -F file=@data/samples/customer_data_sample.csv -F file_format=csv http://localhost:8000/api/v1/datasets/upload
curl -X POST http://localhost:8000/api/v1/datasets/$ID/validate -H 'Content-Type: application/json' \
  -d '{"rules":[{"rule_code":"EMAIL_FORMAT","config":{"column":"email"}},
               {"rule_code":"NUMERIC_MIN_MAX","config":{"column":"age","min":0,"max":120}}]}'
curl http://localhost:8000/api/v1/validation-jobs/$JOB/report
```
