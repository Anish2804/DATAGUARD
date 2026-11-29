"""Validation jobs, issues, reports, exports, baselines, cleaning, metrics and job idempotency."""

from __future__ import annotations

import io
import json
import uuid
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest
from sqlalchemy import func, select

from benchmarks.workload import plan
from tests.conftest import csv_bytes, upload

pytestmark = pytest.mark.integration


@pytest.fixture
def dataset(client, small_customer) -> str:  # noqa: ANN001
    df, _ = small_customer
    r = upload(client, csv_bytes(df), "customer_data.csv", "csv")
    assert r.status_code == 201
    return r.json()["dataset"]["id"]


@pytest.fixture
def job(client, dataset) -> dict:  # noqa: ANN001
    r = client.post(f"/api/v1/datasets/{dataset}/validate", json={"rules": plan()})
    assert r.status_code == 202, r.text
    return client.get(f"/api/v1/validation-jobs/{r.json()['id']}").json()


def test_validation_job_completes_with_consistent_counts(client, job, small_customer) -> None:  # noqa: ANN001
    df, labels = small_customer
    assert job["status"] == "COMPLETED" and job["error_message"] is None
    assert job["total_records"] == len(df) == job["processed_records"] and job["progress_percent"] == 100.0
    assert job["valid_records"] + job["invalid_records"] == job["total_records"]
    assert job["total_violations"] >= job["invalid_records"] > 0
    assert 0 < job["quality_score"] < 100
    assert {a["artifact_type"] for a in job["artifacts"]} == {
        "invalid_records_csv",
        "issues_csv",
        "quality_report_json",
    }
    rules = client.get(f"/api/v1/validation-jobs/{job['id']}/rules").json()
    assert len(rules) == 21 and all(r["status"] == "COMPLETED" for r in rules)
    by = {(r["rule_code"], r["configuration"].get("column")): r for r in rules}
    email = by[("EMAIL_FORMAT", "email")]
    expected = int(labels["EMAIL_FORMAT:email"].sum() + labels["LIMITATION:EMAIL_FORMAT:email"].sum())
    assert email["failed_count"] == expected
    assert email["evaluated_count"] + email["skipped_count"] == len(df)
    assert email["passed_count"] == email["evaluated_count"] - email["failed_count"]


def test_issues_filters_search_pagination(client, job) -> None:  # noqa: ANN001
    base = f"/api/v1/validation-jobs/{job['id']}/issues"
    all_ = client.get(base, params={"page_size": 500}).json()
    assert all_["total"] == job["total_violations"] + 1  # + 1 failed aggregate check (distribution max)
    em = client.get(base, params={"rule_code": "EMAIL_FORMAT", "page_size": 5}).json()
    assert len(em["items"]) == 5 and all(i["rule_code"] == "EMAIL_FORMAT" for i in em["items"])
    p2 = client.get(base, params={"rule_code": "EMAIL_FORMAT", "page_size": 5, "page": 2}).json()
    assert {i["id"] for i in p2["items"]}.isdisjoint({i["id"] for i in em["items"]})
    col = client.get(base, params={"column": "age"}).json()
    assert col["total"] > 0 and all(i["column_name"] == "age" for i in col["items"])
    srch = client.get(base, params={"search": "missing '@'"}).json()
    assert srch["total"] > 0 and all("missing '@'" in i["error_message"] for i in srch["items"])
    row = em["items"][0]["row_reference"]
    by_row = client.get(base, params={"row_reference": row}).json()
    assert all(i["row_reference"] == row for i in by_row["items"])
    sev = client.get(base, params={"severity": "warning"}).json()
    assert all(i["severity"] == "warning" for i in sev["items"])


