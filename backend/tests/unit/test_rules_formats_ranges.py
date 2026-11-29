"""Type, format and range rules."""

from __future__ import annotations

import pandas as pd
import pytest

from app.core.errors import ValidationConfigError
from app.validation.registry import build_rule
from app.validation.rules.formats import email_failure_reason
from tests.helpers import run_rule, s

# ------------------------------------------------------------------------------------ DATA_TYPE_CHECK


@pytest.mark.parametrize(
    ("expected", "values", "bad"),
    [
        ("integer", ["1", "-2", "+3", " 4 ", "4.0", "x", "1e3", None], [4, 5, 6]),
        ("float", ["1", "2.5", "-1e3", "inf", "abc", ".5", None], [3, 4]),
        ("boolean", ["true", "FALSE", "yes", "0", "maybe", None], [4]),
        ("date", ["2024-01-31", "2024-02-30", "31/01/2024", None], [1, 2]),
        ("string", ["a", "1", None], []),
    ],
)
def test_data_type_text_values(expected: str, values: list, bad: list[int]) -> None:
    df = pd.DataFrame({"c": s(*values)})
    r = run_rule(df, "DATA_TYPE_CHECK", {"column": "c", "expected_type": expected})
    assert r.failed_rows == bad
    assert r.rule.skipped == values.count(None)


def test_data_type_native_values() -> None:
    df = pd.DataFrame(
        {
            "f": [1.0, 2.5, None],
            "i": [1, 2, 3],
            "b": [True, False, True],
            "o": pd.Series([1, "2", True, 3.5], dtype=object).reindex(range(3)),
        }
    )
    assert run_rule(df, "DATA_TYPE_CHECK", {"column": "f", "expected_type": "integer"}).failed_rows == [1]
    assert run_rule(df, "DATA_TYPE_CHECK", {"column": "i", "expected_type": "integer"}).failed_rows == []
    assert run_rule(df, "DATA_TYPE_CHECK", {"column": "b", "expected_type": "integer"}).failed_rows == [0, 1, 2]
    assert run_rule(df, "DATA_TYPE_CHECK", {"column": "b", "expected_type": "boolean"}).failed_rows == []
    assert run_rule(df, "DATA_TYPE_CHECK", {"column": "b", "expected_type": "float"}).failed_rows == [0, 1, 2]
    assert run_rule(df, "DATA_TYPE_CHECK", {"column": "o", "expected_type": "integer"}).failed_rows == [2]
    strict = run_rule(df, "DATA_TYPE_CHECK", {"column": "o", "expected_type": "string", "strict_string": True})
    assert strict.failed_rows == [0, 2]


def test_data_type_datetime_native_and_invalid_format_config() -> None:
    df = pd.DataFrame({"d": pd.to_datetime(["2024-01-01", None, "2024-05-05"])})
    assert run_rule(df, "DATA_TYPE_CHECK", {"column": "d", "expected_type": "datetime"}).failed_rows == []
    with pytest.raises(ValidationConfigError):
        build_rule("DATA_TYPE_CHECK", {"column": "d", "expected_type": "date", "date_formats": ["YYYY"]})
    with pytest.raises(ValidationConfigError):
        build_rule("DATA_TYPE_CHECK", {"column": "d", "expected_type": "decimal"})


# -------------------------------------------------------------------------------------- EMAIL_FORMAT

VALID_EMAILS = [
    "a@b.co",
    "first.last+tag@sub.example.co.uk",
    "o'brien@example.com",
    "UPPER@EXAMPLE.COM",
    "x_y-z@a-b.example.museum",
    "  padded@example.com  ",
]
INVALID_EMAILS = [
    "plain",
    "a@@b.com",
    "a@b",
    "a..b@c.com",
    "@b.com",
    "a b@c.com",
    "a@b.c0m",
    "a@-b.com",
    "a@b..com",
    ".a@b.com",
    "a.@b.com",
    "x" * 65 + "@b.com",
    "josé@example.com",
]


