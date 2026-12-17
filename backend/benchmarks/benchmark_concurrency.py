"""Concurrent validation jobs through a running stack (API -> Redis -> Celery workers -> PostgreSQL).

Submits N 21-rule jobs on the labelled 100K dataset at once and waits for all of them. Every job must finish
COMPLETED with exactly the ground-truth number of invalid records, otherwise the run fails.

    docker compose up -d --scale worker=3
    uv run python -m benchmarks.benchmark_concurrency --host http://localhost:8000 --jobs 6 --rounds 3 --workers 3
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import httpx
import pandas as pd

from benchmarks.benchmark_validation import DATA_DIR, RESULTS_DIR
from benchmarks.workload import STANDARD_RULES, plan

TERMINAL = {"COMPLETED", "FAILED", "CANCELLED"}


def wait(client: httpx.Client, path: str, done: set[str], timeout_s: float = 600) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while True:
        body = client.get(path).raise_for_status().json()
        if body["status"] in done:
            return body
        if time.monotonic() > deadline:
            raise TimeoutError(f"{path} still {body['status']} after {timeout_s:.0f}s")
        time.sleep(0.25)


def expected_invalid() -> int:
    labels = pd.read_csv(DATA_DIR / "customer_data_labels.csv")
    keys = {s["label"] for s in STANDARD_RULES if "expected_failed_checks" not in s}
    keys.add("LIMITATION:EMAIL_FORMAT:email")
    return int(labels.loc[labels["rule_key"].isin(keys), "row_reference"].nunique())


def run_round(client: httpx.Client, dataset_id: str, jobs: int, expected: int) -> dict[str, Any]:
    def submit(_: int) -> str:
        r = client.post(f"/api/v1/datasets/{dataset_id}/validate", json={"rules": plan()})
        return r.raise_for_status().json()["id"]

    started = time.perf_counter()
    with ThreadPoolExecutor(jobs) as pool:
        ids = list(pool.map(submit, range(jobs)))
        results = list(pool.map(lambda i: wait(client, f"/api/v1/validation-jobs/{i}", TERMINAL), ids))
    seconds = time.perf_counter() - started
    for r in results:
        assert r["status"] == "COMPLETED", (r["id"], r["status"], r["error_message"])
        assert r["invalid_records"] == expected and r["attempts"] == 1, (r["id"], r["invalid_records"], r["attempts"])
    spans = [(datetime.fromisoformat(r["started_at"]), datetime.fromisoformat(r["completed_at"])) for r in results]
    overlap = max(sum(1 for s, e in spans if s <= t < e) for t, _ in spans)
    return {
        "seconds": seconds,
        "records_per_second": sum(r["total_records"] for r in results) / seconds,
        "distinct_workers": len({r["worker_id"] for r in results}),
        "max_jobs_running_at_once": overlap,
        "median_job_seconds": statistics.median(r["duration_ms"] for r in results) / 1000,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="http://localhost:8000")
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--workers", type=int, required=True, help="number of worker containers (recorded, checked)")
    args = ap.parse_args()
    expected = expected_invalid()
    with httpx.Client(base_url=args.host, timeout=120) as client:
        with open(DATA_DIR / "customer_data.csv", "rb") as fh:
            r = client.post("/api/v1/datasets/upload", files={"file": ("concurrency.csv", fh, "text/csv")})
        dataset_id = r.raise_for_status().json()["dataset"]["id"]
        assert wait(client, f"/api/v1/datasets/{dataset_id}", {"READY", "FAILED"})["status"] == "READY"
        run_round(client, dataset_id, max(args.jobs, args.workers), expected)  # warm-up, discarded
        rounds = [run_round(client, dataset_id, args.jobs, expected) for _ in range(args.rounds)]
        client.delete(f"/api/v1/datasets/{dataset_id}").raise_for_status()
    result = {
        "workers": args.workers,
        "jobs": args.jobs,
        "records_per_job": 100_000,
        "rules": len(STANDARD_RULES),
        "expected_invalid_per_job": expected,
        "median_seconds": statistics.median(r["seconds"] for r in rounds),
        "median_records_per_second": statistics.median(r["records_per_second"] for r in rounds),
        "rounds": rounds,
    }
    assert max(r["distinct_workers"] for r in rounds) == args.workers, "not every worker took part"
    RESULTS_DIR.mkdir(exist_ok=True)
    out = RESULTS_DIR / f"concurrency_w{args.workers}.json"
    out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