def test_report_exports_and_artifact_download(client, job) -> None:  # noqa: ANN001
    jid = job["id"]
    rep = client.get(f"/api/v1/validation-jobs/{jid}/report").json()
    assert rep["records"]["invalid"] == job["invalid_records"]
    assert rep["quality_score"]["overall_score"] == job["quality_score"]
    assert set(rep["quality_score"]["dimensions"]) == {
        "completeness",
        "uniqueness",
        "validity",
        "consistency",
        "schema_compliance",
    }
    assert rep["recommendations"] and rep["performance"]["throughput_records_per_second"] > 0
    csv = client.get(f"/api/v1/validation-jobs/{jid}/export", params={"kind": "invalid_records"})
    inv = pd.read_csv(io.BytesIO(csv.content))
    assert len(inv) == job["invalid_records"] and inv["row_reference"].is_unique
    assert {"violation_count", "violated_rules", "email"} <= set(inv.columns)
    issues = pd.read_csv(
        io.BytesIO(client.get(f"/api/v1/validation-jobs/{jid}/export", params={"kind": "issues"}).content)
    )
    assert len(issues) == job["total_violations"]
    js = client.get(f"/api/v1/validation-jobs/{jid}/export", params={"format": "json"})
    assert len(json.loads(js.content)) == job["invalid_records"]
    again = client.get(f"/api/v1/validation-jobs/{jid}/export", params={"format": "json"})
    assert again.status_code == 200  # cached JSON artifact reused
    art = next(a for a in job["artifacts"] if a["artifact_type"] == "quality_report_json")
    dl = client.get(f"/api/v1/artifacts/{art['id']}/download")
    assert dl.status_code == 200 and json.loads(dl.content)["job_id"] == jid
    listing = client.get("/api/v1/validation-jobs", params={"dataset_id": job["dataset_id"], "status": "COMPLETED"})
    assert listing.json()["total"] == 1


def test_validation_request_errors(client, dataset) -> None:  # noqa: ANN001
    url = f"/api/v1/datasets/{dataset}/validate"
    cases = [
        ({"rules": [{"rule_code": "EMAIL_FORMAT", "config": {"column": "nope"}}]}, 422, "invalid_configuration"),
        ({"rules": [{"rule_code": "EMAIL_FORMAT", "config": {}}]}, 422, "invalid_configuration"),
        ({"rules": [{"rule_code": "NOPE"}]}, 404, "not_found"),
        ({"rules": []}, 422, "request_validation_error"),
        (
            {"rules": [{"rule_code": "EMAIL_FORMAT", "config": {"column": "email"}}], "score_weights": {"x": 1}},
            422,
            "invalid_configuration",
        ),
        (
            {"rules": [{"rule_code": "SCHEMA_DRIFT", "config": {"baseline_id": str(uuid.uuid4())}}]},
            422,
            "invalid_configuration",
        ),
    ]
    for body, status, code in cases:
        r = client.post(url, json=body)
        assert r.status_code == status and r.json()["error"]["code"] == code, (body, r.text)
    missing = client.post(url, json=cases[0][0]).json()["error"]
    assert missing["details"]["missing_columns"] == ["nope"]


def test_validation_requires_profiled_dataset_and_cancellation(client, dataset) -> None:  # noqa: ANN001
    from app.core.config import get_settings
    from app.db.models import Dataset, DatasetStatus
    from app.db.session import session_scope
    from app.services.validation import create_validation_job

    rules = [{"rule_code": "EMAIL_FORMAT", "config": {"column": "email"}}]
    with session_scope() as db:
        job = create_validation_job(db, get_settings(), uuid.UUID(dataset), rules, None, None)
        jid = job.id
    c = client.post(f"/api/v1/validation-jobs/{jid}/cancel")
    assert c.status_code == 200 and c.json()["status"] == "CANCELLED"
    assert client.post(f"/api/v1/validation-jobs/{jid}/cancel").status_code == 409
    assert client.get(f"/api/v1/validation-jobs/{jid}/report").status_code == 409
    with session_scope() as db:
        db.get(Dataset, uuid.UUID(dataset)).status = DatasetStatus.PROFILING
    r = client.post(f"/api/v1/datasets/{dataset}/validate", json={"rules": rules})
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"


