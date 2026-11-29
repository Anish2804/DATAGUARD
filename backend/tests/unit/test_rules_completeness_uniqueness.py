"""Missing-data and uniqueness rules: positive, negative and edge cases."""

from __future__ import annotations

import pandas as pd
import pytest

from app.core.errors import ValidationConfigError
from app.validation.registry import build_rule
from tests.helpers import run_rule, s

# ------------------------------------------------------------------------------- REQUIRED_NOT_NULL


def test_required_not_null_flags_nulls_only() -> None:
    df = pd.DataFrame({"a": s("x", None, "  ", "y", None)})
    r = run_rule(df, "REQUIRED_NOT_NULL", {"column": "a"})
    assert r.failed_rows == [1, 4]
    assert (r.rule.evaluated, r.rule.passed, r.rule.failed, r.rule.skipped) == (5, 3, 2, 0)


def test_required_not_null_blank_option() -> None:
    df = pd.DataFrame({"a": s("x", None, "  ", "")})
    r = run_rule(df, "REQUIRED_NOT_NULL", {"column": "a", "treat_blank_as_null": True})
    assert r.failed_rows == [1, 2, 3]
    assert any("blank" in i["message"] for i in r.rule.issues)


def test_required_not_null_all_valid_and_numeric_column() -> None:
    df = pd.DataFrame({"a": [1.0, 2.0, 3.0]})
    r = run_rule(df, "REQUIRED_NOT_NULL", {"column": "a"})
    assert r.failed_rows == [] and r.rule.passed == 3


# ------------------------------------------------------------------------------- BLANK_STRING_CHECK


def test_blank_string_skips_nulls_and_flags_whitespace() -> None:
    df = pd.DataFrame({"a": s("ok", "", " \t ", None, "x ")})
    r = run_rule(df, "BLANK_STRING_CHECK", {"column": "a"})
    assert r.failed_rows == [1, 2]
    assert r.rule.skipped == 1 and r.rule.evaluated == 4


def test_blank_string_ignores_non_string_values() -> None:
    df = pd.DataFrame({"a": [1, 2, 3]})
    r = run_rule(df, "BLANK_STRING_CHECK", {"column": "a"})
    assert r.failed_rows == [] and r.rule.evaluated == 3


# -------------------------------------------------------------------------- MISSING_VALUE_THRESHOLD


@pytest.mark.parametrize(("limit", "passed"), [(40.0, True), (39.9, False), (0.0, False), (100.0, True)])
def test_missing_threshold_boundaries(limit: float, passed: bool) -> None:
    df = pd.DataFrame({"a": s("x", None, "", "y", None)})  # 2 nulls + 0 blanks? "" is a string here -> blank
    r = run_rule(
        df, "MISSING_VALUE_THRESHOLD", {"column": "a", "max_missing_percentage": limit, "treat_blank_as_missing": False}
    )
    assert r.rule.evaluated == 1
    assert (r.rule.failed == 0) is passed
    assert r.rule.checks[0].observed["missing"] == 2


def test_missing_threshold_counts_blanks_by_default() -> None:
    df = pd.DataFrame({"a": s("x", None, " ", "y")})
    r = run_rule(df, "MISSING_VALUE_THRESHOLD", {"column": "a", "max_missing_percentage": 49})
    assert r.rule.checks[0].observed["missing_percentage"] == 50.0
    assert r.rule.failed == 1
    assert r.result.invalid_records == 0  # column-level rule never marks records invalid


def test_missing_threshold_config_validation() -> None:
    with pytest.raises(ValidationConfigError):
        build_rule("MISSING_VALUE_THRESHOLD", {"column": "a", "max_missing_percentage": 101})


# ------------------------------------------------------------------------------------ UNIQUE_COLUMN


def test_unique_column_first_occurrence_valid_across_chunks() -> None:
    df = pd.DataFrame({"id": s("a", "b", "a", "c", "b", "a", None, None)})
    r = run_rule(df, "UNIQUE_COLUMN", {"column": "id"}, chunk_size=2)
    assert r.failed_rows == [2, 4, 5]
    assert r.rule.skipped == 2
    msgs = {i["row_reference"]: i["message"] for i in r.rule.issues}
    assert "duplicate of row 0" in msgs[2] and "duplicate of row 1" in msgs[4] and "row 0" in msgs[5]


def test_unique_column_canonical_equality_numbers() -> None:
    df = pd.DataFrame({"id": pd.Series([1, "1", 1.0, 2], dtype=object)})
    r = run_rule(df, "UNIQUE_COLUMN", {"column": "id"}, chunk_size=1)
    assert r.failed_rows == [1, 2]


def test_unique_column_within_chunk_and_chunk_size_invariance() -> None:
    values = [str(i % 7) for i in range(50)]
    df = pd.DataFrame({"id": s(*values)})
    expected = [i for i in range(50) if i >= 7]
    for cs in (1, 3, 7, 50, 1000):
        assert run_rule(df, "UNIQUE_COLUMN", {"column": "id"}, chunk_size=cs).failed_rows == expected


# ---------------------------------------------------------------------------- COMPOSITE_UNIQUENESS


def test_composite_uniqueness() -> None:
    df = pd.DataFrame({"a": s("x", "x", "x", "y", None, "x"), "b": s("1", "2", "1", "1", "1", "2")})
    r = run_rule(df, "COMPOSITE_UNIQUENESS", {"columns": ["a", "b"]}, chunk_size=2)
    assert r.failed_rows == [2, 5]
    assert r.rule.skipped == 1
    assert r.rule.issues[0]["value"] == "x|1"


def test_composite_uniqueness_needs_distinct_columns() -> None:
    with pytest.raises(ValidationConfigError):
        build_rule("COMPOSITE_UNIQUENESS", {"columns": ["a", "a"]})
    with pytest.raises(ValidationConfigError):
        build_rule("COMPOSITE_UNIQUENESS", {"columns": ["a"]})


def test_composite_separator_does_not_cause_false_duplicates() -> None:
    # Hashing is per column, so ("a|b", "c") and ("a", "b|c") are different keys.
    df = pd.DataFrame({"a": s("a|b", "a"), "b": s("c", "b|c")})
    assert run_rule(df, "COMPOSITE_UNIQUENESS", {"columns": ["a", "b"]}).failed_rows == []


# ------------------------------------------------------------------------------------ DUPLICATE_ROW


def test_duplicate_row_all_columns_nulls_equal() -> None:
    df = pd.DataFrame({"a": s("1", "1", "1", "2"), "b": s(None, None, "x", None)})
    r = run_rule(df, "DUPLICATE_ROW", {}, chunk_size=1)
    assert r.failed_rows == [1]
    assert "duplicate of row 0" in r.rule.issues[0]["message"]


def test_duplicate_row_subset_columns() -> None:
    df = pd.DataFrame({"a": s("1", "1", "2"), "b": s("x", "y", "x")})
    assert run_rule(df, "DUPLICATE_ROW", {"columns": ["a"]}).failed_rows == [1]
    assert run_rule(df, "DUPLICATE_ROW", {}).failed_rows == []
