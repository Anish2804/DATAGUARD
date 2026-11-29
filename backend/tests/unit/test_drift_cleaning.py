"""Schema diff and the cleaning pipeline."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest
from pydantic import ValidationError

from app.cleaning.cleaner import Cleaner, CleaningPlan, OutputWriter
from app.schema_drift.diff import compare_schemas, schema_from_profile
from app.services.artifacts import csv_safe, csv_to_json_array
from tests.helpers import s

BASE = {
    "columns": [
        {"name": "id", "type": "integer", "nullable": False, "position": 0},
        {"name": "phone", "type": "string", "nullable": True, "position": 1},
        {"name": "age", "type": "integer", "nullable": True, "position": 2},
        {"name": "email", "type": "string", "nullable": True, "position": 3},
    ]
}


def test_schema_diff_detects_every_change_kind() -> None:
    cur = {
        "columns": [
            {"name": "id", "type": "integer", "nullable": True, "position": 0},
            {"name": "phone_number", "type": "string", "nullable": True, "position": 1},
            {"name": "age", "type": "float", "nullable": True, "position": 2},
            {"name": "email", "type": "string", "nullable": False, "position": 3},
            {"name": "tier", "type": "categorical", "nullable": True, "position": 4},
        ]
    }
    d = compare_schemas(BASE, cur)
    assert d["added_columns"] == ["phone_number", "tier"] and d["removed_columns"] == ["phone"]
    assert d["type_changes"] == [{"column": "age", "from": "integer", "to": "float", "compatible": True}]
    dirs = {c["column"]: c["direction"] for c in d["nullability_changes"]}
    assert dirs == {"id": "required_to_nullable", "email": "nullable_to_required"}
    # Rename is only a candidate with evidence — never applied automatically.
    assert d["rename_candidates"][0]["from"] == "phone" and d["rename_candidates"][0]["to"] == "phone_number"
    assert d["rename_candidates"][0]["confidence"] == "medium"  # name similarity 0.59 < 0.6
    assert set(d["rename_candidates"][0]["evidence"]) == {"same_type", "same_position"}
    assert "phone" in d["removed_columns"]
    assert d["has_drift"] is True


def test_schema_diff_identical_and_profile_conversion() -> None:
    assert compare_schemas(BASE, BASE)["has_drift"] is False
    prof = {"columns": [{"name": "a", "inferred_type": "integer", "null_count": 0, "position": 0}]}
    assert schema_from_profile(prof) == {
        "columns": [{"name": "a", "type": "integer", "nullable": False, "position": 0}]
    }


# ------------------------------------------------------------------------------------------ cleaning

STATS = {
    "age": {"numeric": {"mean": 40.0, "median": 35.0}, "top_values": [{"value": "30", "count": 3}]},
    "city": {"top_values": [{"value": "Paris", "count": 2}]},
}


def frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "name": s(" Ann  Lee ", "Bob", "Bob", None, "Cy"),
            "age": s("30", None, None, "x", "41.0"),
            "city": s("Paris", None, None, "Rome", None),
            "when": s("01/02/2024", "2024-03-04", "2024-03-04", "bad", None),
        }
    )


def run_plan(
    ops: list[dict], df: pd.DataFrame | None = None, invalid: dict | None = None, chunk: int = 2
) -> tuple[pd.DataFrame, Cleaner]:
    df = frame() if df is None else df
    c = Cleaner(CleaningPlan.model_validate({"operations": ops}), list(df.columns), STATS, invalid)
    parts = [c.apply(df.iloc[i : i + chunk]) for i in range(0, len(df), chunk)]
    return pd.concat(parts), c


def test_remove_duplicates_across_chunks_and_subset() -> None:
    out, c = run_plan([{"type": "remove_duplicates"}], chunk=2)
    assert out.index.tolist() == [0, 1, 3, 4] and c.counters[0]["rows_affected"] == 1
    out2, _ = run_plan([{"type": "remove_duplicates", "columns": ["city"]}])
    assert out2.index.tolist() == [0, 1, 3]


@pytest.mark.parametrize(
    ("strategy", "value", "expected"),
    [("mean", None, 40.0), ("median", None, 35.0), ("mode", None, "30"), ("constant", 0, 0)],
)
def test_fill_nulls_strategies(strategy: str, value: object, expected: object) -> None:
    op = {"type": "fill_nulls", "column": "age", "strategy": strategy}
    if value is not None:
        op["value"] = value
    out, c = run_plan([op])
    assert out["age"].iloc[1] == expected and c.counters[0]["cells_changed"] == 2


def test_fill_errors() -> None:
    with pytest.raises(ValidationError):
        CleaningPlan.model_validate({"operations": [{"type": "fill_nulls", "column": "a", "strategy": "constant"}]})
    with pytest.raises(ValueError, match="numeric profile"):
        run_plan([{"type": "fill_nulls", "column": "city", "strategy": "mean"}])


def test_whitespace_type_conversion_dates_and_filter() -> None:
    out, c = run_plan(
        [
            {"type": "normalize_whitespace", "columns": ["name"]},
            {"type": "convert_type", "column": "age", "to": "integer"},
            {
                "type": "standardize_dates",
                "column": "when",
                "input_formats": ["%d/%m/%Y", "%Y-%m-%d"],
                "output_format": "%Y-%m-%d",
            },
            {"type": "filter_invalid_rows", "validation_job_id": "j1"},
        ],
        invalid={"j1": np.array([2])},
    )
    assert out["name"].iloc[0] == "Ann Lee"
    assert out["age"].tolist()[0] == 30 and pd.isna(out["age"].iloc[2]) and out["age"].iloc[3] == 41
    assert c.counters[1]["conversion_failures_set_null"] == 1
    assert out["when"].tolist()[:2] == ["2024-02-01", "2024-03-04"] and out["when"].iloc[2] == "bad"
    assert c.counters[2]["unparseable_left_unchanged"] == 1
    assert 2 not in out.index and c.counters[3]["rows_affected"] == 1


def test_convert_boolean_float_string() -> None:
    df = pd.DataFrame({"b": s("yes", "0", "maybe"), "f": s("1.5", "x", None), "n": [1, 2, 3]})
    out, c = run_plan(
        [
            {"type": "convert_type", "column": "b", "to": "boolean"},
            {"type": "convert_type", "column": "f", "to": "float"},
            {"type": "convert_type", "column": "n", "to": "string"},
        ],
        df=df,
        chunk=10,
    )
    assert out["b"].tolist()[:2] == [True, False] and pd.isna(out["b"].iloc[2])
    assert out["f"].iloc[0] == 1.5 and out["n"].tolist() == ["1", "2", "3"]


@pytest.mark.parametrize("fmt", ["csv", "parquet", "json"])
def test_output_writer_formats(tmp_path: Path, fmt: str) -> None:
    p = tmp_path / f"out.{fmt}"
    w = OutputWriter(p, fmt)
    w.write(pd.DataFrame({"a": [1, 2], "b": pd.Series(["x", None], dtype=object)}))
    w.write(pd.DataFrame({"a": [3], "b": pd.Series(["z"], dtype=object)}))
    w.close(["a", "b"])
    if fmt == "csv":
        assert len(pd.read_csv(p)) == 3
    elif fmt == "parquet":
        assert pq.read_table(p).num_rows == 3
    else:
        assert [r["a"] for r in json.loads(p.read_text())] == [1, 2, 3]


@pytest.mark.parametrize("fmt", ["csv", "parquet", "json"])
def test_output_writer_empty(tmp_path: Path, fmt: str) -> None:
    p = tmp_path / f"empty.{fmt}"
    w = OutputWriter(p, fmt)
    w.close(["a"])
    assert p.exists()


def test_csv_safe_and_json_conversion(tmp_path: Path) -> None:
    df = pd.DataFrame({"v": s("=SUM(A1)", "@cmd", "-5", "+1", "-abc", "ok", None), "n": [1, 2, 3, 4, 5, 6, 7]})
    out = csv_safe(df)
    assert out["v"].tolist()[:6] == ["'=SUM(A1)", "'@cmd", "-5", "+1", "'-abc", "ok"]
    src = tmp_path / "x.csv"
    out.to_csv(src, index=False)
    dest = tmp_path / "x.json"
    assert csv_to_json_array(src, dest, chunk_size=2) == 7
    assert json.loads(dest.read_text())[0]["v"] == "'=SUM(A1)"