def test_running_job_cancel_request_is_honoured(client, dataset) -> None:  # noqa: ANN001
    from app.core.config import get_settings
    from app.db.models import JobStatus, ValidationJob
    from app.db.session import session_scope
    from app.services import validation as svc

    with session_scope() as db:
        jid = svc.create_validation_job(
            db,
            get_settings(),
            uuid.UUID(dataset),
            [{"rule_code": "EMAIL_FORMAT", "config": {"column": "email"}}],
            None,
            500,
        ).id
    original = svc._progress_callbacks

    def cancelling(job_id):  # noqa: ANN001, ANN202
        progress, should_cancel = original(job_id)

        def progress_and_cancel(n: int) -> None:
            with session_scope() as db:
                db.get(ValidationJob, job_id).status = JobStatus.CANCEL_REQUESTED
            progress(n)

        return progress_and_cancel, should_cancel

    svc._progress_callbacks = cancelling
    try:
        assert svc.run_validation(jid) == "cancelled"
    finally:
        svc._progress_callbacks = original
    j = client.get(f"/api/v1/validation-jobs/{jid}").json()
    assert j["status"] == "CANCELLED" and j["artifacts"] == []
    assert client.get(f"/api/v1/datasets/{dataset}").json()["status"] == "READY"


def test_redelivery_is_idempotent(client, job) -> None:  # noqa: ANN001
    from app.db.models import JobStatus, ValidationIssue, ValidationJob, ValidationJobRule
    from app.db.session import session_scope
    from app.services.validation import run_validation

    jid = uuid.UUID(job["id"])
    assert run_validation(jid) == "skipped"  # duplicate delivery of a finished job
    assert run_validation(uuid.uuid4()) == "missing"
    with session_scope() as db:
        j = db.get(ValidationJob, jid)
        j.status = JobStatus.RUNNING
        j.started_at = datetime.now(UTC)
    assert run_validation(jid) == "skipped"  # actively running elsewhere
    with session_scope() as db:
        db.get(ValidationJob, jid).started_at = datetime.now(UTC) - timedelta(days=1)
    assert run_validation(jid) == "completed"  # stale run is taken over and results replaced
    with session_scope() as db:
        n_issues = db.scalar(
            select(func.count()).select_from(ValidationIssue).where(ValidationIssue.validation_job_id == jid)
        )
        n_rules = db.scalar(
            select(func.count()).select_from(ValidationJobRule).where(ValidationJobRule.validation_job_id == jid)
        )
        j = db.get(ValidationJob, jid)
        assert j.attempts == 2 and j.invalid_records == job["invalid_records"]
    assert n_issues == job["total_violations"] + 1 and n_rules == 21
    messages = [e["message"] for e in client.get(f"/api/v1/jobs/{jid}/logs").json()]
    assert messages[0] == "validation started" and messages.count("validation completed") == 2
    assert sum(m.startswith("delivery skipped") for m in messages) == 2
    assert len(client.get(f"/api/v1/validation-jobs/{jid}").json()["artifacts"]) == 3


def test_failed_validation_is_persisted(client, dataset, settings) -> None:  # noqa: ANN001
    from app.db.models import Dataset
    from app.db.session import session_scope

    r = client.post(
        f"/api/v1/datasets/{dataset}/validate",
        json={"rules": [{"rule_code": "EMAIL_FORMAT", "config": {"column": "email"}}]},
    )
    with session_scope() as db:
        ds = db.get(Dataset, uuid.UUID(dataset))
        (settings.storage_dir / ds.storage_filename).unlink()
    r = client.post(
        f"/api/v1/datasets/{dataset}/validate",
        json={"rules": [{"rule_code": "EMAIL_FORMAT", "config": {"column": "email"}}]},
    )
    j = client.get(f"/api/v1/validation-jobs/{r.json()['id']}").json()
    assert j["status"] == "FAILED" and j["error_message"] == "Internal error during validation"
    assert client.get("/api/v1/metrics/summary").json()["failed_validations"] == 1


