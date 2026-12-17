"""Dataset upload, profiling, listing, records, deletion and upload security (PostgreSQL + API)."""

from __future__ import annotations

import io
import json
import uuid

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from tests.conftest import csv_bytes, upload

pytestmark = pytest.mark.integration


def parquet_bytes(df: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    pq.write_table(pa.Table.from_pandas(df, preserve_index=False), buf)
    return buf.getvalue()


def test_health(client) -> None:  # noqa: ANN001
    r = client.get("/api/v1/health")
    assert r.status_code == 200 and r.json()["checks"]["database"] == "ok"
    assert r.headers["x-request-id"]


@pytest.mark.parametrize("fmt", ["csv", "json", "ndjson", "parquet"])
def test_upload_profiles_every_format(client, small_customer, fmt: str) -> None:  # noqa: ANN001
    from benchmarks.generate_dataset import typed_for_json

    df, _ = small_customer
    if fmt == "csv":
        data = csv_bytes(df)
    elif fmt == "json":
        data = json.dumps(typed_for_json(df)).encode()
    elif fmt == "ndjson":
        data = "\n".join(json.dumps(r) for r in typed_for_json(df)).encode()
    else:
        data = parquet_bytes(df.astype({c: "str" for c in df.columns if c != "annual_income"}))
    r = upload(client, data, f"customers.{fmt}", fmt)
    assert r.status_code == 201, r.text
    ds_id = r.json()["dataset"]["id"]
    job = client.get(f"/api/v1/profiling-jobs/{r.json()['profiling_job_id']}").json()
    assert job["status"] == "COMPLETED", job
    d = client.get(f"/api/v1/datasets/{ds_id}").json()
    assert d["status"] == "READY" and d["record_count"] == len(df) and d["column_count"] == 9
    assert d["file_format"] == fmt and d["profile_summary"]["record_count"] == len(df)
    types = {c["name"]: c["type"] for c in d["schema"]["columns"]}
    assert types["annual_income"] == "float" and types["email"] == "string"
    prof = client.get(f"/api/v1/datasets/{ds_id}/profile").json()
    assert len(prof["columns"]) == 9 and prof["columns"][0]["column_name"] == "customer_id"
    schema = client.get(f"/api/v1/datasets/{ds_id}/schema").json()
    assert schema["profiled"] is True
    rec = client.get(
        f"/api/v1/datasets/{ds_id}/records", params={"offset": 1995, "limit": 10, "columns": ["customer_id", "age"]}
    ).json()
    assert [x["row_reference"] for x in rec["records"]] == list(range(1995, 2000))
    assert set(rec["records"][0]["values"]) == {"customer_id", "age"}


def test_list_search_filter_history_and_download(client, small_customer) -> None:  # noqa: ANN001
    df, _ = small_customer
    a = upload(client, csv_bytes(df), "alpha.csv").json()["dataset"]["id"]
    upload(client, csv_bytes(df.head(10)), "beta.csv")
    page = client.get("/api/v1/datasets", params={"page_size": 1}).json()
    assert page["total"] == 2 and len(page["items"]) == 1
    assert [d["filename"] for d in client.get("/api/v1/datasets", params={"search": "alp"}).json()["items"]] == [
        "alpha.csv"
    ]
    assert client.get("/api/v1/datasets", params={"file_format": "parquet"}).json()["total"] == 0
    assert client.get("/api/v1/datasets", params={"status": "READY"}).json()["total"] == 2
    hist = client.get(f"/api/v1/datasets/{a}/history").json()
    assert hist[0]["job_type"] == "profiling" and hist[0]["status"] == "COMPLETED"
    dl = client.get(f"/api/v1/datasets/{a}/download")
    assert dl.status_code == 200 and dl.content == csv_bytes(df)
    re = client.post(f"/api/v1/datasets/{a}/profile")
    assert re.status_code == 202
    assert client.get(f"/api/v1/profiling-jobs/{re.json()['id']}").json()["status"] == "COMPLETED"


def test_delete_dataset_removes_file_and_hides_it(client, settings, small_customer) -> None:  # noqa: ANN001
    df, _ = small_customer
    ds = upload(client, csv_bytes(df.head(50)), "del.csv").json()["dataset"]
    path = settings.storage_dir / ds["storage_filename"]
    assert path.exists()
    assert client.delete(f"/api/v1/datasets/{ds['id']}").status_code == 204
    assert not path.exists()
    assert client.get(f"/api/v1/datasets/{ds['id']}").status_code == 404
    assert client.delete(f"/api/v1/datasets/{ds['id']}").status_code == 404


@pytest.mark.parametrize(
    ("data", "fmt", "status", "code"),
    [
        (b"\x00\x01\x02\x03" * 100, None, 415, "unsupported_file"),
        (b"a,b\n1,2\n", "parquet", 415, "unsupported_file"),
        (b"", None, 415, "unsupported_file"),
        (b"a,a\n1,2\n", None, 422, "ingestion_error"),
        (b'{"a": 1', "json", 422, "ingestion_error"),
        (b"PAR1notreallyparquetPAR1", None, 422, "ingestion_error"),
    ],
)
def test_upload_rejections_leave_nothing_behind(
    client,
    settings,
    data: bytes,
    fmt: str | None,
    status: int,  # noqa: ANN001
    code: str,
) -> None:
    before = set(settings.storage_dir.iterdir())
    r = upload(client, data, "bad.csv", fmt)
    assert r.status_code == status, r.text
    body = r.json()["error"]
    assert body["code"] == code and "Traceback" not in json.dumps(body)
    assert set(settings.storage_dir.iterdir()) == before
    assert list(settings.tmp_dir.iterdir()) == []
    assert client.get("/api/v1/datasets").json()["total"] == 0


def test_upload_size_limit_and_filename_sanitising(client, settings, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(settings, "max_upload_bytes", 20)
    r = upload(client, b"a,b\n" + b"1,2\n" * 10, "big.csv")
    assert r.status_code == 413 and r.json()["error"]["code"] == "file_too_large"
    monkeypatch.setattr(settings, "max_upload_bytes", 10_000)
    ok = upload(client, b"a,b\n1,2\n", "../../etc/passwd.csv").json()["dataset"]
    assert ok["filename"] == "passwd.csv"
    assert ok["storage_filename"] != "passwd.csv" and len(ok["storage_filename"]) == 36


def test_profiling_failure_is_reported(client, monkeypatch) -> None:  # noqa: ANN001
    r = upload(client, b"a,b\n", "headeronly.csv")
    ds = client.get(f"/api/v1/datasets/{r.json()['dataset']['id']}").json()
    assert ds["status"] == "FAILED" and "no records" in ds["error_message"]
    job = client.get(f"/api/v1/profiling-jobs/{r.json()['profiling_job_id']}").json()
    assert job["status"] == "FAILED"


def test_mostly_malformed_file_fails_profiling_instead_of_ready(client) -> None:  # noqa: ANN001
    data = "\n".join(['{"a": 1}', "{oops", "[1, 2]", "not json", ""]).encode()
    r = upload(client, data, "messy.ndjson")
    assert r.status_code == 201
    ds = client.get(f"/api/v1/datasets/{r.json()['dataset']['id']}").json()
    assert ds["status"] == "FAILED" and "3 of 4 rows are malformed" in ds["error_message"]
    pretty = "\n".join(["{", '  "name": "workflow",', '  "tasks": []', "}", ""]).encode()
    bad = upload(client, pretty, "workflow.json", "json")
    assert bad.status_code == 415 and "single multi-line object" in bad.json()["error"]["message"]


def test_not_found_and_request_validation_errors(client) -> None:  # noqa: ANN001
    rid = uuid.uuid4()
    for url in (
        f"/api/v1/datasets/{rid}",
        f"/api/v1/validation-jobs/{rid}",
        f"/api/v1/profiling-jobs/{rid}",
        f"/api/v1/processing-jobs/{rid}",
        f"/api/v1/artifacts/{rid}/download",
        f"/api/v1/schema-baselines/{rid}",
        "/api/v1/validation-rules/NOPE",
    ):
        r = client.get(url)
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", url
    bad = client.get("/api/v1/datasets", params={"page_size": 0})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "request_validation_error"
    assert client.get("/api/v1/datasets/not-a-uuid").status_code == 422
    assert client.get("/api/v1/nope").json()["error"]["code"] == "http_error"


def test_cors_only_allows_configured_origins(client) -> None:  # noqa: ANN001
    ok = client.options(
        "/api/v1/health", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"}
    )
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    bad = client.options(
        "/api/v1/health", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "GET"}
    )
    assert "access-control-allow-origin" not in bad.headers
