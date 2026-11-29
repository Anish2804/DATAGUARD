"""Uniqueness rules. Semantics: the first occurrence is valid, later occurrences fail (D6)."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from pydantic import Field, field_validator

from app.core.frames import hash_values
from app.validation.base import (
    DatasetContext,
    Dimension,
    RecordOutcome,
    Rule,
    RuleConfig,
    RuleScope,
    Severity,
    outcome,
)


class _SeenTracker:
    """Tracks 64-bit key hashes across chunks and returns which rows repeat an earlier key."""

    def __init__(self) -> None:
        self.first_row: dict[int, int] = {}

    def check(self, hashes: np.ndarray, rows: np.ndarray, valid: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        n = len(hashes)
        dup = np.zeros(n, dtype=bool)
        first = np.full(n, -1, dtype=np.int64)
        idx = np.flatnonzero(valid)
        if idx.size == 0:
            return dup, first
        h = hashes[idx]
        elem_rows = rows[idx]
        # np.unique's return_index gives the first position of each key, i.e. file order within the chunk.
        uniq, first_pos, inverse = np.unique(h, return_index=True, return_inverse=True)
        chunk_first_row = elem_rows[first_pos]
        get = self.first_row.get
        prev = np.fromiter((get(k, -1) for k in uniq.tolist()), dtype=np.int64, count=len(uniq))
        new = prev < 0
        self.first_row.update(zip(uniq[new].tolist(), chunk_first_row[new].tolist(), strict=True))
        origin = np.where(new, chunk_first_row, prev)[inverse]
        is_dup = elem_rows != origin
        dup[idx] = is_dup
        first[idx] = np.where(is_dup, origin, -1)
        return dup, first


class _UniquenessBase(Rule):
    dimension = Dimension.UNIQUENESS
    scope = RuleScope.RECORD
    category = "uniqueness"

    def begin(self, ctx: DatasetContext) -> None:
        self.tracker = _SeenTracker()

    def _key_columns(self, df: pd.DataFrame) -> list[str]:
        raise NotImplementedError

    def _evaluate_keys(self, df: pd.DataFrame, cols: list[str], skip_nulls: bool) -> RecordOutcome:
        keys = df[cols]
        skipped = keys.isna().any(axis=1).to_numpy() if skip_nulls else np.zeros(len(df), dtype=bool)
        hashes = hash_values(keys)
        rows = df.index.to_numpy()
        dup, first = self.tracker.check(hashes, rows, ~skipped)
        reasons = np.full(len(df), None, dtype=object)
        reasons[dup] = [f"duplicate of row {f}" for f in first[dup].tolist()]
        if len(cols) == 1:
            values = keys[cols[0]]
        else:
            values = pd.Series(None, index=df.index, dtype=object)
            if dup.any():
                values[dup] = keys[dup].astype("str").fillna("<null>").agg("|".join, axis=1)
        return outcome(dup, skipped, values=values, reasons=reasons, column=self.display_column)

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        raise NotImplementedError


class UniqueColumnConfig(RuleConfig):
    column: str = Field(min_length=1)


class UniqueColumn(_UniquenessBase):
    code = "UNIQUE_COLUMN"
    name = "Unique column"
    description = "Values in the column must be unique across the dataset."
    default_severity = Severity.ERROR
    Config = UniqueColumnConfig
    explanation = (
        "Every occurrence after the first fails. Nulls are skipped. Comparison uses the "
        "canonical text form, so 1 and 1.0 are equal."
    )

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        return self._evaluate_keys(df, [self.config.column], skip_nulls=True)


class CompositeUniqueConfig(RuleConfig):
    columns: list[str] = Field(min_length=2)

    @field_validator("columns")
    @classmethod
    def _distinct(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("columns must be distinct")
        return v


class CompositeUniqueness(_UniquenessBase):
    code = "COMPOSITE_UNIQUENESS"
    name = "Composite uniqueness"
    description = "The combination of the selected columns must be unique."
    default_severity = Severity.ERROR
    Config = CompositeUniqueConfig
    explanation = "Records with a null in any key column are skipped. Later repeats of a key fail."

    def required_columns(self, ctx: DatasetContext) -> list[str]:
        return list(self.config.columns)

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        return self._evaluate_keys(df, list(self.config.columns), skip_nulls=True)


class DuplicateRowConfig(RuleConfig):
    columns: list[str] | None = Field(default=None, description="Columns to compare; default all columns")


class DuplicateRow(_UniquenessBase):
    code = "DUPLICATE_ROW"
    name = "Duplicate record"
    description = "Records must not be exact duplicates of an earlier record."
    default_severity = Severity.WARNING
    Config = DuplicateRowConfig
    explanation = "A record identical in every compared column (nulls equal) to an earlier one fails."

    def begin(self, ctx: DatasetContext) -> None:
        super().begin(ctx)
        self.cols = list(self.config.columns) if self.config.columns else list(ctx.columns)

    def required_columns(self, ctx: DatasetContext) -> list[str]:
        return list(self.config.columns) if self.config.columns else list(ctx.columns)

    @property
    def display_column(self) -> str | None:
        return ",".join(self.config.columns) if self.config.columns else "*"

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        res = self._evaluate_keys(df, self.cols, skip_nulls=False)
        res.values = None
        return res

    def message(self, value: Any, reason: str | None) -> str:
        return f"record is an exact {reason}" if reason else "duplicate record"