def test_schema_baselines_and_drift(client, dataset, small_customer) -> None:  # noqa: ANN001
    df, _ = small_customer
    b1 = client.post(f"/api/v1/datasets/{dataset}/schema-baselines", json={"dataset_name": "customers"}).json()
    b2 = client.post(f"/api/v1/datasets/{dataset}/schema-baselines", json={"dataset_name": "customers"}).json()
    assert (b1["version"], b2["version"]) == (1, 2) and b2["is_active"]
    listing = client.get("/api/v1/schema-baselines", params={"dataset_name": "customers"}).json()
    assert listing["total"] == 2 and [b["is_active"] for b in listing["items"]] == [True, False]
    assert client.get(f"/api/v1/schema-baselines/{b1['id']}").json()["is_active"] is False

    v2 = df.rename(columns={"phone": "phone_number"}).assign(loyalty_tier="gold")
    v2["age"] = pd.to_numeric(v2["age"], errors="coerce") + 0.5
    ds2 = upload(client, csv_bytes(v2), "customers_v2.csv").json()["dataset"]["id"]
    diff = client.post(f"/api/v1/datasets/{ds2}/schema-diff", json={"dataset_name": "customers"}).json()
    assert diff["added_columns"] == ["phone_number", "loyalty_tier"] and diff["removed_columns"] == ["phone"]
    assert {t["column"] for t in diff["type_changes"]} == {"age"}
    assert diff["has_drift"] and diff["baseline"]["version"] == 2
    same = client.post(f"/api/v1/datasets/{dataset}/schema-diff", json={"baseline_id": b1["id"]}).json()
    assert same["has_drift"] is False
    assert client.post(f"/api/v1/datasets/{ds2}/schema-diff").status_code == 404  # no baseline "customers_v2"
    rule = {"rule_code": "SCHEMA_DRIFT", "config": {"baseline_id": b2["id"]}}
    vj = client.post(f"/api/v1/datasets/{ds2}/validate", json={"rules": [rule]}).json()
    rr = client.get(f"/api/v1/validation-jobs/{vj['id']}/rules").json()[0]
    assert rr["failed_count"] == 4  # phone removed, phone_number added, loyalty_tier added, age type
    accept = client.post(f"/api/v1/datasets/{ds2}/schema-baselines", json={"dataset_name": "customers"}).json()
    assert accept["version"] == 3
    assert (
        client.post(f"/api/v1/datasets/{ds2}/schema-diff", json={"dataset_name": "customers"}).json()["has_drift"]
        is False
    )


def test_cleaning_job_produces_new_artifact_and_keeps_original(client, job, dataset, settings) -> None:  # noqa: ANN001
    body = {
        "operations": [
            {"type": "filter_invalid_rows", "validation_job_id": job["id"]},
            {"type": "remove_duplicates"},
            {"type": "normalize_whitespace"},
            {"type": "fill_nulls", "column": "phone", "strategy": "constant", "value": "unknown"},
        ],
        "output_format": "parquet",
    }
    original = client.get(f"/api/v1/datasets/{dataset}/download").content
    r = client.post(f"/api/v1/datasets/{dataset}/clean", json=body)
    assert r.status_code == 202, r.text
    pj = client.get(f"/api/v1/processing-jobs/{r.json()['id']}").json()
    assert pj["status"] == "COMPLETED", pj
    assert pj["result"]["rows_out"] == job["valid_records"]  # invalid rows (incl. duplicates) removed
    assert pj["result"]["original_dataset_unchanged"] is True
    art = pj["artifacts"][0]
    import pyarrow.parquet as pq

    out = pq.read_table(io.BytesIO(client.get(f"/api/v1/artifacts/{art['id']}/download").content))
    assert out.num_rows == job["valid_records"]
    assert client.get(f"/api/v1/datasets/{dataset}/download").content == original
    bad = client.post(f"/api/v1/datasets/{dataset}/clean", json={"operations": [{"type": "explode"}]})
    assert bad.status_code == 422
    bad2 = client.post(
        f"/api/v1/datasets/{dataset}/clean",
        json={"operations": [{"type": "filter_invalid_rows", "validation_job_id": str(uuid.uuid4())}]},
    )
    assert bad2.status_code == 422
    bad3 = client.post(
        f"/api/v1/datasets/{dataset}/clean",
        json={"operations": [{"type": "fill_nulls", "column": "nope", "strategy": "mode"}]},
    )
    assert bad3.status_code == 422
    failing = client.post(
        f"/api/v1/datasets/{dataset}/clean",
        json={"operations": [{"type": "fill_nulls", "column": "email", "strategy": "mean"}]},
    )
    assert client.get(f"/api/v1/processing-jobs/{failing.json()['id']}").json()["status"] == "FAILED"
    hist = client.get(f"/api/v1/datasets/{dataset}/history").json()
    assert {h["job_type"] for h in hist} == {"profiling", "validation", "cleaning"}


