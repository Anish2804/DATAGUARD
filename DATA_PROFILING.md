# Data Profiling

Every upload is profiled automatically (`app/profiling/profiler.py`). The profiler makes **one streaming pass**:
each column has an accumulator that is updated per chunk and finalised once. Peak memory is bounded by the
chunk size plus the explicitly capped structures listed below.

## Per-column output

| Group | Statistics |
|---|---|
| All columns | inferred type, total / null / non-null count, missing %, blank-string count, unique count, duplicate count, cardinality ratio, type-mismatch count, top-20 values with %, distinct examples |
| integer / float | min, max, mean, median, sample std, p01, p05, Q1, Q3, p95, p99, IQR, fences, IQR outlier count + examples, 20-bin histogram |
| string / categorical | min / max / average length, blank count, top-10 shape patterns (`A`=upper, `a`=lower, `9`=digit) |
| date | detected format, earliest, latest, invalid-date count, distribution by month |
| boolean | true / false counts |

Statistics that don't fit a type are not computed. For example, a phone column gets no numeric statistics.
Empty and all-null columns get the type `empty` and no statistics.

## Dataset-level output
Record count, column count, total / null / blank cells, completeness %, exact duplicate-row count, duration,
peak RSS and throughput.

## Type inference
CSV values are text (D2), so the type is inferred from what each value parses as.
`boolean` ≥ 95% → else integer-like ≥ 95% *and* mostly leading `+`/`0` → `string` (identifiers such as phones or codes)
→ else `integer` if ≥ 95% integers and ≤ 5% decimals → `float` ≥ 95% → `date` ≥ 95% (format detected on the first
chunk from 9 candidates) → `categorical` (≤ 50 distinct and ≤ 5% cardinality) → `string`.
Native Parquet/JSON types are used directly (an integral float column, from an int column with nulls, is `integer`).
The 95% threshold is `PROFILE_TYPE_THRESHOLD`. `type_mismatch_count` reports the values that don't fit.

## Exact vs approximate

| Statistic | Exact when | Otherwise |
|---|---|---|
| quantiles, mean, std, histogram | non-null numeric values ≤ `PROFILE_EXACT_LIMIT` (5,000,000) | deterministic reservoir sample (seed 42) of that size; `numeric.exact=false` |
| unique / duplicate count | distinct values ≤ `PROFILE_MAX_DISTINCT` (1,000,000) | counting stops, `unique_exact=false`, value is a lower bound and `duplicate_count=null` |
| top values | distinct keys ≤ `PROFILE_MAX_FREQ_KEYS` (50,000) | pruned to the 10,000 most frequent, `frequency_exact=false` |
| patterns | non-null values ≤ `PROFILE_PATTERN_SAMPLE` (50,000) | first 50,000 values, `pattern_exact=false` |
| min / max / counts / null counts / dates | always exact | — |

For the 100,000-record benchmark dataset every statistic is exact.
