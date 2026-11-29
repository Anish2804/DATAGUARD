"""Profiler statistics and DataFrame helpers."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.core.frames import canonical_strings, hash_values, preview, to_numeric
from app.profiling.profiler import ColumnAccumulator, DatasetProfiler, ProfilerLimits, detect_date_format
from tests.helpers import s


def profile(df: pd.DataFrame, chunk: int = 2, **limits) -> dict:
    p = DatasetProfiler(ProfilerLimits(**limits))
    for start in range(0, len(df), chunk):
        p.update(df.iloc[start : start + chunk])
    return p.finalize()


def col(result: dict, name: str) -> dict:
    return next(c for c in result["columns"] if c["name"] == name)


def test_numeric_profile_exact_and_matches_numpy() -> None:
    vals = [str(v) for v in [5, 1, 9, 3, 7, 1000, 2, 4]]
    r = profile(pd.DataFrame({"x": s(*vals, None)}), chunk=3)
    x = col(r, "x")
    arr = np.array([5, 1, 9, 3, 7, 1000, 2, 4], dtype=float)
    n = x["numeric"]
    assert x["inferred_type"] == "integer" and x["null_count"] == 1
    assert n["min"] == 1 and n["max"] == 1000 and n["mean"] == pytest.approx(arr.mean())
    assert n["median"] == pytest.approx(np.median(arr)) and n["std"] == pytest.approx(arr.std(ddof=1))
    assert n["q1"] == pytest.approx(np.percentile(arr, 25)) and n["exact"] is True
    assert n["outlier_count"] == 1 and n["outlier_examples"] == [1000.0]
    assert sum(b["count"] for b in n["histogram"]) == 8


def test_reservoir_sampling_marks_inexact() -> None:
    df = pd.DataFrame({"x": np.arange(1000, dtype=float)})
    n = col(profile(df, chunk=100, exact_limit=200), "x")["numeric"]
    assert n["exact"] is False and n["sampled_count"] == 200 and n["count"] == 1000
    assert 300 < n["median"] < 700  # sample is representative


def test_string_categorical_date_and_empty_columns() -> None:
    n = 200
    df = pd.DataFrame(
        {
            "cat": s(*(["red", "green", "blue"] * (n // 3) + ["red"] * (n % 3))),
            "date": s(*([f"2024-01-{d:02d}" for d in range(1, 21)] * (n // 20))),
            "txt": s(*([f"Item {i}" for i in range(n - 2)] + ["  ", ""])),
            "empty": s(*([None] * n)),
            "phone": s(*([f"+1415555{i:04d}" for i in range(n)])),
            "flag": s(*(["true", "false"] * (n // 2))),
        }
    )
    r = profile(df, chunk=64)
    assert col(r, "cat")["inferred_type"] == "categorical"
    assert col(r, "cat")["top_values"][0]["value"] == "red"
    d = col(r, "date")
    assert d["inferred_type"] == "date" and d["date"]["earliest"].startswith("2024-01-01")
    assert d["date"]["distribution_by_month"] == [{"month": "2024-01", "count": n}]
    t = col(r, "txt")
    assert t["inferred_type"] == "string" and t["blank_count"] == 2 and t["string"]["min_length"] == 0
    assert t["string"]["pattern_distribution"][0]["pattern"].startswith("Aaaa 9")
    e = col(r, "empty")
    assert e["inferred_type"] == "empty" and e["numeric"] is None and e["missing_percentage"] == 100.0
    assert col(r, "phone")["inferred_type"] == "string"  # identifier-like digits: no numeric stats
    assert col(r, "phone")["numeric"] is None
    assert col(r, "flag")["inferred_type"] == "boolean"


def test_native_types_and_json_late_columns() -> None:
    p = DatasetProfiler()
    p.update(
        pd.DataFrame({"b": [True, False], "i": [1, 2], "f": [1.5, None], "t": pd.to_datetime(["2024-01-01", None])})
    )
    p.update(pd.DataFrame({"b": [True], "i": [3], "f": [2.5], "t": pd.to_datetime(["2024-03-01"]), "late": ["x"]}))
    r = p.finalize()
    assert col(r, "b")["inferred_type"] == "boolean" and col(r, "b")["boolean"] == {"true_count": 2, "false_count": 1}
    assert col(r, "i")["inferred_type"] == "integer" and col(r, "f")["inferred_type"] == "float"
    assert col(r, "t")["inferred_type"] == "datetime" and col(r, "t")["date"]["latest"].startswith("2024-03-01")
    late = col(r, "late")
    assert late["total_count"] == 3 and late["null_count"] == 2
    assert r["record_count"] == 3 and r["total_cells"] == 15


def test_integer_vs_float_inference_threshold() -> None:
    ints = [str(i) for i in range(98)] + ["1.5", "x"]
    assert col(profile(pd.DataFrame({"a": s(*ints)}), chunk=30), "a")["inferred_type"] == "integer"
    floats = [str(i + 0.5) for i in range(50)] + [str(i) for i in range(50)]
    assert col(profile(pd.DataFrame({"a": s(*floats)}), chunk=30), "a")["inferred_type"] == "float"


def test_duplicate_rows_and_distinct_counts_across_chunks() -> None:
    df = pd.DataFrame({"a": s("1", "2", "1", "1", None, None), "b": s("x", "y", "x", "z", None, None)})
    r = profile(df, chunk=2)
    assert r["duplicate_row_count"] == 2
    assert col(r, "a")["unique_count"] == 2 and col(r, "a")["duplicate_count"] == 2
    assert r["completeness_percentage"] == pytest.approx(100 * (1 - 4 / 12), abs=1e-3)


def test_distinct_and_frequency_caps_flag_approximation() -> None:
    df = pd.DataFrame({"a": s(*[str(i) for i in range(300)])})
    a = col(profile(df, chunk=50, max_distinct=100, max_freq_keys=100), "a")
    assert a["unique_exact"] is False and a["duplicate_count"] is None and a["frequency_exact"] is False


def test_detect_date_format_variants() -> None:
    assert detect_date_format(s("31/12/2024", "01/02/2024")) == "%d/%m/%Y"
    assert detect_date_format(s("2024-01-01T10:00:00", "2024-01-02T11:00:00")) == "%Y-%m-%dT%H:%M:%S"
    assert detect_date_format(s("hello", "world")) is None
    assert detect_date_format(s()) is None


def test_column_accumulator_mixed_kinds() -> None:
    acc = ColumnAccumulator("m", 0, ProfilerLimits())
    acc.update(pd.Series([1, 2]))
    acc.update(s("a", "b"))
    assert acc.native_kind == "text"


# ------------------------------------------------------------------------------------------- frames


def test_canonical_strings_cross_dtype_equality() -> None:
    a = canonical_strings(pd.Series([1, 2], dtype="int64")).tolist()
    b = canonical_strings(pd.Series([1.0, 2.0])).tolist()
    c = canonical_strings(pd.Series([1, "2"], dtype=object)).tolist()
    assert a == b == c == ["1", "2"]
    f = canonical_strings(pd.Series([1.5, None]))
    assert f.iloc[0] == "1.5" and pd.isna(f.iloc[1])
    assert canonical_strings(pd.Series([True, False])).tolist() == ["True", "False"]
    assert canonical_strings(pd.Series(pd.to_datetime(["2024-01-01"]))).iloc[0].startswith("2024-01-01T00:00:00")
    h1 = hash_values(pd.Series([1, 2], dtype="int64"))
    h2 = hash_values(pd.Series([1.0, 2.0]))
    assert (h1 == h2).all()


def test_to_numeric_and_preview() -> None:
    assert to_numeric(pd.Series([True])).isna().all()
    out = to_numeric(pd.Series(["1", " 2 ", "x", "inf", True], dtype=object))
    assert out.iloc[0] == 1 and out.iloc[1] == 2 and out.iloc[2:].isna().all()
    assert preview(None) is None and preview(float("nan")) is None
    assert preview("x" * 300).endswith("…") and len(preview("x" * 300)) == 201