def test_email_valid_and_invalid() -> None:
    df = pd.DataFrame({"e": s(*VALID_EMAILS, *INVALID_EMAILS, None)})
    r = run_rule(df, "EMAIL_FORMAT", {"column": "e"})
    n_valid = len(VALID_EMAILS)
    assert r.failed_rows == list(range(n_valid, n_valid + len(INVALID_EMAILS)))
    assert r.rule.skipped == 1


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("plain", "missing '@'"),
        ("a@@b.com", "more than one '@'"),
        ("a@b", "domain has no top-level domain"),
        ("a..b@c.com", "consecutive dots"),
        ("a b@c.com", "contains whitespace"),
        ("@b.com", "empty local part"),
        ("a@b.c0m", "invalid top-level domain"),
        ("x" * 65 + "@b.com", "local part longer than 64 characters"),
    ],
)
def test_email_failure_reasons(value: str, reason: str) -> None:
    assert email_failure_reason(value) == reason


# -------------------------------------------------------------------------------------- PHONE_FORMAT


def test_phone_e164() -> None:
    df = pd.DataFrame(
        {
            "p": s(
                "+14155550123",
                "+1 (415) 555-0123",
                "+447911123456",
                "14155550123",
                "+0441234567",
                "+1-555-CALL",
                "+1234567",
                "+1234567890123456",
                None,
            )
        }
    )
    r = run_rule(df, "PHONE_FORMAT", {"column": "p"})
    assert r.failed_rows == [3, 4, 5, 6, 7]


def test_phone_nanp_and_digits_and_separators_off() -> None:
    df = pd.DataFrame({"p": s("(415) 555-0123", "+1 415 555 0123", "415-155-0123", "015-555-0123", "4155550123")})
    assert run_rule(df, "PHONE_FORMAT", {"column": "p", "format": "NANP"}).failed_rows == [2, 3]
    d = run_rule(df, "PHONE_FORMAT", {"column": "p", "format": "DIGITS", "min_digits": 10, "max_digits": 10})
    assert d.failed_rows == [1]
    strict = run_rule(
        df,
        "PHONE_FORMAT",
        {"column": "p", "format": "DIGITS", "allow_separators": False, "min_digits": 10, "max_digits": 10},
    )
    assert strict.failed_rows == [0, 1, 2, 3]


# ------------------------------------------------------------------------------------- REGEX_PATTERN


def test_regex_full_and_partial_and_case() -> None:
    df = pd.DataFrame({"c": s("CUST-0000001", "cust-0000002", "CUST-12", "xxCUST-0000003", None)})
    assert run_rule(df, "REGEX_PATTERN", {"column": "c", "pattern": r"CUST-\d{7}"}).failed_rows == [1, 2, 3]
    ci = run_rule(df, "REGEX_PATTERN", {"column": "c", "pattern": r"CUST-\d{7}", "case_insensitive": True})
    assert ci.failed_rows == [2, 3]
    part = run_rule(df, "REGEX_PATTERN", {"column": "c", "pattern": r"CUST-\d{7}", "full_match": False})
    assert part.failed_rows == [1, 2]


def test_regex_invalid_pattern_and_length_limit() -> None:
    with pytest.raises(ValidationConfigError):
        build_rule("REGEX_PATTERN", {"column": "c", "pattern": "(unclosed"})
    with pytest.raises(ValidationConfigError):
        build_rule("REGEX_PATTERN", {"column": "c", "pattern": "a" * 501})


# --------------------------------------------------------------------------------------- DATE_FORMAT


def test_date_format_strict_calendar_and_multiple_formats() -> None:
    df = pd.DataFrame({"d": s("2024-02-29", "2023-02-29", "2024-13-01", "01/02/2024", "2024-1-5", "", None)})
    r = run_rule(df, "DATE_FORMAT", {"column": "d"})
    assert r.failed_rows == [1, 2, 3, 5]
    multi = run_rule(df, "DATE_FORMAT", {"column": "d", "formats": ["%Y-%m-%d", "%d/%m/%Y"]})
    assert multi.failed_rows == [1, 2, 5]


# ----------------------------------------------------------------------------------- NUMERIC_MIN_MAX


