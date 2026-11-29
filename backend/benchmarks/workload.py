"""The standard benchmark / correctness workload: fixed rule configuration for customer_data.

Each entry has a `label` that matches a `rule_key` in the generated ground-truth label file.
Aggregate (COLUMN / DATASET) rules carry `expected_failed_checks` instead.
"""

from __future__ import annotations

from typing import Any

from benchmarks.generate_dataset import COLUMNS, COUNTRIES, STATUSES

STANDARD_RULES: list[dict[str, Any]] = [
    {"label": "REQUIRED_NOT_NULL:email", "rule_code": "REQUIRED_NOT_NULL", "config": {"column": "email"}},
    {"label": "BLANK_STRING_CHECK:full_name", "rule_code": "BLANK_STRING_CHECK", "config": {"column": "full_name"}},
    {
        "label": "MISSING_VALUE_THRESHOLD:phone",
        "rule_code": "MISSING_VALUE_THRESHOLD",
        "config": {"column": "phone", "max_missing_percentage": 5.0},
        "expected_failed_checks": 0,
    },
    {"label": "UNIQUE_COLUMN:customer_id", "rule_code": "UNIQUE_COLUMN", "config": {"column": "customer_id"}},
    {
        "label": "COMPOSITE_UNIQUENESS:email,phone",
        "rule_code": "COMPOSITE_UNIQUENESS",
        "config": {"columns": ["email", "phone"]},
    },
    {"label": "DUPLICATE_ROW", "rule_code": "DUPLICATE_ROW", "config": {}},
    {
        "label": "DATA_TYPE_CHECK:age",
        "rule_code": "DATA_TYPE_CHECK",
        "config": {"column": "age", "expected_type": "integer"},
    },
    {
        "label": "REQUIRED_COLUMNS",
        "rule_code": "REQUIRED_COLUMNS",
        "config": {"columns": COLUMNS},
        "expected_failed_checks": 0,
    },
    {
        "label": "UNEXPECTED_COLUMNS",
        "rule_code": "UNEXPECTED_COLUMNS",
        "config": {"allowed_columns": COLUMNS},
        "expected_failed_checks": 0,
    },
    {
        "label": "SCHEMA_DRIFT",
        "rule_code": "SCHEMA_DRIFT",
        "config": {"baseline_schema": {"columns": [{"name": c} for c in COLUMNS]}, "fail_on": ["added", "removed"]},
        "expected_failed_checks": 0,
    },
    {"label": "EMAIL_FORMAT:email", "rule_code": "EMAIL_FORMAT", "config": {"column": "email"}},
    {"label": "PHONE_FORMAT:phone", "rule_code": "PHONE_FORMAT", "config": {"column": "phone", "format": "E164"}},
    {
        "label": "REGEX_PATTERN:customer_id",
        "rule_code": "REGEX_PATTERN",
        "config": {"column": "customer_id", "pattern": r"CUST-\d{7}"},
    },
    {
        "label": "DATE_FORMAT:registration_date",
        "rule_code": "DATE_FORMAT",
        "config": {"column": "registration_date", "formats": ["%Y-%m-%d"]},
    },
    {"label": "NUMERIC_MIN_MAX:age", "rule_code": "NUMERIC_MIN_MAX", "config": {"column": "age", "min": 0, "max": 120}},
    {
        "label": "STRING_LENGTH:full_name",
        "rule_code": "STRING_LENGTH",
        "config": {"column": "full_name", "min_length": 2, "max_length": 60},
    },
    {
        "label": "ALLOWED_VALUES:country",
        "rule_code": "ALLOWED_VALUES",
        "config": {"column": "country", "allowed_values": COUNTRIES},
    },
    {
        "label": "ALLOWED_VALUES:account_status",
        "rule_code": "ALLOWED_VALUES",
        "config": {"column": "account_status", "allowed_values": STATUSES},
    },
    {
        "label": "DATE_RANGE:registration_date",
        "rule_code": "DATE_RANGE",
        "config": {"column": "registration_date", "min_date": "2015-01-01", "max_date": "2025-12-31"},
    },
    {
        "label": "OUTLIER_DETECTION:annual_income",
        "rule_code": "OUTLIER_DETECTION",
        "config": {"column": "annual_income", "method": "iqr", "iqr_multiplier": 3.0},
    },
    {
        "label": "NUMERIC_DISTRIBUTION_CHECK:annual_income",
        "rule_code": "NUMERIC_DISTRIBUTION_CHECK",
        "config": {"column": "annual_income", "min_mean": 40000, "max_mean": 100000, "max_value": 1_000_000},
        "expected_failed_checks": 1,
    },
]


def plan() -> list[dict[str, Any]]:
    return [{"rule_code": r["rule_code"], "config": r["config"]} for r in STANDARD_RULES]
