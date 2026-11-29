"""Engine behaviour (interactions, determinism, control) and the quality scoring model."""

from __future__ import annotations

import pandas as pd
import pytest

from app.core.errors import JobCancelledError, ProcessingTimeoutError, ValidationConfigError
from app.validation.base import DatasetContext
from app.validation.engine import ValidationEngine
from app.validation.registry import build_rule
from app.validation.scoring import DEFAULT_WEIGHTS, compute_quality_score, validate_weights
from tests.helpers import FrameReader, run_rules, s

DF = pd.DataFrame(
    {
        "id": s("1", "2", "2", "4", "5", "6"),
        "email": s("a@b.co", "bad", "bad", None, "c@d.io", "e@f.org"),
        "age": s("30", "-1", "-1", "40", "x", "50"),
    }
)
SPECS = [
    ("UNIQUE_COLUMN", {"column": "id"}),
    ("EMAIL_FORMAT", {"column": "email"}),
    ("NUMERIC_MIN_MAX", {"column": "age", "min": 0, "max": 120}),
    ("REQUIRED_NOT_NULL", {"column": "email"}),
    ("REQUIRED_COLUMNS", {"columns": ["id", "email", "age", "missing"]}),
]


def test_unique_invalid_records_not_double_counted() -> None:
    r = run_rules(DF, SPECS, chunk_size=2)
    # row1: email+age; row2: unique+email+age; row3: null email; row4: age 'x'
    assert r.result.invalid_records == 4
    assert r.result.total_violations == 1 + 2 + 3 + 1
    assert r.result.valid_records == 2
    assert r.result.dimension_failing_records == {
        "completeness": 1,
        "uniqueness": 1,
        "validity": 3,
        "consistency": 0,
        "schema_compliance": 0,
    }
    inv = pd.concat(r.sink.invalid)
    row2 = inv[inv["row_reference"] == 2].iloc[0]
    assert row2["violation_count"] == 3 and row2["violated_rules"] == "UNIQUE_COLUMN|EMAIL_FORMAT|NUMERIC_MIN_MAX"


@pytest.mark.parametrize("chunk", [1, 2, 4, 100])
def test_results_independent_of_chunk_size(chunk: int) -> None:
    base = run_rules(DF, SPECS, chunk_size=3)
    other = run_rules(DF, SPECS, chunk_size=chunk)
    assert other.result.invalid_records == base.result.invalid_records
    for a, b in zip(base.result.rule_results, other.result.rule_results, strict=True):
        assert (a.evaluated, a.failed, a.skipped) == (b.evaluated, b.failed, b.skipped)
        assert [i["row_reference"] for i in a.issues] == [i["row_reference"] for i in b.issues]


def test_column_projection_and_dataset_only_plan() -> None:
    r = run_rules(DF, [("EMAIL_FORMAT", {"column": "email"})])
    assert r.result.columns_read == ["email"]
    only_schema = run_rules(DF, [("REQUIRED_COLUMNS", {"columns": ["id"]})])
    assert only_schema.result.chunks == 0 and only_schema.result.total_records == len(DF)


def test_issue_cap_keeps_exact_counts() -> None:
    df = pd.DataFrame({"e": s(*["bad"] * 50)})
    r = run_rules(df, [("EMAIL_FORMAT", {"column": "e"})], chunk_size=7, max_issues=10)
    assert r.rule.failed == 50 and len(r.rule.issues) == 10
    summ = r.rule.summary(10)
    assert summ["issues_truncated"] is True and summ["failure_rate"] == 1.0
    assert len(pd.concat(r.sink.issues)) == 50  # the artifact stream is complete


def _engine(**kw) -> ValidationEngine:  # noqa: ANN003
    rules = [build_rule("EMAIL_FORMAT", {"column": "email"})]
    return ValidationEngine(FrameReader(DF), rules, DatasetContext(columns=list(DF.columns)), chunk_size=1, **kw)


