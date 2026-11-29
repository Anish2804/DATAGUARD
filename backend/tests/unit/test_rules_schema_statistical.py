"""Schema, statistical and cross-field rules; registry metadata."""

from __future__ import annotations

import uuid

import numpy as np
import pandas as pd
import pytest

from app.core.errors import NotFoundError, ValidationConfigError
from app.validation.registry import RULES, build_rule, catalogue
from app.validation.rules.statistical import RunningMoments
from tests.helpers import run_rule, s


def test_registry_has_at_least_20_distinct_rules_with_complete_metadata() -> None:
    assert len(RULES) >= 20
    for meta in catalogue():
        assert meta["rule_code"] and meta["name"] and meta["description"] and meta["explanation"]
        assert meta["dimension"] in {"completeness", "uniqueness", "validity", "consistency", "schema_compliance"}
        assert meta["scope"] in {"RECORD", "COLUMN", "DATASET"}
        assert meta["configuration_schema"]["type"] == "object"


def test_unknown_rule_and_severity() -> None:
    with pytest.raises(NotFoundError):
        build_rule("NOPE", {})
    with pytest.raises(ValidationConfigError):
        build_rule("REQUIRED_NOT_NULL", {"column": "a"}, severity="fatal")
    with pytest.raises(ValidationConfigError):
        build_rule("REQUIRED_NOT_NULL", {"column": "a", "unexpected": 1})


# ------------------------------------------------------------------------------------- schema rules


def test_required_and_unexpected_columns() -> None:
    df = pd.DataFrame({"a": s("1"), "b": s("2"), "z": s("3")})
    r = run_rule(df, "REQUIRED_COLUMNS", {"columns": ["a", "b", "c"]})
    assert (r.rule.evaluated, r.rule.failed) == (3, 1)
    assert r.result.invalid_records == 0
    assert any("'c' is missing" in i["message"] for i in r.rule.issues)
    u = run_rule(df, "UNEXPECTED_COLUMNS", {"allowed_columns": ["a", "b"]})
    assert (u.rule.evaluated, u.rule.failed) == (3, 1)


def test_schema_drift_inline_and_stored_baseline() -> None:
    df = pd.DataFrame({"a": s("1"), "b": s("2"), "new": s("3")})
    schema = {
        "columns": [
            {"name": "a", "type": "integer", "nullable": False},
            {"name": "b", "type": "float", "nullable": True},
            {"name": "new", "type": "string", "nullable": False},
        ]
    }
    baseline = {
        "columns": [
            {"name": "a", "type": "integer", "nullable": True},
            {"name": "b", "type": "string", "nullable": True},
            {"name": "gone", "type": "string", "nullable": True},
        ]
    }
    r = run_rule(df, "SCHEMA_DRIFT", {"baseline_schema": baseline}, schema=schema)
    failed = {c.target: c.observed["drift"] for c in r.rule.checks if not c.passed}
    assert set(failed) == {"a", "b", "gone", "new"}
    assert failed["a"] == ["nullable_to_required"]
    only_cols = run_rule(
        df, "SCHEMA_DRIFT", {"baseline_schema": baseline, "fail_on": ["added", "removed"]}, schema=schema
    )
    assert {c.target for c in only_cols.rule.checks if not c.passed} == {"gone", "new"}
    bid = uuid.uuid4()
    stored = run_rule(df, "SCHEMA_DRIFT", {"baseline_id": str(bid)}, schema=schema, baselines={str(bid): baseline})
    assert stored.rule.failed == 4
    missing = run_rule(df, "SCHEMA_DRIFT", {"baseline_id": str(uuid.uuid4())}, schema=schema)
    assert missing.rule.failed == 1 and "not found" in missing.rule.checks[0].message


def test_schema_drift_config_requires_exactly_one_source() -> None:
    with pytest.raises(ValidationConfigError):
        build_rule("SCHEMA_DRIFT", {})
    with pytest.raises(ValidationConfigError):
        build_rule("SCHEMA_DRIFT", {"baseline_id": str(uuid.uuid4()), "baseline_schema": {"columns": []}})
    with pytest.raises(ValidationConfigError):
        build_rule("SCHEMA_DRIFT", {"baseline_schema": {"cols": []}})


# --------------------------------------------------------------------------------- OUTLIER_DETECTION