def test_delete_blocked_while_job_pending(client, dataset) -> None:  # noqa: ANN001
    from app.core.config import get_settings
    from app.db.session import session_scope
    from app.services.validation import create_validation_job

    with session_scope() as db:
        create_validation_job(
            db,
            get_settings(),
            uuid.UUID(dataset),
            [{"rule_code": "EMAIL_FORMAT", "config": {"column": "email"}}],
            None,
            None,
        )
    r = client.delete(f"/api/v1/datasets/{dataset}")
    assert r.status_code == 409


def test_metrics_endpoints_use_real_data(client, job) -> None:  # noqa: ANN001
    s = client.get("/api/v1/metrics/summary").json()
    assert s["total_datasets"] == 1 and s["validation_jobs"] == 1 and s["total_records_validated"] == 2000
    assert s["average_quality_score"] == pytest.approx(job["quality_score"], abs=0.01)
    assert s["recent_validation_jobs"][0]["id"] == job["id"]
    q = client.get("/api/v1/metrics/quality").json()
    assert q["quality_trend"][0]["quality_score"] == pytest.approx(job["quality_score"])
    assert q["failures_by_category"]["format"] > 0 and q["failures_by_dimension"]["validity"] > 0
    p = client.get("/api/v1/metrics/performance").json()
    assert p["targets"]["throughput_records_per_second"] == 10_000
    assert p["job_history"][0]["records"] == 2000 and p["job_history"][0]["active_rules"] == 21
    assert p["environment"]["cpu_count_logical"] >= 1
    prom = client.get("/api/v1/metrics").text
    for name in (
        "dataguard_datasets_uploaded_total",
        "dataguard_records_processed_total",
        "dataguard_validation_jobs_total",
        "dataguard_validation_failures_total",
        "dataguard_processing_duration_seconds",
        "dataguard_records_per_second",
        "dataguard_active_jobs",
        "dataguard_processing_memory_bytes",
        "dataguard_rule_execution_duration_seconds",
    ):
        assert name in prom
    rules = client.get("/api/v1/validation-rules").json()
    assert len(rules) == 21
    assert {
        r["rule_code"] for r in client.get("/api/v1/validation-rules", params={"dimension": "uniqueness"}).json()
    } == {"UNIQUE_COLUMN", "COMPOSITE_UNIQUENESS", "DUPLICATE_ROW"}
    assert client.get("/api/v1/validation-rules", params={"category": "format"}).json()
    assert client.get("/api/v1/validation-rules/EMAIL_FORMAT").json()["scope"] == "RECORD"


def test_celery_dispatch_sends_only_job_id(monkeypatch, settings, dataset) -> None:  # noqa: ANN001
    from app.services import dispatch as dispatch_mod
    from app.workers.celery_app import celery_app

    sent: list[tuple] = []
    monkeypatch.setattr(settings, "task_execution_mode", "celery")
    monkeypatch.setattr(celery_app, "send_task", lambda name, args: sent.append((name, args)))
    jid = uuid.uuid4()
    dispatch_mod.dispatch("validate", jid)
    assert sent == [("dataguard.validate", [str(jid)])]


def test_celery_tasks_call_services(client, dataset) -> None:  # noqa: ANN001
    from app.workers import tasks

    assert tasks.validate_task.run(str(uuid.uuid4())) == "missing"
    assert tasks.profile_task.run(str(uuid.uuid4())) == "missing"
    assert tasks.clean_task.run(str(uuid.uuid4())) == "missing"
    assert set(tasks.cleanup_task.run()) == {"artifacts_removed", "temp_files_removed"}


def test_artifact_retention_cleanup(client, job, settings) -> None:  # noqa: ANN001
    from app.db.models import ProcessingArtifact
    from app.db.session import session_scope
    from app.services.maintenance import cleanup_expired

    with session_scope() as db:
        for a in db.execute(select(ProcessingArtifact)).scalars():
            a.created_at = datetime.now(UTC) - timedelta(days=settings.artifact_retention_days + 1)
    stale = settings.tmp_dir / "old.part"
    stale.write_text("x")
    import os

    os.utime(stale, (0, 0))
    out = cleanup_expired()
    assert out == {"artifacts_removed": 3, "temp_files_removed": 1}
    art = job["artifacts"][0]
    assert client.get(f"/api/v1/artifacts/{art['id']}/download").status_code == 404
