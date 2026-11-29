"""Reproducible benchmark harness (TARGET A and TARGET C).

Definitions
-----------
* processed record      = a well-formed record that went through every RECORD rule of the plan (each rule either
                          judged it pass/fail or explicitly skipped it under its documented null policy).
                          Malformed rows are excluded. The harness asserts processed == dataset records and that
                          every record was *evaluated* (not skipped) by at least one rule (REQUIRED_NOT_NULL and
                          DUPLICATE_ROW never skip).
* validation_seconds    = wall time of ValidationEngine.run(): pre-scan + main pass + finalisation, with the real
                          artifact sink writing invalid_records.csv and issues.csv to disk. No database.
* throughput            = processed records / validation_seconds.
* ingestion_seconds     = full chunked read of all columns (parse + Arrow -> pandas conversion).
* profiling_seconds     = full profiling pass.
* end_to_end_seconds    = upload (copy + detection) -> profiling job -> validation job -> PostgreSQL persistence,
                          through the production service functions (requires DATABASE_URL; skipped with --no-db).

Usage:
    uv run python -m benchmarks.benchmark_validation --format csv --reps 10 --warmups 2
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import psutil
import pyarrow

from app.ingestion.readers import ReaderOptions, open_reader
from app.observability.resources import RssSampler
from app.profiling.profiler import DatasetProfiler
from app.services.artifacts import CsvArtifactSink
from app.validation.base import DatasetContext, RuleScope
from app.validation.engine import ValidationEngine
from app.validation.registry import build_rule
from benchmarks.correctness import FILE_FOR_FORMAT
from benchmarks.workload import STANDARD_RULES

DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "generated"
RESULTS_DIR = Path(__file__).resolve().parent / "results"


def stats(values: list[float]) -> dict[str, float]:
    return {
        "median": statistics.median(values),
        "mean": statistics.fmean(values),
        "min": min(values),
        "max": max(values),
        "stdev": statistics.stdev(values) if len(values) > 1 else 0.0,
        "n": len(values),
    }


def environment() -> dict[str, Any]:
    import fastapi
    import sqlalchemy

    cpu = platform.processor()
    try:  # nicer CPU name on Windows / Linux
        if platform.system() == "Windows":
            import subprocess

            cpu = (
                subprocess.run(
                    ["powershell", "-NoProfile", "-c", "(Get-CimInstance Win32_Processor).Name"],
                    capture_output=True,
                    text=True,
                    timeout=20,
                ).stdout.strip()
                or cpu
            )
        elif Path("/proc/cpuinfo").exists():
            cpu = next(
                ln.split(":", 1)[1].strip()
                for ln in Path("/proc/cpuinfo").read_text().splitlines()
                if ln.startswith("model name")
            )
    except Exception:  # noqa: BLE001 - best effort only
        pass
    return {
        "cpu": cpu,
        "physical_cores": psutil.cpu_count(logical=False),
        "logical_cpus": psutil.cpu_count(),
        "ram_bytes": psutil.virtual_memory().total,
        "os": platform.platform(),
        "python": platform.python_version(),
        "versions": {
            "pandas": pd.__version__,
            "numpy": np.__version__,
            "pyarrow": pyarrow.__version__,
            "fastapi": fastapi.__version__,
            "sqlalchemy": sqlalchemy.__version__,
        },
    }


def reader(path: Path, fmt: str, chunk_size: int):  # noqa: ANN201
    return open_reader(path, fmt, ReaderOptions(chunk_size=chunk_size, delimiter="," if fmt == "csv" else None))


def run_ingestion(path: Path, fmt: str, chunk_size: int) -> tuple[float, int]:
    t = time.perf_counter()
    n = sum(c.size for c in reader(path, fmt, chunk_size).iter_chunks())
    return time.perf_counter() - t, n


def run_profiling(path: Path, fmt: str, chunk_size: int) -> tuple[float, dict[str, Any]]:
    t = time.perf_counter()
    p = DatasetProfiler()
    for c in reader(path, fmt, chunk_size).iter_chunks():
        p.update(c.df)
    prof = p.finalize()
    return time.perf_counter() - t, prof


def run_validation(path: Path, fmt: str, chunk_size: int, specs: list[dict[str, Any]], out_dir: Path) -> dict[str, Any]:
    r = reader(path, fmt, chunk_size)
    columns = r.columns()
    ctx = DatasetContext(columns=columns, schema={"columns": [{"name": c} for c in columns]}, file_format=fmt)
    rules = [build_rule(s["rule_code"], s["config"], index=i) for i, s in enumerate(specs)]
    for f in out_dir.glob("*.csv"):
        f.unlink()
    sink = CsvArtifactSink(out_dir)
    sampler = RssSampler()
    t = time.perf_counter()
    res = ValidationEngine(r, rules, ctx, chunk_size=chunk_size, sink=sink).run()
    elapsed = time.perf_counter() - t
    sampler.sample()
    record_rules = [rr for rr in res.rule_results if rr.rule.scope == RuleScope.RECORD]
    never_skipped = min((rr.skipped for rr in record_rules), default=res.total_records) == 0
    return {
        "seconds": elapsed,
        "records": res.total_records,
        "malformed": res.malformed_records,
        "invalid": res.invalid_records,
        "violations": res.total_violations,
        "all_rules_executed": all(rr.status == "COMPLETED" and rr.evaluated > 0 for rr in res.rule_results),
        "every_record_evaluated_by_a_rule": never_skipped,
        "rule_failed": [rr.failed for rr in res.rule_results],
        "rule_seconds": {f"{rr.rule.code}#{rr.rule.index}": rr.duration_s for rr in res.rule_results},
        "peak_rss_bytes": max(res.peak_rss_bytes, sampler.peak),
        "timings": res.timings,
        "invalid_rows_written": sink.invalid_rows,
        "issue_rows_written": sink.issue_rows,
    }


def run_end_to_end(path: Path, fmt: str, chunk_size: int) -> float:
    """upload -> profiling job -> validation job (with persistence), via the production services."""
    from app.core.config import get_settings
    from app.db.models import JobStatus, ValidationJob
    from app.db.session import session_scope
    from app.services.datasets import delete_dataset, upload_dataset
    from app.services.profiling import run_profiling as svc_profile
    from app.services.validation import create_validation_job
    from app.services.validation import run_validation as svc_validate
    from benchmarks.workload import plan

    settings = get_settings()
    t = time.perf_counter()
    with open(path, "rb") as fh, session_scope() as db:
        ds, pjob = upload_dataset(db, settings, fh, path.name, fmt)
        ds_id, pjob_id = ds.id, pjob.id
    assert svc_profile(pjob_id) == "completed"
    with session_scope() as db:
        job_id = create_validation_job(db, settings, ds_id, plan(), None, chunk_size).id
    assert svc_validate(job_id) == "completed"
    elapsed = time.perf_counter() - t
    with session_scope() as db:
        assert db.get(ValidationJob, job_id).status == JobStatus.COMPLETED
        delete_dataset(db, settings, ds_id)
    return elapsed


def benchmark_format(
    fmt: str,
    reps: int = 10,
    warmups: int = 2,
    chunk_size: int = 50_000,
    db: bool = True,
    data_dir: Path = DATA_DIR,
    specs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    specs = specs or [{"rule_code": s["rule_code"], "config": s["config"]} for s in STANDARD_RULES]
    path = data_dir / FILE_FOR_FORMAT[fmt]
    manifest = json.loads((data_dir / "customer_data_manifest.json").read_text())
    labels = pd.read_csv(data_dir / manifest["labels_file"])
    record_keys = {s["label"] for s in STANDARD_RULES if "expected_failed_checks" not in s}
    expected_invalid = int(
        labels.loc[labels["rule_key"].isin(record_keys | {"LIMITATION:EMAIL_FORMAT:email"}), "row_reference"].nunique()
    )
    runs: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        for i in range(warmups + reps):
            ing_s, n = run_ingestion(path, fmt, chunk_size)
            prof_s, prof = run_profiling(path, fmt, chunk_size)
            val = run_validation(path, fmt, chunk_size, specs, out)
            e2e = run_end_to_end(path, fmt, chunk_size) if db else None
            run = {
                "warmup": i < warmups,
                "ingestion_seconds": ing_s,
                "profiling_seconds": prof_s,
                "validation_seconds": val["seconds"],
                "end_to_end_seconds": e2e,
                "throughput_records_per_second": val["records"] / val["seconds"],
                "records_read": n,
                "records_profiled": prof["record_count"],
                **{k: v for k, v in val.items() if k != "seconds"},
            }
            # Correctness guards: a fast but wrong run must never count.
            assert n == val["records"] == prof["record_count"] == manifest["records"], "record count mismatch"
            assert val["malformed"] == 0 and val["all_rules_executed"] and val["every_record_evaluated_by_a_rule"]
            if specs is None or len(specs) == len(STANDARD_RULES):
                assert val["invalid"] == expected_invalid, (val["invalid"], expected_invalid)
            runs.append(run)
            tag = "warmup" if run["warmup"] else f"rep {i - warmups + 1}/{reps}"
            print(
                f"  {fmt} {tag}: validate {val['seconds']:.3f}s ({run['throughput_records_per_second']:,.0f} rec/s)"
                f" ingest {ing_s:.3f}s profile {prof_s:.3f}s" + (f" e2e {e2e:.3f}s" if e2e else ""),
                flush=True,
            )
    measured = [r for r in runs if not r["warmup"]]
    agg = {
        k: stats([r[k] for r in measured])
        for k in ("throughput_records_per_second", "validation_seconds", "ingestion_seconds", "profiling_seconds")
    }
    agg["end_to_end_seconds"] = stats([r["end_to_end_seconds"] for r in measured]) if db else None
    return {
        "format": fmt,
        "file": path.name,
        "file_bytes": path.stat().st_size,
        "records": manifest["records"],
        "chunk_size": chunk_size,
        "active_rules": len(specs),
        "expected_invalid_records": expected_invalid,
        "invalid_records": measured[-1]["invalid"],
        "all_rules_executed": all(r["all_rules_executed"] for r in runs),
        "peak_rss_bytes": max(r["peak_rss_bytes"] for r in measured),
        **agg,
        "rule_seconds_median": {
            k: statistics.median(r["rule_seconds"][k] for r in measured) for k in measured[0]["rule_seconds"]
        },
        "runs": runs,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--format", choices=list(FILE_FOR_FORMAT), default="csv")
    ap.add_argument("--reps", type=int, default=10)
    ap.add_argument("--warmups", type=int, default=2)
    ap.add_argument("--chunk-size", type=int, default=50_000)
    ap.add_argument("--no-db", action="store_true", help="skip the end-to-end stage that needs PostgreSQL")
    args = ap.parse_args()
    res = benchmark_format(args.format, args.reps, args.warmups, args.chunk_size, db=not args.no_db)
    RESULTS_DIR.mkdir(exist_ok=True)
    out = RESULTS_DIR / f"benchmark_{args.format}.json"
    out.write_text(json.dumps({"environment": environment(), "result": res}, indent=2, default=str), encoding="utf-8")
    t = res["throughput_records_per_second"]
    print(f"{args.format}: median {t['median']:,.0f} rec/s (min {t['min']:,.0f}, max {t['max']:,.0f}) -> {out}")


if __name__ == "__main__":
    main()
