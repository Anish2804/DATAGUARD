# Design Decisions

Each decision states the choice, the reason and the trade-off.

## D1. Canonical in-engine chunk = pandas DataFrame
Readers yield `pandas.DataFrame` chunks with a global row offset. Every rule is written once against
this representation, so rule logic is never duplicated per format.
Parquet metadata (row count, row groups, per-column null counts, schema) is read straight from the
Arrow/Parquet footer with no pandas conversion. Only the columns that the active rules need are
read (column projection).
*Trade-off:* each Arrow batch is converted to pandas once. This is measured in `BENCHMARKS.md`.

## D2. CSV values are read as strings
CSV has no types. Every CSV column is read as `string` so that `"007"`, `"1e3"` and `"abc"` are
seen exactly as written. Type checks then work on the original text, not on a lossy guess.
Null tokens (configurable, default `"", NULL, null, NA, N/A, NaN, None`) become nulls.
A whitespace-only string such as `"   "` is **not** null. `BLANK_STRING_CHECK` reports it.

## D3. Malformed CSV rows are recorded, never dropped silently
The CSV reader is PyArrow's streaming reader (`pyarrow.csv.open_csv`) with an `invalid_row_handler`.
Malformed rows (wrong field count) are kept out of rule evaluation, but each one is recorded with its
line number and text, counted in `malformed_records`, and shown in reports.
Total input = `record_count + malformed_records`.

## D4. JSON arrays are streamed with `json.JSONDecoder.raw_decode`
Both a JSON array of objects and NDJSON are parsed incrementally from a buffered text stream, so the
whole document never sits in memory as one Python object. This uses only the standard library.
The size limit is `MAX_UPLOAD_BYTES` and nesting is limited by `JSON_MAX_DEPTH`. Nested values
within the limit are kept as compact JSON strings.

## D5. Null semantics in rules
| Situation | Treatment |
|---|---|
| Null in a rule other than completeness | **skipped** (`skipped_count`), never counted as valid |
| Value that cannot be parsed as the type a rule needs (e.g. `"abc"` for `NUMERIC_MIN_MAX`) | **invalid**, with message "not numeric" |
| Null in `REQUIRED_NOT_NULL` | invalid |
| Blank (whitespace-only) string | not null; invalid for `BLANK_STRING_CHECK` and `REQUIRED_NOT_NULL(treat_blank_as_null=true)` |

## D6. Duplicate semantics: first occurrence is valid
`UNIQUE_COLUMN`, `COMPOSITE_UNIQUENESS` and `DUPLICATE_ROW` flag **every occurrence after the first**,
in file order. This is single-pass, deterministic and identical to `pandas.duplicated(keep="first")`.
The issue message points to the row of the first occurrence. Seen keys are kept as 64-bit hashes
(`pandas.util.hash_pandas_object`). The collision probability for 10⁷ keys is about 3·10⁻⁶.

## D7. Global statistics for statistical rules use a column-projected pre-scan
`OUTLIER_DETECTION` and `NUMERIC_DISTRIBUTION_CHECK` need dataset-wide statistics before they can
judge individual records. The engine runs one pre-scan over **only those columns**, then the main
pass. Datasets are immutable after upload, so results are deterministic.

## D8. Rule scopes
* `RECORD`: produces per-row pass/fail and contributes to unique-invalid-record counts.
* `COLUMN`: one check per configured column (e.g. `MISSING_VALUE_THRESHOLD`).
* `DATASET`: one check per dataset (e.g. `REQUIRED_COLUMNS`, `SCHEMA_DRIFT`).

## D9. Quality score
See `VALIDATION_RULES.md#scoring`. Each rule belongs to exactly one dimension. Each dimension has:

* a record component = `100 × (1 − unique failing records in the dimension / records evaluated)`
* an aggregate component = `100 × passed checks / total checks` (COLUMN/DATASET rules)
* Completeness always has a cell component = `100 × non-missing cells / total cells`

The dimension score is the mean of the components that are present. A dimension with no components
is *not assessed*, and its weight is redistributed proportionally.
Overall = `Σ wᵢ·sᵢ / Σ wᵢ` over assessed dimensions.
Default weights: completeness 0.25, uniqueness 0.20, validity 0.30, consistency 0.10, schema 0.15.

## D10. Issue storage is bounded; counts are exact
Exact counts are always stored in `validation_job_rules`. Individual issue rows in
`validation_issues` are capped per rule (`MAX_ISSUES_PER_RULE`, default 5,000), and the cap is
flagged with `issues_truncated=true`. The **complete** list of invalid records is written to an
`invalid_records` artifact file (CSV), so nothing is lost while the database stays small.

## D11. Job idempotency
The API creates the job row first and sends only `job_id` to Celery. The task locks the row
(`SELECT … FOR UPDATE`) and exits if the job is already terminal or running. Results are written in
one transaction that first deletes any partial results for that job. A unique constraint on
`(validation_job_id, rule_index)` prevents duplicate result sets.

## D12. Execution mode switch
`TASK_EXECUTION_MODE=celery|inline`. Docker uses `celery`. Tests and Redis-less local development
use `inline` (FastAPI background task). Both paths call the same service function.

## D13. Peak memory measurement
The process RSS is sampled with `psutil` after each chunk. Peak RSS and the delta over the start are
reported. `tracemalloc` was rejected because its overhead distorts pandas benchmarks.

## D14. Exact vs approximate profiling statistics
Numeric quantiles are exact up to `PROFILE_EXACT_LIMIT` values per column (default 5,000,000).
Beyond that, a deterministic reservoir sample is used and the profile is marked `"exact": false`.
Distinct counts are exact (hashed) up to 1,000,000 distinct values. Top-k frequencies keep at most
50,000 distinct keys. String pattern distributions use the first 50,000 non-null values. Every
approximation is flagged in the profile JSON.
