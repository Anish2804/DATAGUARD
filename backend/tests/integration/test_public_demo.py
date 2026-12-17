"""Public demo mode: visitor isolation, shared samples, limits and the single-container frontend."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import demo
from app.core.config import Settings
from app.db.session import get_engine
from tests.conftest import upload

pytestmark = pytest.mark.integration
CSV = b"id,email\n1,a@b.co\n2,bad\n3,c@d.io\n"
RULES = {"rules": [{"rule_code": "EMAIL_FORMAT", "config": {"column": "email"}}]}


@pytest.fixture
def visitors(client, settings, monkeypatch):  # noqa: ANN001, ANN201
    """(sample dataset id, two visitors with separate cookies)."""
    sample = upload(client, CSV, "sample.csv").json()["dataset"]["id"]  # before demo mode: owner is NULL
    monkeypatch.setattr(settings, "public_demo", True)
    demo.writes.reset()
    yield sample, TestClient(client.app), TestClient(client.app)
    demo.writes.reset()


def names(c: TestClient) -> set[str]:
    return {d["filename"] for d in c.get("/api/v1/datasets").json()["items"]}


def test_visitors_see_samples_and_only_their_own_data(visitors) -> None:  # noqa: ANN001
    sample, alice, bob = visitors
    mine = upload(alice, CSV, "alice.csv").json()
    ds = mine["dataset"]["id"]
    assert names(alice) == {"sample.csv", "alice.csv"} and names(bob) == {"sample.csv"}
    job = alice.post(f"/api/v1/datasets/{ds}/validate", json=RULES).json()["id"]
    on_sample = alice.post(f"/api/v1/datasets/{sample}/validate", json=RULES).json()["id"]
    detail = alice.get(f"/api/v1/validation-jobs/{job}").json()
    assert detail["status"] == "COMPLETED" and detail["invalid_records"] == 1
    base = alice.post(f"/api/v1/datasets/{ds}/schema-baselines", json={"dataset_name": "x"}).json()
    clean = alice.post(
        f"/api/v1/datasets/{ds}/clean", json={"operations": [{"type": "remove_duplicates"}], "output_format": "csv"}
    ).json()["id"]
    hidden = [
        *(f"/datasets/{ds}{p}" for p in ("", "/schema", "/profile", "/records", "/history", "/download")),
        *(
            f"/validation-jobs/{j}{p}"
            for j in (job, on_sample)
            for p in ("", "/rules", "/issues", "/report", "/export")
        ),
        f"/profiling-jobs/{mine['profiling_job_id']}",
        f"/processing-jobs/{clean}",
        f"/schema-baselines/{base['id']}",
        *(f"/artifacts/{a['id']}/download" for a in detail["artifacts"]),
    ]
    for path in hidden:
        assert alice.get(f"/api/v1{path}").status_code == 200, path
        assert bob.get(f"/api/v1{path}").status_code == 404, path
    for path in (f"/datasets/{ds}/validate", f"/datasets/{ds}/clean", f"/datasets/{ds}/schema-diff"):
        body = {"operations": [{"type": "remove_duplicates"}]} if path.endswith("clean") else RULES
        assert bob.post(f"/api/v1{path}", json={} if path.endswith("diff") else body).status_code == 404, path
    assert bob.post(f"/api/v1/validation-jobs/{job}/cancel").status_code == 404
    assert bob.delete(f"/api/v1/datasets/{ds}").status_code == 404
    assert bob.get("/api/v1/validation-jobs").json()["total"] == 0
    assert bob.get("/api/v1/schema-baselines").json()["total"] == 0
    s = bob.get("/api/v1/metrics/summary").json()
    assert s["total_datasets"] == 1 and s["validation_jobs"] == 0 and s["recent_validation_jobs"] == []
    assert bob.get("/api/v1/metrics/quality").json()["quality_trend"] == []
    assert bob.get("/api/v1/metrics/performance").json()["job_history"] == []
    assert len(bob.get(f"/api/v1/datasets/{sample}/history").json()) == 1  # its profiling run only
    # The same baseline name does not collide with, or deactivate, another visitor's baseline.
    own = bob.post(f"/api/v1/datasets/{sample}/schema-baselines", json={"dataset_name": "x"}).json()
    assert own["version"] == 1
    assert alice.get(f"/api/v1/schema-baselines/{base['id']}").json()["is_active"] is True


def test_samples_are_read_only_and_flagged(visitors) -> None:  # noqa: ANN001
    sample, alice, _ = visitors
    assert alice.get(f"/api/v1/datasets/{sample}").json()["shared"] is True
    assert alice.delete(f"/api/v1/datasets/{sample}").status_code == 403
    assert alice.post(f"/api/v1/datasets/{sample}/profile").status_code == 403
    assert alice.get("/api/v1/health").json()["public_demo"] is True


def test_cookie_is_protected_and_forged_values_are_replaced(visitors) -> None:  # noqa: ANN001
    _, alice, _ = visitors
    r = alice.get("/api/v1/health", headers={"X-Forwarded-Proto": "https"})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert "set-cookie" not in alice.get("/api/v1/health", headers={"Cookie": f"dg_visitor={'a' * 43}"}).headers
    assert "set-cookie" in alice.get("/api/v1/health", headers={"Cookie": "dg_visitor=short"}).headers


def test_limits(visitors, settings, monkeypatch) -> None:  # noqa: ANN001
    _, alice, _ = visitors
    monkeypatch.setattr(settings, "max_upload_bytes", 10)
    big = alice.post("/api/v1/datasets/upload", content=b"x" * (demo.MULTIPART_OVERHEAD + 11))
    assert big.status_code == 413
    assert alice.post("/api/v1/datasets/upload", content=iter([b"x"])).status_code == 413  # no Content-Length
    monkeypatch.setattr(demo.jobs, "waiting", settings.demo_max_waiting_jobs)
    assert alice.post("/api/v1/datasets/x/validate", json=RULES).json()["error"]["code"] == "demo_busy"
    monkeypatch.setattr(demo.jobs, "waiting", 0)
    demo.writes.reset()
    codes = [alice.post("/api/v1/datasets/x/validate", json=RULES).status_code for _ in range(21)]
    assert codes == [422] * 20 + [429]
    assert alice.get("/api/v1/datasets").status_code == 200  # reading is never limited


def test_old_visitor_uploads_are_evicted_but_samples_stay(visitors, settings, monkeypatch) -> None:  # noqa: ANN001
    _, alice, bob = visitors
    monkeypatch.setattr(settings, "demo_max_visitor_datasets", 2)
    for i in range(3):
        upload(alice, CSV, f"a{i}.csv")
    upload(bob, CSV, "b.csv")
    assert names(alice) == {"sample.csv", "a2.csv"} and names(bob) == {"sample.csv", "b.csv"}


def test_regex_cannot_hang_the_demo(visitors) -> None:  # noqa: ANN001
    _, alice, _ = visitors
    ds = upload(alice, b"v,w\n" + b"a" * 40 + b"!,1\naaa,2\n", "redos.csv").json()["dataset"]["id"]

    def run(pattern: str):  # noqa: ANN202
        rule = {"rule_code": "REGEX_PATTERN", "config": {"column": "v", "pattern": pattern, "case_insensitive": True}}
        return alice.post(f"/api/v1/datasets/{ds}/validate", json={"rules": [rule]})

    started = time.perf_counter()
    job = run("(A+)+").json()["id"]
    assert time.perf_counter() - started < 10
    assert alice.get(f"/api/v1/validation-jobs/{job}").json()["invalid_records"] == 1
    assert run("(?=a)a+").status_code == 422


def test_expired_visitor_data_is_really_deleted(visitors, settings) -> None:  # noqa: ANN001
    sample, alice, bob = visitors
    old = upload(alice, CSV, "old.csv").json()["dataset"]
    ds, old_file = old["id"], settings.storage_dir / old["storage_filename"]
    assert old_file.exists()
    for target in (ds, sample):
        alice.post(f"/api/v1/datasets/{target}/validate", json=RULES)
    alice.post(f"/api/v1/datasets/{ds}/schema-baselines", json={"dataset_name": "old"})
    with get_engine().begin() as c:
        for t in ("datasets", "validation_jobs", "schema_baselines"):
            c.execute(text(f"UPDATE {t} SET created_at = now() - interval '25 hours' WHERE owner IS NOT NULL"))
    upload(bob, CSV, "new.csv")  # triggers the cleanup
    with get_engine().connect() as c:
        left = {
            t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar()
            for t in ("datasets", "validation_jobs", "validation_issues", "schema_baselines", "processing_artifacts")
        }
    assert left == {
        "datasets": 2,
        "validation_jobs": 0,
        "validation_issues": 0,
        "schema_baselines": 0,
        "processing_artifacts": 0,
    }
    assert not old_file.exists()


def test_two_visitors_can_export_the_same_sample_report_as_json(client, settings, monkeypatch) -> None:  # noqa: ANN001
    sample = upload(client, CSV, "sample.csv").json()["dataset"]["id"]
    job = client.post(f"/api/v1/datasets/{sample}/validate", json=RULES).json()["id"]
    monkeypatch.setattr(settings, "public_demo", True)
    for visitor in (TestClient(client.app), TestClient(client.app)):
        r = visitor.get(f"/api/v1/validation-jobs/{job}/export", params={"format": "json"})
        assert r.status_code == 200 and len(r.json()) == 1


def test_every_request_can_hit_a_different_instance(visitors, settings, monkeypatch) -> None:  # noqa: ANN001
    """Wiping the local disk before each request simulates instances that share only the database."""
    _, alice, _ = visitors
    monkeypatch.setattr(settings, "stateless_instances", True)

    def call(method: str, path: str, **kw):  # noqa: ANN003, ANN202
        shutil.rmtree(settings.data_dir)
        settings.ensure_dirs()
        r = alice.request(method, f"/api/v1{path}", **kw)
        assert r.status_code < 300, (path, r.text)
        return r

    ds = call("POST", "/datasets/upload", files={"file": ("a.csv", CSV)}).json()["dataset"]["id"]
    assert call("GET", f"/datasets/{ds}").json()["status"] == "READY"
    assert len(call("GET", f"/datasets/{ds}/records").json()["records"]) == 3
    assert call("GET", f"/datasets/{ds}/download").content == CSV
    job = call("POST", f"/datasets/{ds}/validate", json=RULES).json()["id"]
    assert call("GET", f"/validation-jobs/{job}").json()["invalid_records"] == 1
    assert call("GET", f"/validation-jobs/{job}/report").json()["records"]["invalid"] == 1
    for fmt in ("csv", "json"):
        assert b"bad" in call("GET", f"/validation-jobs/{job}/export", params={"format": fmt}).content
    plan = {"operations": [{"type": "filter_invalid_rows", "validation_job_id": job}], "output_format": "csv"}
    clean = call("POST", f"/datasets/{ds}/clean", json=plan).json()["id"]
    artifact = call("GET", f"/processing-jobs/{clean}").json()["artifacts"][0]["id"]
    assert call("GET", f"/artifacts/{artifact}/download").content.count(b"@") == 2
    call("DELETE", f"/datasets/{ds}")
    upload(alice, CSV, "b.csv")  # the cleanup removes the deleted dataset's files from the database
    with get_engine().connect() as c:
        assert c.execute(text("SELECT count(*) FROM stored_files")).scalar() == 1


def test_write_limit_is_shared_by_all_instances(visitors, settings, monkeypatch) -> None:  # noqa: ANN001
    _, alice, bob = visitors
    monkeypatch.setattr(settings, "stateless_instances", True)
    monkeypatch.setattr(settings, "demo_writes_per_minute", 2)
    for name in ("a.csv", "b.csv"):
        demo.writes.reset()  # a different instance: its own counter is empty
        assert upload(alice, CSV, name).status_code == 201
    demo.writes.reset()
    assert upload(bob, CSV, "c.csv").status_code == 429


def test_hosting_provider_database_urls_use_psycopg3() -> None:
    for url in ("postgres://u:p@h/d?sslmode=require", "postgresql://u:p@h/d?sslmode=require"):
        assert Settings(database_url=url).database_url == "postgresql+psycopg://u:p@h/d?sslmode=require"


def test_single_container_serves_the_frontend(tmp_path: Path) -> None:
    from fastapi import FastAPI

    from app.main import _serve_frontend

    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "a.js").write_text("1")
    (tmp_path / "index.html").write_text("<title>DATAGUARD</title>")
    app = FastAPI()
    _serve_frontend(app, tmp_path)
    c = TestClient(app)
    assert "DATAGUARD" in c.get("/datasets/123").text and c.get("/assets/a.js").text == "1"
    assert c.get("/").headers["x-frame-options"] == "DENY" and c.head("/").status_code == 200
    assert c.get("/api/v1/nope").status_code == 404 and c.get("/assets/../index.html").status_code == 200
