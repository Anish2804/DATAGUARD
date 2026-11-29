"""Validation correctness against labelled ground truth: per-rule TP / FP / FN / TN, precision, recall.

Usage:
    uv run python -m benchmarks.correctness --data ../data/generated --format csv
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from app.ingestion.readers import ReaderOptions, open_reader
from app.schema_drift.diff import schema_from_profile
from app.validation.base import DatasetContext, RuleScope
from app.validation.engine import EngineResult, ValidationEngine
from app.validation.registry import build_rule
from benchmarks.workload import STANDARD_RULES

FILE_FOR_FORMAT = {
    "csv": "customer_data.csv",
    "json": "customer_data.json",
    "ndjson": "customer_data.ndjson",
    "parquet": "customer_data.parquet",
}


class MemorySink:
    """Collects the complete issue stream (every failing row of every rule)."""

    def __init__(self) -> None:
        self.issues: list[pd.DataFrame] = []
        self.invalid_rows = 0

    def write_invalid(self, df: pd.DataFrame) -> None:
        self.invalid_rows += len(df)

    def write_issues(self, df: pd.DataFrame) -> None:
        self.issues.append(df[["row_reference", "rule_index"]])

    def by_rule(self) -> dict[int, np.ndarray]:
        if not self.issues:
            return {}
        all_ = pd.concat(self.issues, ignore_index=True)
        return {int(k): g["row_reference"].to_numpy() for k, g in all_.groupby("rule_index")}


def run_workload(
    path: Path, file_format: str, chunk_size: int = 50_000, sink: Any = None
) -> tuple[EngineResult, list[Any]]:
    reader = open_reader(
        path, file_format, ReaderOptions(chunk_size=chunk_size, delimiter="," if file_format == "csv" else None)
    )
    columns = reader.columns()
    ctx = DatasetContext(
        columns=columns,
        schema=schema_from_profile(
            {
                "columns": [
                    {"name": c, "inferred_type": "unknown", "null_count": 0, "position": i}
                    for i, c in enumerate(columns)
                ]
            }
        ),
        file_format=file_format,
    )
    rules = [build_rule(r["rule_code"], r["config"], index=i) for i, r in enumerate(STANDARD_RULES)]
    engine = ValidationEngine(reader, rules, ctx, chunk_size=chunk_size, sink=sink)
    return engine.run(), rules


def evaluate(data_dir: Path, file_format: str, chunk_size: int = 50_000) -> dict[str, Any]:
    manifest = json.loads((data_dir / "customer_data_manifest.json").read_text())
    n = manifest["records"]
    labels = pd.read_csv(data_dir / manifest["labels_file"])
    sink = MemorySink()
    result, rules = run_workload(data_dir / FILE_FOR_FORMAT[file_format], file_format, chunk_size, sink)
    detected = sink.by_rule()
    per_rule: list[dict[str, Any]] = []
    totals = {"tp": 0, "fp": 0, "fn": 0, "tn": 0, "fp_documented_limitation": 0}
    for rule, spec, rr in zip(rules, STANDARD_RULES, result.rule_results, strict=True):
        if rule.scope != RuleScope.RECORD:
            failed = rr.failed
            per_rule.append(
                {
                    "label": spec["label"],
                    "scope": rule.scope.value,
                    "checks": rr.evaluated,
                    "failed_checks": failed,
                    "expected_failed_checks": spec["expected_failed_checks"],
                    "correct": failed == spec["expected_failed_checks"],
                }
            )
            continue
        exp = np.zeros(n, dtype=bool)
        exp[labels.loc[labels["rule_key"] == spec["label"], "row_reference"].to_numpy()] = True
        got = np.zeros(n, dtype=bool)
        got[detected.get(rule.index, np.empty(0, dtype=np.int64))] = True
        limitation = np.zeros(n, dtype=bool)
        lim_key = f"LIMITATION:{spec['label']}"
        limitation[labels.loc[labels["rule_key"] == lim_key, "row_reference"].to_numpy()] = True
        tp = int((got & exp).sum())
        fp = int((got & ~exp).sum())
        fn = int((~got & exp).sum())
        tn = int((~got & ~exp).sum())
        fp_lim = int((got & ~exp & limitation).sum())
        for k, v in zip(("tp", "fp", "fn", "tn", "fp_documented_limitation"), (tp, fp, fn, tn, fp_lim), strict=True):
            totals[k] += v
        per_rule.append(
            {
                "label": spec["label"],
                "scope": "RECORD",
                "expected_invalid": int(exp.sum()),
                "detected": int(got.sum()),
                "tp": tp,
                "fp": fp,
                "fn": fn,
                "tn": tn,
                "fp_documented_limitation": fp_lim,
                "skipped": rr.skipped,
                "precision": round(tp / (tp + fp), 6) if tp + fp else None,
                "recall": round(tp / (tp + fn), 6) if tp + fn else None,
                "false_positive_rate": round(fp / (fp + tn), 8) if fp + tn else None,
                "fp_examples": np.flatnonzero(got & ~exp & ~limitation)[:5].tolist(),
                "fn_examples": np.flatnonzero(~got & exp)[:5].tolist(),
            }
        )
    tp, fp, fn, tn = totals["tp"], totals["fp"], totals["fn"], totals["tn"]
    fp_lim_total = totals["fp_documented_limitation"]
    return {
        "format": file_format,
        "records": result.total_records,
        "expected_records": n,
        "record_count_matches": result.total_records == n,
        "malformed_records": result.malformed_records,
        "overall": {
            **totals,
            "precision": round(tp / (tp + fp), 6) if tp + fp else None,
            "recall": round(tp / (tp + fn), 6) if tp + fn else None,
            "false_positive_rate": round(fp / (fp + tn), 8) if fp + tn else None,
            "precision_excluding_documented_limitations": round(tp / (tp + fp - fp_lim_total), 6)
            if tp + fp - fp_lim_total
            else None,
            "definition": "micro-average over (record, rule) pairs of RECORD-scope rules",
        },
        "aggregate_rules_correct": all(r["correct"] for r in per_rule if r["scope"] != "RECORD"),
        "per_rule": per_rule,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=Path(__file__).resolve().parents[2] / "data" / "generated")
    ap.add_argument("--format", default="csv", choices=list(FILE_FOR_FORMAT))
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    report = evaluate(args.data, args.format)
    text = json.dumps(report, indent=2)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(
        json.dumps(
            {
                "format": report["format"],
                "records": report["records"],
                "overall": report["overall"],
                "aggregate_rules_correct": report["aggregate_rules_correct"],
            },
            indent=2,
        )
    )
    for r in report["per_rule"]:
        if r["scope"] == "RECORD" and (r["fp"] - r["fp_documented_limitation"] or r["fn"]):
            print("MISMATCH", r["label"], {k: r[k] for k in ("tp", "fp", "fn", "fp_examples", "fn_examples")})


if __name__ == "__main__":
    main()
