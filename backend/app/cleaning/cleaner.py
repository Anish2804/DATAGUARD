"""Non-destructive, chunked cleaning pipeline. The original dataset file is never modified."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Literal

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.frames import as_text, hash_values, to_numeric
from app.validation.rules.formats import _validate_formats, parse_dates
from app.validation.rules.uniqueness import _SeenTracker


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RemoveDuplicates(_Op):
    type: Literal["remove_duplicates"]
    columns: list[str] | None = None


class FillNulls(_Op):
    type: Literal["fill_nulls"]
    column: str
    strategy: Literal["constant", "mean", "median", "mode"]
    value: str | int | float | bool | None = None

    @model_validator(mode="after")
    def _value(self) -> FillNulls:
        if self.strategy == "constant" and self.value is None:
            raise ValueError("strategy 'constant' requires a value")
        return self


class NormalizeWhitespace(_Op):
    type: Literal["normalize_whitespace"]
    columns: list[str] | None = None
    collapse_internal: bool = True


class ConvertType(_Op):
    type: Literal["convert_type"]
    column: str
    to: Literal["integer", "float", "string", "boolean"]


class StandardizeDates(_Op):
    type: Literal["standardize_dates"]
    column: str
    input_formats: list[str] = Field(min_length=1)
    output_format: str = "%Y-%m-%d"

    @model_validator(mode="after")
    def _fmts(self) -> StandardizeDates:
        _validate_formats([*self.input_formats, self.output_format])
        return self


class FilterInvalidRows(_Op):
    type: Literal["filter_invalid_rows"]
    validation_job_id: str


Operation = Annotated[
    RemoveDuplicates | FillNulls | NormalizeWhitespace | ConvertType | StandardizeDates | FilterInvalidRows,
    Field(discriminator="type"),
]


class CleaningPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operations: list[Operation] = Field(min_length=1, max_length=50)
    output_format: Literal["csv", "parquet", "json"] = "csv"


class OutputWriter:
    def __init__(self, path: Path, fmt: str) -> None:
        self.path, self.fmt = path, fmt
        self.rows = 0
        self._pq: pq.ParquetWriter | None = None
        self._schema: pa.Schema | None = None
        self._json_started = False

    def write(self, df: pd.DataFrame) -> None:
        if self.fmt == "csv":
            df.to_csv(self.path, mode="a", header=self.rows == 0, index=False, lineterminator="\n")
        elif self.fmt == "parquet":
            frame = df.copy()
            for c in frame.columns:
                if frame[c].dtype == object:
                    frame[c] = frame[c].map(lambda v: None if v is None or v is np.nan else str(v)).astype("str")
            if self._schema is None:
                table = pa.Table.from_pandas(frame, preserve_index=False)
                self._schema = table.schema
                self._pq = pq.ParquetWriter(self.path, self._schema)
            else:
                table = pa.Table.from_pandas(frame, schema=self._schema, preserve_index=False, safe=False)
            self._pq.write_table(table)
        else:
            with open(self.path, "a", encoding="utf-8") as fh:
                if not self._json_started:
                    fh.write("[")
                recs = df.astype(object).where(df.notna(), None).to_dict("records")
                for r in recs:
                    fh.write(("," if self._json_started else "") + json.dumps(r, default=str, ensure_ascii=False))
                    self._json_started = True
        self.rows += len(df)

    def close(self, columns: list[str]) -> None:
        if self.fmt == "parquet":
            if self._pq is not None:
                self._pq.close()
            else:
                pq.write_table(pa.table({c: pa.array([], pa.string()) for c in columns}), self.path)
        elif self.fmt == "json":
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write("]" if self._json_started else "[]")
        elif self.rows == 0:
            pd.DataFrame(columns=columns).to_csv(self.path, index=False)


class Cleaner:
    """Applies operations chunk by chunk, in the configured order.

    `column_stats` holds the profile statistics used for mean/median/mode fills (computed on the
    original dataset, so fills are deterministic and independent of chunk boundaries).
    `invalid_rows` maps validation_job_id -> sorted array of invalid row references.
    """

    def __init__(
        self,
        plan: CleaningPlan,
        columns: list[str],
        column_stats: dict[str, dict[str, Any]],
        invalid_rows: dict[str, np.ndarray] | None = None,
    ) -> None:
        self.plan = plan
        self.columns = columns
        self.stats = column_stats
        self.invalid_rows = invalid_rows or {}
        self.trackers = {i: _SeenTracker() for i, op in enumerate(plan.operations) if op.type == "remove_duplicates"}
        self.counters: list[dict[str, Any]] = [
            {"operation": op.type, "rows_affected": 0, "cells_changed": 0} for op in plan.operations
        ]
        self.fill_values: dict[int, Any] = {}
        for i, op in enumerate(plan.operations):
            if isinstance(op, FillNulls):
                self.fill_values[i] = self._fill_value(op)

    def _fill_value(self, op: FillNulls) -> Any:
        if op.strategy == "constant":
            return op.value
        st = self.stats.get(op.column) or {}
        if op.strategy in ("mean", "median"):
            num = st.get("numeric") or {}
            if op.strategy not in num:
                raise ValueError(f"column {op.column!r} has no numeric profile; cannot fill with {op.strategy}")
            return num[op.strategy]
        top = st.get("top_values") or []
        if not top:
            raise ValueError(f"column {op.column!r} has no values; cannot fill with mode")
        return top[0]["value"]

    def apply(self, df: pd.DataFrame) -> pd.DataFrame:
        for i, op in enumerate(self.plan.operations):
            c = self.counters[i]
            if isinstance(op, RemoveDuplicates):
                cols = op.columns or list(df.columns)
                dup, _ = self.trackers[i].check(hash_values(df[cols]), df.index.to_numpy(), np.ones(len(df), bool))
                c["rows_affected"] += int(dup.sum())
                df = df[~dup]
            elif isinstance(op, FilterInvalidRows):
                bad = np.isin(df.index.to_numpy(), self.invalid_rows.get(op.validation_job_id, np.empty(0)))
                c["rows_affected"] += int(bad.sum())
                df = df[~bad]
            elif isinstance(op, FillNulls):
                mask = df[op.column].isna()
                n = int(mask.sum())
                if n:
                    df = df.copy()
                    df[op.column] = df[op.column].astype(object).where(~mask, self.fill_values[i])
                c["cells_changed"] += n
            elif isinstance(op, NormalizeWhitespace):
                df = df.copy()
                for col in op.columns or list(df.columns):
                    s = df[col]
                    if not (pd.api.types.is_string_dtype(s.dtype) or s.dtype == object):
                        continue
                    t = as_text(s)
                    new = t.str.strip()
                    if op.collapse_internal:
                        new = new.str.replace(r"\s+", " ", regex=True)
                    changed = (new != t).fillna(False).to_numpy(dtype=bool)
                    c["cells_changed"] += int(changed.sum())
                    df[col] = s.astype(object).where(~changed, new)
            elif isinstance(op, ConvertType):
                df = df.copy()
                s = df[op.column]
                if op.to in ("integer", "float"):
                    num = to_numeric(s)
                    if op.to == "integer":
                        num = num.where(np.mod(num.fillna(0), 1) == 0)
                        conv = num.astype("Int64")
                    else:
                        conv = num
                    failed = (s.notna() & conv.isna()).to_numpy()
                elif op.to == "boolean":
                    t = as_text(s).str.strip().str.lower()
                    conv = t.map({"true": True, "1": True, "yes": True, "false": False, "0": False, "no": False})
                    conv = conv.astype("boolean")
                    failed = (s.notna() & conv.isna()).to_numpy()
                else:
                    conv = as_text(s)
                    failed = np.zeros(len(s), dtype=bool)
                c["cells_changed"] += int(s.notna().sum() - failed.sum())
                c.setdefault("conversion_failures_set_null", 0)
                c["conversion_failures_set_null"] += int(failed.sum())
                df[op.column] = conv
            elif isinstance(op, StandardizeDates):
                df = df.copy()
                s = df[op.column]
                parsed = parse_dates(as_text(s).str.strip(), list(op.input_formats))
                out = parsed.dt.strftime(op.output_format)
                ok = parsed.notna().to_numpy()
                c["cells_changed"] += int(ok.sum())
                c.setdefault("unparseable_left_unchanged", 0)
                c["unparseable_left_unchanged"] += int((s.notna().to_numpy() & ~ok).sum())
                df[op.column] = s.astype(object).where(~ok, out)
        return df