def test_cancellation_and_timeout_and_progress() -> None:
    seen: list[int] = []
    _engine(progress=seen.append).run()
    assert seen == [1, 2, 3, 4, 5, 6]
    with pytest.raises(JobCancelledError):
        _engine(should_cancel=lambda: True).run()
    with pytest.raises(ProcessingTimeoutError):
        _engine(timeout_s=-1).run()


def test_engine_rejects_wrong_mask_shape() -> None:
    rule = build_rule("EMAIL_FORMAT", {"column": "email"})
    original = rule.evaluate

    def broken(df):  # noqa: ANN001, ANN202
        out = original(df)
        out.failed = out.failed[:-1]
        return out

    rule.evaluate = broken  # type: ignore[method-assign]
    eng = ValidationEngine(FrameReader(DF), [rule], DatasetContext(columns=list(DF.columns)), chunk_size=3)
    with pytest.raises(RuntimeError, match="wrong shape"):
        eng.run()


# ------------------------------------------------------------------------------------------ scoring


def _summary(code: str, dim: str, scope: str, evaluated: int, passed: int, failed: int) -> dict:
    return {
        "rule_code": code,
        "rule_index": 0,
        "dimension": dim,
        "scope": scope,
        "status": "COMPLETED",
        "evaluated_count": evaluated,
        "passed_count": passed,
        "failed_count": failed,
    }


def test_score_components_and_weight_renormalisation() -> None:
    summaries = [
        _summary("EMAIL_FORMAT", "validity", "RECORD", 100, 90, 10),
        _summary("REQUIRED_COLUMNS", "schema_compliance", "DATASET", 4, 3, 1),
        _summary("MISSING_VALUE_THRESHOLD", "completeness", "COLUMN", 1, 1, 0),
    ]
    score = compute_quality_score(
        total_records=100,
        dimension_failing_records={"validity": 10},
        rule_summaries=summaries,
        missing_cells=50,
        total_cells=1000,
        weights=dict(DEFAULT_WEIGHTS),
    )
    d = score["dimensions"]
    assert d["validity"]["score"] == 90.0
    assert d["schema_compliance"]["score"] == 75.0
    assert d["completeness"]["score"] == pytest.approx((100.0 + 95.0) / 2)
    assert d["uniqueness"]["assessed"] is False and d["consistency"]["assessed"] is False
    total_w = 0.25 + 0.30 + 0.15
    expected = (97.5 * 0.25 + 90 * 0.30 + 75 * 0.15) / total_w
    assert score["overall_score"] == pytest.approx(expected, abs=1e-3)
    assert sum(v["effective_weight"] for v in d.values()) == pytest.approx(1.0)


def test_score_single_dimension_and_zero_weight() -> None:
    summaries = [_summary("UNIQUE_COLUMN", "uniqueness", "RECORD", 10, 8, 2)]
    w = validate_weights(
        {"uniqueness": 1.0, "completeness": 0, "validity": 0, "consistency": 0, "schema_compliance": 0}
    )
    score = compute_quality_score(
        total_records=10,
        dimension_failing_records={"uniqueness": 2},
        rule_summaries=summaries,
        missing_cells=0,
        total_cells=30,
        weights=w,
    )
    assert score["overall_score"] == 80.0
    assert score["dimensions"]["completeness"]["effective_weight"] == 0.0


def test_score_no_records_no_rules() -> None:
    score = compute_quality_score(
        total_records=0,
        dimension_failing_records={},
        rule_summaries=[],
        missing_cells=None,
        total_cells=None,
        weights=dict(DEFAULT_WEIGHTS),
    )
    assert score["overall_score"] is None


@pytest.mark.parametrize("weights", [{"bogus": 1}, {"validity": -1}, {k: 0 for k in DEFAULT_WEIGHTS}])
def test_invalid_weights(weights: dict) -> None:
    with pytest.raises(ValidationConfigError):
        validate_weights(weights)