def test_numeric_min_max_inclusive_exclusive_and_non_numeric() -> None:
    df = pd.DataFrame({"n": s("0", "120", "-1", "121", "abc", "60.5", None, " 7 ")})
    r = run_rule(df, "NUMERIC_MIN_MAX", {"column": "n", "min": 0, "max": 120})
    assert r.failed_rows == [2, 3, 4]
    reasons = {i["row_reference"]: i["message"] for i in r.rule.issues}
    assert "below minimum" in reasons[2] and "above maximum" in reasons[3] and "not numeric" in reasons[4]
    ex = run_rule(df, "NUMERIC_MIN_MAX", {"column": "n", "min": 0, "max": 120, "inclusive": False})
    assert ex.failed_rows == [0, 1, 2, 3, 4]
    only_min = run_rule(df, "NUMERIC_MIN_MAX", {"column": "n", "min": 100})
    assert only_min.failed_rows == [0, 2, 4, 5, 7]


def test_numeric_min_max_config() -> None:
    for bad in ({"column": "n"}, {"column": "n", "min": 5, "max": 1}):
        with pytest.raises(ValidationConfigError):
            build_rule("NUMERIC_MIN_MAX", bad)


def test_numeric_min_max_booleans_are_not_numbers() -> None:
    df = pd.DataFrame({"n": [True, False]})
    assert run_rule(df, "NUMERIC_MIN_MAX", {"column": "n", "min": 0}).failed_rows == [0, 1]


# ------------------------------------------------------------------------------------- STRING_LENGTH


def test_string_length_bounds_unicode_and_strip() -> None:
    df = pd.DataFrame({"t": s("ab", "a", "abcdef", "Zoë", "  ab  ", None)})
    r = run_rule(df, "STRING_LENGTH", {"column": "t", "min_length": 2, "max_length": 5})
    assert r.failed_rows == [1, 2, 4]
    st = run_rule(df, "STRING_LENGTH", {"column": "t", "min_length": 2, "max_length": 5, "strip_whitespace": True})
    assert st.failed_rows == [1, 2]
    with pytest.raises(ValidationConfigError):
        build_rule("STRING_LENGTH", {"column": "t", "min_length": 5, "max_length": 1})


# ------------------------------------------------------------------------------------ ALLOWED_VALUES


def test_allowed_values_case_whitespace_and_numbers() -> None:
    df = pd.DataFrame({"c": s("US", "us", " US", "XX", None)})
    assert run_rule(df, "ALLOWED_VALUES", {"column": "c", "allowed_values": ["US"]}).failed_rows == [1, 2, 3]
    ci = run_rule(
        df,
        "ALLOWED_VALUES",
        {"column": "c", "allowed_values": ["US"], "case_sensitive": False, "strip_whitespace": True},
    )
    assert ci.failed_rows == [3]
    nums = pd.DataFrame({"n": pd.Series([1, 2.0, 3], dtype=object)})
    assert run_rule(nums, "ALLOWED_VALUES", {"column": "n", "allowed_values": [1, 2]}).failed_rows == [2]


# ---------------------------------------------------------------------------------------- DATE_RANGE


def test_date_range_inclusive_and_unparseable() -> None:
    df = pd.DataFrame({"d": s("2015-01-01", "2025-12-31", "2014-12-31", "2026-01-01", "garbage", None)})
    r = run_rule(df, "DATE_RANGE", {"column": "d", "min_date": "2015-01-01", "max_date": "2025-12-31"})
    assert r.failed_rows == [2, 3, 4]
    msgs = {i["row_reference"]: i["message"] for i in r.rule.issues}
    assert "before" in msgs[2] and "after" in msgs[3] and "not a valid date" in msgs[4]


def test_date_range_datetime_bound_and_config() -> None:
    df = pd.DataFrame({"d": s("2025-12-31T10:00:00", "2025-12-31T23:00:00")})
    r = run_rule(df, "DATE_RANGE", {"column": "d", "max_date": "2025-12-31T12:00:00", "formats": ["%Y-%m-%dT%H:%M:%S"]})
    assert r.failed_rows == [1]
    with pytest.raises(ValidationConfigError):
        build_rule("DATE_RANGE", {"column": "d"})
    with pytest.raises(ValidationConfigError):
        build_rule("DATE_RANGE", {"column": "d", "min_date": "2026-01-01", "max_date": "2025-01-01"})
