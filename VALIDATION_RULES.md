# Validation Rules

21 rules are registered (`backend/app/validation/registry.py`): the 20 specified ones plus `CROSS_FIELD_COMPARISON`.
`GET /api/v1/validation-rules` returns each rule's metadata and its JSON configuration schema. The schema is
generated from the rule's Pydantic model, so the docs, the API and the Studio form can never drift apart.

## Common semantics

| Concept | Definition |
|---|---|
| `row_reference` | 0-based position of the record among well-formed records, in file order |
| evaluated | records (or checks) the rule actually judged |
| passed / failed | evaluated records (or checks) that met / did not meet the rule |
| skipped | records the rule did **not** judge (nulls for format rules, nulls in key columns, non-numeric values for statistical rules). Skipped is never counted as valid |
| failure rate | failed ÷ evaluated |
| scope | `RECORD` (per-row result), `COLUMN` (one check per configured column), `DATASET` (checks on metadata) |
| severity | `info`, `warning`, `error` or `critical`. Used for filtering and prioritising. It does **not** change the score |

Rule results always carry the rule ID and name, the column, evaluated/passed/failed/skipped counts, the failure
rate, up to 5 error examples, the execution time and the rule's explanation.

## Rules

| # | Code | Dimension | Scope | Configuration | Behaviour |
|---|---|---|---|---|---|
| 1 | `REQUIRED_NOT_NULL` | completeness | RECORD | `column`, `treat_blank_as_null` | null fails; optionally whitespace-only fails |
| 2 | `MISSING_VALUE_THRESHOLD` | completeness | COLUMN | `column`, `max_missing_percentage`, `treat_blank_as_missing` | one check: missing % ≤ limit |
| 3 | `BLANK_STRING_CHECK` | completeness | RECORD | `column` | `""` / whitespace-only fails; nulls skipped; numbers pass |
| 4 | `UNIQUE_COLUMN` | uniqueness | RECORD | `column` | every occurrence **after the first** fails; nulls skipped |
| 5 | `COMPOSITE_UNIQUENESS` | uniqueness | RECORD | `columns` (≥ 2) | repeated key combination fails; a row with a null key part is skipped |
| 6 | `DUPLICATE_ROW` | uniqueness | RECORD | `columns` (default all) | exact repeat of an earlier record fails (nulls compare equal) |
| 7 | `DATA_TYPE_CHECK` | validity | RECORD | `column`, `expected_type`, `date_formats`, `true_values`, `false_values`, `strict_string` | value not representable as the type fails; nulls skipped |
| 8 | `REQUIRED_COLUMNS` | schema | DATASET | `columns` | one check per listed column |
| 9 | `UNEXPECTED_COLUMNS` | schema | DATASET | `allowed_columns` | one check per dataset column |
| 10 | `SCHEMA_DRIFT` | schema | DATASET | `baseline_id` **or** `baseline_schema`, `fail_on` | one check per column in baseline ∪ dataset |
| 11 | `EMAIL_FORMAT` | validity | RECORD | `column` | pragmatic RFC 5322 subset (see limitations) |
| 12 | `PHONE_FORMAT` | validity | RECORD | `column`, `format` (E164 / NANP / DIGITS), `min_digits`, `max_digits`, `allow_separators` | see limitations |
| 13 | `REGEX_PATTERN` | validity | RECORD | `column`, `pattern` (≤ 500 chars), `full_match`, `case_insensitive` | Python `re` syntax, compiled at configuration time |
| 14 | `DATE_FORMAT` | validity | RECORD | `column`, `formats` | strict strptime: `2023-02-29` fails |
| 15 | `NUMERIC_MIN_MAX` | validity | RECORD | `column`, `min`, `max`, `inclusive` | non-numeric fails with "not numeric"; booleans are not numbers |
| 16 | `STRING_LENGTH` | validity | RECORD | `column`, `min_length`, `max_length`, `strip_whitespace` | length in Unicode code points |
| 17 | `ALLOWED_VALUES` | validity | RECORD | `column`, `allowed_values`, `case_sensitive`, `strip_whitespace` | canonical text comparison (1 = 1.0 = "1") |
| 18 | `DATE_RANGE` | validity | RECORD | `column`, `min_date`, `max_date`, `formats` | inclusive bounds; an unparseable date fails |
| 19 | `OUTLIER_DETECTION` | consistency | RECORD | `column`, `method` (iqr / zscore), `iqr_multiplier`, `z_threshold` | global statistics from a pre-scan; non-numeric skipped |
| 20 | `NUMERIC_DISTRIBUTION_CHECK` | consistency | COLUMN | `column`, `min_mean`, `max_mean`, `min_std`, `max_std`, `min_value`, `max_value`, `max_non_numeric_percentage` | one check per configured bound |
| 21 | `CROSS_FIELD_COMPARISON` | consistency | RECORD | `left_column`, `operator`, `right_column`, `value_type` (numeric / date) | e.g. `start_date <= end_date`; unparseable sides skipped |

