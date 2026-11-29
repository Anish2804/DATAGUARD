"""Chunk-size and rule-combination comparison with peak memory measured in a fresh process per configuration.

Each configuration runs in its own subprocess so peak RSS is not polluted by earlier runs.
Usage:
    uv run python -m benchmarks.benchmark_memory --format csv
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from benchmarks.workload import STANDARD_RULES

RESULTS_DIR = Path(__file__).resolve().parent / "results"
LIGHT_RULES = [
    "REQUIRED_NOT_NULL:email",
    "EMAIL_FORMAT:email",
    "NUMERIC_MIN_MAX:age",
    "ALLOWED_VALUES:country",
    "DATE_FORMAT:registration_date",
]

CHILD = r"""
import json, sys, tempfile
from pathlib import Path
import psutil
from benchmarks.benchmark_validation import DATA_DIR, run_validation
from benchmarks.correctness import FILE_FOR_FORMAT
fmt, chunk, specs = sys.argv[1], int(sys.argv[2]), json.loads(sys.argv[3])
base = psutil.Process().memory_info().rss
with tempfile.TemporaryDirectory() as tmp:
    runs = [run_validation(DATA_DIR / FILE_FOR_FORMAT[fmt], fmt, chunk, specs, Path(tmp)) for _ in range(4)]
measured = runs[1:]  # first run is a warm-up
print(json.dumps({"baseline_rss_bytes": base, "peak_rss_bytes": max(r["peak_rss_bytes"] for r in runs),
                  "seconds": sorted(r["seconds"] for r in measured)[1], "records": runs[-1]["records"],
                  "invalid": runs[-1]["invalid"]}))
"""


def child(fmt: str, chunk: int, specs: list[dict[str, Any]]) -> dict[str, Any]:
    out = subprocess.run(
        [sys.executable, "-c", CHILD, fmt, str(chunk), json.dumps(specs)],
        capture_output=True,
        text=True,
        check=True,
        cwd=Path(__file__).resolve().parents[1],
    )
    r = json.loads(out.stdout.strip().splitlines()[-1])
    r["throughput_records_per_second"] = r["records"] / r["seconds"]
    r["peak_rss_delta_bytes"] = r["peak_rss_bytes"] - r["baseline_rss_bytes"]
    return r


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--format", default="csv")
    ap.add_argument("--chunks", default="5000,10000,25000,50000,100000")
    args = ap.parse_args()
    full = [{"rule_code": s["rule_code"], "config": s["config"]} for s in STANDARD_RULES]
    light = [{"rule_code": s["rule_code"], "config": s["config"]} for s in STANDARD_RULES if s["label"] in LIGHT_RULES]
    results: dict[str, Any] = {
        "format": args.format,
        "method": "fresh subprocess per configuration; 1 warm-up + 3 measured runs; seconds = median of the 3",
        "chunk_size": [],
        "rule_sets": [],
    }
    for chunk in (int(c) for c in args.chunks.split(",")):
        r = child(args.format, chunk, full)
        results["chunk_size"].append({"chunk_size": chunk, "rules": len(full), **r})
        print(
            f"chunk {chunk:>7}: {r['throughput_records_per_second']:>9,.0f} rec/s  peak RSS "
            f"{r['peak_rss_bytes'] / 2**20:7.1f} MiB (delta {r['peak_rss_delta_bytes'] / 2**20:6.1f} MiB)",
            flush=True,
        )
    for name, specs in (("light (5 rules)", light), ("standard (21 rules)", full)):
        r = child(args.format, 50_000, specs)
        results["rule_sets"].append({"rule_set": name, "rules": len(specs), **r})
        print(f"{name:>20}: {r['throughput_records_per_second']:>9,.0f} rec/s", flush=True)
    RESULTS_DIR.mkdir(exist_ok=True)
    (RESULTS_DIR / f"memory_{args.format}.json").write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
