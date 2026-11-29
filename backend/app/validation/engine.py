"""Chunked validation engine (no database access; see services/validation_service.py for persistence).

Passes:
  1. optional pre-scan over only the columns needed by statistical rules (D7)
  2. main pass over the union of columns needed by RECORD and COLUMN rules
  3. finalisation of COLUMN and DATASET rules
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np
import pandas as pd

from app.core.errors import JobCancelledError, ProcessingTimeoutError
from app.core.frames import preview
from app.ingestion.readers import DatasetReader
from app.observability.resources import RssSampler
from app.validation.base import AggregateCheck, DatasetContext, Dimension, Rule, RuleScope


class ChunkSink(Protocol):
    def write_invalid(self, df: pd.DataFrame) -> None: ...
    def write_issues(self, df: pd.DataFrame) -> None: ...


@dataclass
class RuleResult:
    rule: Rule
    evaluated: int = 0
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    duration_s: float = 0.0
    issues: list[dict[str, Any]] = field(default_factory=list)
    checks: list[AggregateCheck] = field(default_factory=list)
    status: str = "COMPLETED"
    error: str | None = None

    @property
    def failure_rate(self) -> float:
        return self.failed / self.evaluated if self.evaluated else 0.0

    def summary(self, max_issues: int) -> dict[str, Any]:
        r = self.rule
        out: dict[str, Any] = {
            "rule_index": r.index,
            "rule_code": r.code,
            "name": r.name,
            "scope": r.scope.value,
            "dimension": r.dimension.value,
            "severity": r.severity.value,
            "column": r.display_column,
            "evaluated_count": self.evaluated,
            "passed_count": self.passed,
            "failed_count": self.failed,
            "skipped_count": self.skipped,
            "failure_rate": round(self.failure_rate, 8),
            "duration_ms": round(self.duration_s * 1000, 3),
            "status": self.status,
            "issues_stored": len(self.issues),
            "issues_truncated": self.failed > len(self.issues),
            "max_issues_per_rule": max_issues,
            "explanation": r.explanation,
            "error_examples": [i["message"] for i in self.issues[:5]],
        }
        if self.checks:
            out["checks"] = [
                {"target": c.target, "passed": c.passed, "message": c.message, "observed": c.observed}
                for c in self.checks
            ]
        stats = getattr(r, "stats", None)
        if stats:
            out["statistics"] = stats
        if self.error:
            out["error"] = self.error
        return out


@dataclass
class EngineResult:
    total_records: int
    malformed_records: int
    invalid_records: int
    total_violations: int
    dimension_failing_records: dict[str, int]
    rule_results: list[RuleResult]
    timings: dict[str, float]
    peak_rss_bytes: int
    rss_delta_bytes: int
    columns_read: list[str]
    chunks: int
    read_report: dict[str, Any]

    @property
    def valid_records(self) -> int:
        return self.total_records - self.invalid_records

    @property
    def throughput(self) -> float:
        total = self.timings.get("total_s", 0.0)
        return self.total_records / total if total > 0 else 0.0


class ValidationEngine:
    def __init__(
        self,
        reader: DatasetReader,
        rules: list[Rule],
        ctx: DatasetContext,
        chunk_size: int = 50_000,
        max_issues_per_rule: int = 5_000,
        progress: Callable[[int], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
        timeout_s: float | None = None,
        sink: ChunkSink | None = None,
    ) -> None:
        self.reader = reader
        self.rules = rules
        self.ctx = ctx
        self.chunk_size = chunk_size
        self.max_issues = max_issues_per_rule
        self.progress = progress
        self.should_cancel = should_cancel
        self.timeout_s = timeout_s
        self.sink = sink
        self.record_rules = [r for r in rules if r.scope == RuleScope.RECORD]
        self.column_rules = [r for r in rules if r.scope == RuleScope.COLUMN]
        self.dataset_rules = [r for r in rules if r.scope == RuleScope.DATASET]

    # ----------------------------------------------------------------------------- helpers
    def _check_control(self, started: float) -> None:
        if self.should_cancel and self.should_cancel():
            raise JobCancelledError("Validation job was cancelled")
        if self.timeout_s is not None and time.perf_counter() - started > self.timeout_s:
            raise ProcessingTimeoutError(f"Validation exceeded the timeout of {self.timeout_s:.0f}s")

    def columns_needed(self) -> list[str]:
        cols: dict[str, None] = {}
        for r in self.record_rules + self.column_rules:
            cols.update(dict.fromkeys(r.required_columns(self.ctx)))
        order = {c: i for i, c in enumerate(self.ctx.columns)}
        return sorted(cols, key=lambda c: order.get(c, 1 << 30))

    # --------------------------------------------------------------------------------- run
    def run(self) -> EngineResult:
        sampler = RssSampler()
        started = time.perf_counter()
        results = {r.index: RuleResult(r) for r in self.rules}
        for r in self.rules:
            r.begin(self.ctx)

        # 1. pre-scan
        t0 = time.perf_counter()
        pre_rules = [r for r in self.record_rules + self.column_rules if r.needs_prescan]
        if pre_rules:
            pre_cols = list(dict.fromkeys(c for r in pre_rules for c in r.prescan_columns(self.ctx)))
            for chunk in self.reader.iter_chunks(columns=pre_cols, chunk_size=self.chunk_size):
                for r in pre_rules:
                    ts = time.perf_counter()
                    r.prescan(chunk.df)
                    results[r.index].duration_s += time.perf_counter() - ts
                sampler.sample()
                self._check_control(started)
            for r in pre_rules:
                ts = time.perf_counter()
                r.end_prescan()
                results[r.index].duration_s += time.perf_counter() - ts
        prescan_s = time.perf_counter() - t0

        # 2. main pass
        t1 = time.perf_counter()
        columns = self.columns_needed()
        total = invalid = violations = chunks = 0
        dim_failing = {d.value: 0 for d in Dimension}
        read_report: dict[str, Any] = {}
        if self.record_rules or self.column_rules:
            for chunk in self.reader.iter_chunks(columns=columns, chunk_size=self.chunk_size):
                n = chunk.size
                df = chunk.df
                rows = df.index.to_numpy()
                any_fail = np.zeros(n, dtype=bool)
                per_row = np.zeros(n, dtype=np.int32)
                dim_masks = {d.value: np.zeros(n, dtype=bool) for d in Dimension}
                codes = np.full(n, "", dtype=object)
                issue_frames: list[pd.DataFrame] = []
                for r in self.record_rules:
                    res = results[r.index]
                    ts = time.perf_counter()
                    out = r.evaluate(df)
                    res.duration_s += time.perf_counter() - ts
                    if out.failed.shape != (n,) or out.skipped.shape != (n,):
                        raise RuntimeError(f"{r.code} returned masks of the wrong shape")
                    nf = int(out.failed.sum())
                    ns = int(out.skipped.sum())
                    res.failed += nf
                    res.skipped += ns
                    res.evaluated += n - ns
                    res.passed += n - ns - nf
                    if nf:
                        any_fail |= out.failed
                        dim_masks[r.dimension.value] |= out.failed
                        per_row += out.failed
                        codes[out.failed] = codes[out.failed] + "|" + r.code
                        self._collect_issues(res, out, rows)
                        if self.sink is not None:
                            vals = out.values[out.failed] if out.values is not None else None
                            issue_frames.append(
                                pd.DataFrame(
                                    {
                                        "row_reference": rows[out.failed],
                                        "rule_index": r.index,
                                        "rule_code": r.code,
                                        "column": out.column or r.display_column,
                                        "value": vals.astype("str").to_numpy() if vals is not None else None,
                                    }
                                )
                            )
                for r in self.column_rules:
                    ts = time.perf_counter()
                    r.accumulate(df)
                    results[r.index].duration_s += time.perf_counter() - ts
                ninv = int(any_fail.sum())
                invalid += ninv
                violations += int(per_row.sum())
                for d, m in dim_masks.items():
                    dim_failing[d] += int(m.sum())
                if self.sink is not None and ninv:
                    bad = df[any_fail].copy()
                    bad.insert(0, "violated_rules", [c.lstrip("|") for c in codes[any_fail]])
                    bad.insert(0, "violation_count", per_row[any_fail])
                    bad.insert(0, "row_reference", rows[any_fail])
                    self.sink.write_invalid(bad)
                    self.sink.write_issues(pd.concat(issue_frames, ignore_index=True))
                total += n
                chunks += 1
                sampler.sample()
                if self.progress:
                    self.progress(total)
                self._check_control(started)
            read_report = self.reader.report.to_dict()
        else:
            total = int(self.ctx.record_count or 0)
        main_s = time.perf_counter() - t1

        # 3. finalisation
        t2 = time.perf_counter()
        for r in self.column_rules + self.dataset_rules:
            res = results[r.index]
            ts = time.perf_counter()
            res.checks = r.finalize(self.ctx)
            res.duration_s += time.perf_counter() - ts
            res.evaluated = len(res.checks)
            res.failed = sum(1 for c in res.checks if not c.passed)
            res.passed = res.evaluated - res.failed
            for c in res.checks:
                if not c.passed and len(res.issues) < self.max_issues:
                    res.issues.append(
                        {
                            "row_reference": None,
                            "column": r.display_column or c.target,
                            "message": c.message,
                            "value": None,
                            "severity": r.severity.value,
                            "rule_index": r.index,
                            "rule_code": r.code,
                        }
                    )
        finalize_s = time.perf_counter() - t2
        sampler.sample()

        return EngineResult(
            total_records=total,
            malformed_records=int(read_report.get("malformed_count", 0)),
            invalid_records=invalid,
            total_violations=violations,
            dimension_failing_records=dim_failing,
            rule_results=[results[r.index] for r in self.rules],
            timings={
                "prescan_s": prescan_s,
                "main_pass_s": main_s,
                "finalize_s": finalize_s,
                "total_s": time.perf_counter() - started,
            },
            peak_rss_bytes=sampler.peak,
            rss_delta_bytes=sampler.peak - sampler.start,
            columns_read=columns,
            chunks=chunks,
            read_report=read_report,
        )

    def _collect_issues(self, res: RuleResult, out: Any, rows: np.ndarray) -> None:
        room = self.max_issues - len(res.issues)
        if room <= 0:
            return
        idx = np.flatnonzero(out.failed)[:room]
        r = res.rule
        values = out.values
        reasons = out.reasons
        column = out.column or r.display_column
        for i in idx.tolist():
            value = preview(values.iat[i]) if values is not None else None
            reason = reasons[i] if reasons is not None else None
            res.issues.append(
                {
                    "row_reference": int(rows[i]),
                    "column": column,
                    "value": value,
                    "message": r.message(value, reason),
                    "severity": r.severity.value,
                    "rule_index": r.index,
                    "rule_code": r.code,
                }
            )