### Statistical method (`OUTLIER_DETECTION`)
* **IQR:** Q1 and Q3 are exact percentiles (linear interpolation) over every numeric value of the column.
  A value fails if it is `< Q1 − k·IQR` or `> Q3 + k·IQR`, where `k = iqr_multiplier` (default 1.5).
* **Z-score:** fail if `|x − mean| / std > z_threshold`, using the sample std from a numerically stable streaming merge.
  A constant column (std = 0) never fails.
* Both methods use the **whole column**, not a single chunk, so results do not depend on the chunk size (tested).

### Why uniqueness flags "later occurrences"
Single-pass, deterministic and explainable: row 0 is the original, and rows 5 and 9 are "duplicate of row 0".
Keys are stored as 64-bit hashes of a canonical text form, so int64 `1`, float `1.0` and text `"1"` are equal. That
matters because the same column can arrive with different dtypes in different chunks.

## Documented limitations

* **Email:** syntax only. It does not accept quoted local parts (`"a b"@x.com`), IP-literal domains or
  internationalised addresses (RFC 6531, e.g. `josé@example.com`). It does not check that a mailbox exists. The
  labelled benchmark contains internationalised addresses on purpose, and they are reported as false positives.
* **Phone:** structural checks only. There is no per-country numbering-plan validation (that would need
  libphonenumber).
* **Regex:** patterns run on RE2, which cannot hang. Only patterns with lookaround or backreferences, which RE2 lacks, use
  Python's backtracking engine, where an adversarial pattern can be very slow. The public demo rejects those.
* **Hash collisions** in uniqueness rules: probability ≈ n²/2⁶⁵ (≈ 3·10⁻⁶ for 10⁷ keys).

## Scoring

Every rule belongs to one of five dimensions. For each dimension *d*:

| Component | Formula | Present when |
|---|---|---|
| records | `100 × (1 − R_d / N)`, where R_d = unique records failing ≥ 1 RECORD rule of *d* | *d* has RECORD rules |
| checks | `100 × passed checks / total checks` | *d* has COLUMN/DATASET rules |
| cells | `100 × (1 − (null + blank cells) / all cells)` from the profile | completeness only |

`score_d` = mean of the components that are present. `overall = Σ w_d·score_d / Σ w_d` over **assessed** dimensions
(a dimension with no rules is shown as "not assessed" and its weight is redistributed proportionally). The default
weights are completeness 0.25, uniqueness 0.20, validity 0.30, consistency 0.10 and schema compliance 0.15. They
can be set per job (`score_weights`) and are stored with the job.

Record counts:
- **invalid records** = unique records with ≥ 1 RECORD-rule violation (a record failing three rules counts once);
- **valid** = evaluated − invalid;
- **total violations** = Σ failed counts over RECORD rules;
- **malformed records** are rows that could not be parsed. They are reported and never evaluated.
