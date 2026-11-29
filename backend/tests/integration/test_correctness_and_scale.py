"""Correctness against labelled ground truth, cross-format consistency and the 100K-record target."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import func, select

from benchmarks.correctness import FILE_FOR_FORMAT, evaluate
from benchmarks.generate_dataset import generate, write_all
from benchmarks.workload import STANDARD_RULES, plan
from tests.conftest import upload


@pytest.mark.parametrize("fmt", ["csv", "json", "ndjson", "parquet"])
def test_labelled_precision_recall(labelled_dir: Path, fmt: str) -> None:
    report = evaluate(labelled_dir, fmt, chunk_size=3_000)
    assert report["record_count_matches"] and report["malformed_records"] == 0
    assert report["aggregate_rules_correct"]
    for r in report["per_rule"]:
        if r["scope"] != "RECORD":
            continue
        assert r["fn"] == 0, r  # every injected defect is detected
        assert r["fp"] == r["fp_documented_limitation"], r  # the only false positives are documented ones
    overall = report["overall"]
    assert overall["recall"] == 1.0
    assert overall["precision_excluding_documented_limitations"] == 1.0
    assert overall["fp_documented_limitation"] > 0  # the limitation is real and measured, not hidden


def test_results_identical_across_formats(labelled_dir: Path) -> None:
    reports = {f: evaluate(labelled_dir, f, chunk_size=7_000) for f in FILE_FOR_FORMAT}
    ref = reports["csv"]["per_rule"]
    for fmt, rep in reports.items():
        for a, b in zip(ref, rep["per_rule"], strict=True):
            assert {k: a.get(k) for k in ("tp", "fp", "fn", "failed_checks")} == {
                k: b.get(k) for k in ("tp", "fp", "fn", "failed_checks")
            }, fmt


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.parametrize("fmt", ["csv", "json", "parquet"])
def test_100k_records_end_to_end_persisted(client, tmp_path_factory, fmt: str) -> None:  # noqa: ANN001
    """TARGET A: 100,000 records through upload -> profile -> 21-rule validation -> PostgreSQL."""
    from app.db.models import ValidationIssue, ValidationJobRule
    from app.db.session import session_scope

    out = tmp_path_factory.mktemp(f"big_{fmt}")
    df, labels = generate(100_000)
    manifest = write_all(df, labels, out, formats=(fmt,))
    path = out / FILE_FOR_FORMAT[fmt]
    r = upload(client, path.read_bytes(), path.name, fmt)
    assert r.status_code == 201
    ds = client.get(f"/api/v1/datasets/{r.json()['dataset']['id']}").json()
    assert ds["status"] == "READY" and ds["record_count"] == 100_000 == manifest["records"]
    assert [c["name"] for c in ds["schema"]["columns"]] == manifest["columns"]
    assert ds["ingestion_report"]["malformed_count"] == 0

    job = client.post(f"/api/v1/datasets/{ds['id']}/validate", json={"rules": plan()}).json()
    job = client.get(f"/api/v1/validation-jobs/{job['id']}").json()
    assert job["status"] == "COMPLETED" and job["total_records"] == 100_000 == job["processed_records"]

    record_keys = {s["label"] for s in STANDARD_RULES if "expected_failed_checks" not in s}
    lab = pd.read_csv(out / manifest["labels_file"])
    expected_invalid = lab.loc[
        lab["rule_key"].isin(record_keys | {"LIMITATION:EMAIL_FORMAT:email"}), "row_reference"
    ].nunique()
    assert job["invalid_records"] == expected_invalid  # no silent record loss or double counting

    rules = {r["rule_index"]: r for r in client.get(f"/api/v1/validation-jobs/{job['id']}/rules").json()}
    with session_scope() as db:
        persisted = db.scalar(
            select(func.count()).select_from(ValidationIssue).where(ValidationIssue.validation_job_id == job["id"])
        )
        assert db.scalar(
            select(func.count()).select_from(ValidationJobRule).where(ValidationJobRule.validation_job_id == job["id"])
        ) == len(STANDARD_RULES)
    assert persisted == sum(min(r["failed_count"], 5_000) for r in rules.values())
    for i, spec in enumerate(STANDARD_RULES):
        if "expected_failed_checks" in spec:
            assert rules[i]["failed_count"] == spec["expected_failed_checks"]
        elif spec["label"] == "EMAIL_FORMAT:email":
            assert (
                rules[i]["failed_count"]
                == manifest["label_counts"][spec["label"]] + manifest["label_counts"]["LIMITATION:EMAIL_FORMAT:email"]
            )
        else:
            assert rules[i]["failed_count"] == manifest["label_counts"][spec["label"]], spec["label"]
    report = client.get(f"/api/v1/validation-jobs/{job['id']}/report").json()
    assert report["records"]["evaluated"] == 100_000
    assert json.dumps(report)  # serialisable
