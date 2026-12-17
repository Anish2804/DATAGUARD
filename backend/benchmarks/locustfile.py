"""Locust load test for the DATAGUARD API.

Uploads one small sample dataset on start, then mixes read-heavy dashboard traffic with occasional validation
job submissions (which also exercises concurrent job execution in the worker or inline mode).

    uv run locust -f benchmarks/locustfile.py --host http://localhost:8000 --headless -u 20 -r 5 -t 1m
"""

from __future__ import annotations

import time
from pathlib import Path

from locust import HttpUser, between, events, task

SAMPLE = Path(__file__).resolve().parents[2] / "data" / "samples" / "customer_data_sample.csv"
RULES = [
    {"rule_code": "REQUIRED_NOT_NULL", "config": {"column": "email"}},
    {"rule_code": "EMAIL_FORMAT", "config": {"column": "email"}},
    {"rule_code": "NUMERIC_MIN_MAX", "config": {"column": "age", "min": 0, "max": 120}},
    {"rule_code": "UNIQUE_COLUMN", "config": {"column": "customer_id"}},
]
STATE: dict[str, str] = {}


@events.test_start.add_listener
def upload_sample(environment, **_: object) -> None:  # noqa: ANN001
    import httpx

    with open(SAMPLE, "rb") as fh:
        r = httpx.post(
            f"{environment.host}/api/v1/datasets/upload", files={"file": (SAMPLE.name, fh, "text/csv")}, timeout=60
        )
    r.raise_for_status()
    STATE["dataset_id"] = r.json()["dataset"]["id"]
    url = f"{environment.host}/api/v1/datasets/{STATE['dataset_id']}"
    deadline = time.monotonic() + 60
    while httpx.get(url, timeout=10).json()["status"] != "READY":  # validation is refused (409) until profiled
        if time.monotonic() > deadline:
            raise RuntimeError("sample dataset was not profiled within 60 s")
        time.sleep(0.2)


class DashboardUser(HttpUser):
    wait_time = between(0.5, 2)

    @task(5)
    def summary(self) -> None:
        self.client.get("/api/v1/metrics/summary")

    @task(3)
    def datasets(self) -> None:
        self.client.get("/api/v1/datasets?page_size=20")

    @task(2)
    def profile(self) -> None:
        if "dataset_id" in STATE:
            self.client.get(f"/api/v1/datasets/{STATE['dataset_id']}/profile", name="/datasets/[id]/profile")

    @task(1)
    def validate(self) -> None:
        if "dataset_id" in STATE:
            self.client.post(
                f"/api/v1/datasets/{STATE['dataset_id']}/validate",
                json={"rules": RULES},
                name="/datasets/[id]/validate",
            )
