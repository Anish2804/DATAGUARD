"""Test helpers: run rules through the real engine over an in-memory DataFrame."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from app.ingestion.readers import DatasetReader, ReaderOptions
from app.validation.base import DatasetContext
from app.validation.engine import EngineResult, RuleResult, ValidationEngine
from app.validation.registry import build_rule


class FrameReader(DatasetReader):
    """DatasetReader over an in-memory frame (exercises the same chunk path as the file readers)."""

    file_format = "memory"

    def __init__(self, df: pd.DataFrame) -> None:
        super().__init__(Path("memory"), ReaderOptions())
        self.df = df.reset_index(drop=True)

    def columns(self) -> list[str]:
        return list(self.df.columns)

    def _iter_frames(self, columns: list[str] | None, chunk_size: int) -> Iterator[pd.DataFrame]:
        frame = self.df if columns is None else self.df[columns]
        for start in range(0, len(frame), chunk_size):
            yield frame.iloc[start : start + chunk_size].reset_index(drop=True)


class CaptureSink:
    def __init__(self) -> None:
        self.invalid: list[pd.DataFrame] = []
        self.issues: list[pd.DataFrame] = []

    def write_invalid(self, df: pd.DataFrame) -> None:
        self.invalid.append(df)

    def write_issues(self, df: pd.DataFrame) -> None:
        self.issues.append(df)

    def failed_rows(self, rule_index: int = 0) -> list[int]:
        if not self.issues:
            return []
        all_ = pd.concat(self.issues)
        return sorted(all_.loc[all_["rule_index"] == rule_index, "row_reference"].astype(int).tolist())


@dataclass
class Run:
    result: EngineResult
    sink: CaptureSink

    @property
    def rule(self) -> RuleResult:
        return self.result.rule_results[0]

    @property
    def failed_rows(self) -> list[int]:
        return self.sink.failed_rows(0)


def run_rules(
    df: pd.DataFrame,
    specs: list[tuple[str, dict[str, Any]]],
    chunk_size: int = 3,
    schema: dict[str, Any] | None = None,
    baselines: dict[str, Any] | None = None,
    max_issues: int = 5_000,
) -> Run:
    rules = [build_rule(code, cfg, index=i) for i, (code, cfg) in enumerate(specs)]
    ctx = DatasetContext(
        columns=list(df.columns),
        schema=schema or {"columns": [{"name": c, "type": "string", "nullable": True} for c in df.columns]},
        record_count=len(df),
        baselines=baselines or {},
    )
    sink = CaptureSink()
    engine = ValidationEngine(
        FrameReader(df), rules, ctx, chunk_size=chunk_size, max_issues_per_rule=max_issues, sink=sink
    )
    return Run(engine.run(), sink)


def run_rule(df: pd.DataFrame, code: str, config: dict[str, Any], **kw: Any) -> Run:
    return run_rules(df, [(code, config)], **kw)


def s(*values: Any) -> pd.Series:
    """String column like the CSV reader produces (None -> null)."""
    return pd.Series(list(values), dtype="str")
