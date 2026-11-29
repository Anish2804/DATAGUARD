"""Run the full benchmark suite and write results/latest.json (read by /metrics/performance) plus a Markdown table.

Usage (from backend/, PostgreSQL running):
    uv run python -m benchmarks.generate_dataset --rows 100000
    uv run python -m benchmarks.benchmark_report --reps 10 --warmups 2
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime

from benchmarks.benchmark_validation import DATA_DIR, RESULTS_DIR, benchmark_format, environment
from benchmarks.correctness import evaluate

FORMATS = ["csv", "parquet", "json", "ndjson"]


def markdown(report: dict) -> str:
    target = report["targets"]["throughput_records_per_second"]
    lines = [
        "| Format | File size | Median rec/s | Mean | Min | Max | Std dev | Validation median (s) | "
        "Ingestion median (s) | Profiling median (s) | End-to-end median (s) | Peak RSS (MiB) | ≥ target (min) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for fmt, f in report["formats"].items():
        t = f["throughput_records_per_second"]
        e2e = f["end_to_end_seconds"]["median"] if f["end_to_end_seconds"] else None
        lines.append(
            f"| {fmt} | {f['file_bytes'] / 2**20:.1f} MiB | {t['median']:,.0f} | {t['mean']:,.0f} | {t['min']:,.0f} | "
            f"{t['max']:,.0f} | {t['stdev']:,.0f} | {f['validation_seconds']['median']:.3f} | "
            f"{f['ingestion_seconds']['median']:.3f} | {f['profiling_seconds']['median']:.3f} | "
            f"{'n/a' if e2e is None else f'{e2e:.3f}'} | {f['peak_rss_bytes'] / 2**20:.0f} | "
            f"{'PASS' if t['min'] >= target else 'FAIL'} |"
        )
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=10)
    ap.add_argument("--warmups", type=int, default=2)
    ap.add_argument("--formats", default=",".join(FORMATS))
    ap.add_argument("--no-db", action="store_true")
    args = ap.parse_args()
    env = environment()
    formats = {}
    for fmt in args.formats.split(","):
        print(f"== {fmt}", flush=True)
        formats[fmt] = benchmark_format(fmt, args.reps, args.warmups, db=not args.no_db)
    correctness = {fmt: evaluate(DATA_DIR, fmt) for fmt in args.formats.split(",")}
    first = next(iter(formats.values()))
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "records": first["records"],
        "active_rules": first["active_rules"],
        "repetitions": args.reps,
        "warmups": args.warmups,
        "chunk_size": first["chunk_size"],
        "environment": env,
        "targets": {"records": 100_000, "validation_rules": 15, "throughput_records_per_second": 10_000},
        "formats": {k: {kk: vv for kk, vv in v.items() if kk != "runs"} for k, v in formats.items()},
        "correctness": {
            k: {
                "overall": v["overall"],
                "aggregate_rules_correct": v["aggregate_rules_correct"],
                "per_rule": v["per_rule"],
            }
            for k, v in correctness.items()
        },
    }
    RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    (RESULTS_DIR / "latest.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    (RESULTS_DIR / f"report_{stamp}.json").write_text(
        json.dumps({**report, "runs": {k: v["runs"] for k, v in formats.items()}}, indent=2, default=str),
        encoding="utf-8",
    )
    md = markdown(report)
    (RESULTS_DIR / "latest.md").write_text(md + "\n", encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