def test_outlier_iqr_uses_global_statistics_across_chunks() -> None:
    values = [str(v) for v in [10, 11, 12, 13, 14, 15, 16, 17, 18, 1000, -500]] + ["abc", None]
    df = pd.DataFrame({"x": s(*values)})
    r = run_rule(df, "OUTLIER_DETECTION", {"column": "x", "method": "iqr"}, chunk_size=2)
    assert r.failed_rows == [9, 10]
    assert r.rule.skipped == 2  # non-numeric and null are skipped
    q1, q3 = np.percentile([10, 11, 12, 13, 14, 15, 16, 17, 18, 1000, -500], [25, 75])
    assert r.rule.rule.stats["q1"] == pytest.approx(q1) and r.rule.rule.stats["q3"] == pytest.approx(q3)


def test_outlier_zscore_and_constant_column() -> None:
    rng = np.random.default_rng(0)
    vals = list(rng.normal(0, 1, 500)) + [25.0]
    r = run_rule(
        pd.DataFrame({"x": vals}),
        "OUTLIER_DETECTION",
        {"column": "x", "method": "zscore", "z_threshold": 4},
        chunk_size=100,
    )
    assert r.failed_rows == [500]
    const = run_rule(pd.DataFrame({"x": [5.0] * 10}), "OUTLIER_DETECTION", {"column": "x", "method": "zscore"})
    assert const.failed_rows == []


def test_running_moments_matches_numpy() -> None:
    rng = np.random.default_rng(3)
    data = rng.normal(1e6, 3, 10_001)
    m = RunningMoments()
    for part in np.array_split(data, 37):
        m.add(part)
    assert m.n == data.size
    assert m.mean == pytest.approx(data.mean(), rel=1e-12)
    assert m.std == pytest.approx(data.std(ddof=1), rel=1e-9)


# ------------------------------------------------------------------------ NUMERIC_DISTRIBUTION_CHECK


def test_numeric_distribution_checks() -> None:
    df = pd.DataFrame({"x": s("1", "2", "3", "4", "x", None)})
    r = run_rule(
        df,
        "NUMERIC_DISTRIBUTION_CHECK",
        {
            "column": "x",
            "min_mean": 2,
            "max_mean": 2.4,
            "max_std": 2,
            "min_value": 1,
            "max_value": 3,
            "max_non_numeric_percentage": 10,
        },
    )
    outcome = {(c.observed["statistic"], float(c.observed["bound"])): c.passed for c in r.rule.checks}
    assert r.rule.evaluated == 6
    assert outcome == {
        ("mean", 2.0): True,
        ("mean", 2.4): False,
        ("std", 2.0): True,
        ("min", 1.0): True,
        ("max", 3.0): False,
        ("non_numeric_percentage", 10.0): False,
    }
    with pytest.raises(ValidationConfigError):
        build_rule("NUMERIC_DISTRIBUTION_CHECK", {"column": "x"})


def test_numeric_distribution_empty_column_fails_bounds() -> None:
    r = run_rule(pd.DataFrame({"x": s(None, None)}), "NUMERIC_DISTRIBUTION_CHECK", {"column": "x", "min_mean": 0})
    assert r.rule.failed == 1 and "n/a" in r.rule.checks[0].message


# ---------------------------------------------------------------------------- CROSS_FIELD_COMPARISON


def test_cross_field_numeric_and_date() -> None:
    df = pd.DataFrame({"lo": s("1", "5", "3", None, "x"), "hi": s("2", "4", "3", "1", "1")})
    r = run_rule(df, "CROSS_FIELD_COMPARISON", {"left_column": "lo", "operator": "le", "right_column": "hi"})
    assert r.failed_rows == [1] and r.rule.skipped == 2
    assert r.rule.issues[0]["value"] == "5 vs 4"
    d = pd.DataFrame({"start": s("2024-01-01", "2024-03-01"), "end": s("2024-02-01", "2024-02-01")})
    rd = run_rule(
        d,
        "CROSS_FIELD_COMPARISON",
        {"left_column": "start", "operator": "lt", "right_column": "end", "value_type": "date"},
    )
    assert rd.failed_rows == [1]
    with pytest.raises(ValidationConfigError):
        build_rule("CROSS_FIELD_COMPARISON", {"left_column": "a", "operator": "lt", "right_column": "a"})
