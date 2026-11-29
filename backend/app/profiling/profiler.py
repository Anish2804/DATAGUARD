"""Streaming dataset profiler.

Each column gets a `ColumnAccumulator` that is updated chunk by chunk and finalised once.
Exactness of every statistic is reported (DESIGN_DECISIONS.md D14).
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
from pandas.api import types as pdt

from app.core.frames import canonical_strings, hash_values

DATE_FORMATS = [
    "%Y-%m-%d",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y/%m/%d",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
]
BOOL_TOKENS = {"true", "false", "yes", "no", "t", "f", "y", "n"}
INT_RE = r"[+-]?\d+"
NUM_RE = r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?"


@dataclass(slots=True)
class ProfilerLimits:
    exact_limit: int = 5_000_000
    max_distinct: int = 1_000_000
    max_freq_keys: int = 50_000
    pattern_sample: int = 50_000
    type_threshold: float = 0.95
    top_k: int = 20
    histogram_bins: int = 20


def detect_date_format(values: pd.Series, threshold: float = 0.8) -> str | None:
    sample = values.head(1000)
    if sample.empty:
        return None
    best, best_rate = None, 0.0
    for fmt in DATE_FORMATS:
        rate = pd.to_datetime(sample, format=fmt, errors="coerce").notna().mean()
        if rate > best_rate:
            best, best_rate = fmt, rate
    return best if best_rate >= threshold else None


def _parse_dates(s: pd.Series, fmt: str) -> pd.Series:
    parsed = pd.to_datetime(s, format=fmt, errors="coerce", utc="%z" in fmt)
    if getattr(parsed.dt, "tz", None) is not None:
        parsed = parsed.dt.tz_convert(None)
    return parsed


@dataclass
class ColumnAccumulator:
    name: str
    position: int
    limits: ProfilerLimits
    native_type: str | None = None
    total: int = 0
    nulls: int = 0
    blanks: int = 0
    # type candidate counts over non-null values
    n_int: int = 0
    n_float: int = 0
    n_bool: int = 0
    n_date: int = 0
    native_kind: str | None = None  # numeric / boolean / datetime / text
    date_format: str | None = None
    date_format_checked: bool = False
    # numeric
    num_values: list[np.ndarray] = field(default_factory=list)
    num_stored: int = 0
    num_seen: int = 0
    num_exact: bool = True
    rng: np.random.Generator = field(default_factory=lambda: np.random.default_rng(42))
    reservoir: np.ndarray | None = None
    # distinct / frequency
    hashes: set[int] = field(default_factory=set)
    distinct_exact: bool = True
    freq: pd.Series | None = None  # value -> count (vectorised merge per chunk)
    freq_exact: bool = True
    n_identifier_like: int = 0  # integer-like text with a leading '+' or '0' (phone numbers, codes)
    # strings
    len_min: int | None = None
    len_max: int | None = None
    len_sum: int = 0
    len_n: int = 0
    patterns: Counter[str] = field(default_factory=Counter)
    pattern_seen: int = 0
    # dates
    date_min: pd.Timestamp | None = None
    date_max: pd.Timestamp | None = None
    date_months: Counter[str] = field(default_factory=Counter)
    # booleans
    true_count: int = 0

    # ------------------------------------------------------------------------------- update
    def add_missing_rows(self, n: int) -> None:
        """Column absent from `n` records (JSON key missing): counted as null."""
        self.total += n
        self.nulls += n

    def update(self, s: pd.Series) -> None:
        self.total += len(s)
        isna = s.isna()
        n_null = int(isna.sum())
        self.nulls += n_null
        v = s[~isna]
        if v.empty:
            return
        dtype = v.dtype
        if pdt.is_bool_dtype(dtype):
            self._set_kind("boolean")
            self.n_bool += len(v)
            self.true_count += int(v.sum())
        elif pdt.is_numeric_dtype(dtype):
            self._set_kind("numeric")
            arr = v.to_numpy(dtype="float64")
            arr = arr[np.isfinite(arr)]
            self.n_float += len(arr)
            self.n_int += int((np.mod(arr, 1) == 0).sum())
            self._add_numeric(arr)
        elif pdt.is_datetime64_any_dtype(dtype):
            self._set_kind("datetime")
            self.n_date += len(v)
            self._add_dates(v)
        else:
            self._set_kind("text")
            text = v if (pdt.is_string_dtype(dtype) and dtype != object) else canonical_strings(v)
            self._update_text(text)
        self._update_distinct(v)

    def _set_kind(self, kind: str) -> None:
        if self.native_kind is None:
            self.native_kind = kind
        elif self.native_kind != kind:
            self.native_kind = "mixed" if {self.native_kind, kind} != {"numeric", "text"} else "text"

    def _update_text(self, t: pd.Series) -> None:
        stripped = t.str.strip()
        self.blanks += int((stripped == "").sum())
        lengths = t.str.len().to_numpy()
        self.len_min = int(lengths.min()) if self.len_min is None else min(self.len_min, int(lengths.min()))
        self.len_max = int(lengths.max()) if self.len_max is None else max(self.len_max, int(lengths.max()))
        self.len_sum += int(lengths.sum())
        self.len_n += len(lengths)

        int_like = stripped.str.fullmatch(INT_RE).to_numpy(dtype=bool, na_value=False)
        self.n_int += int(int_like.sum())
        if int_like.any():
            lead = stripped[int_like].str.match(r"\+|0\d").to_numpy(dtype=bool, na_value=False)
            self.n_identifier_like += int(lead.sum())
        # Only values that look numeric go through the (comparatively slow) numeric parser.
        num_like = stripped.str.fullmatch(NUM_RE).to_numpy(dtype=bool, na_value=False)
        finite = np.zeros(len(stripped), dtype=bool)
        if num_like.any():
            nums = pd.to_numeric(stripped[num_like], errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
            ok = np.isfinite(nums)
            finite[np.flatnonzero(num_like)[ok]] = True
            self.n_float += int(ok.sum())
            if ok.any():
                self._add_numeric(nums[ok])
        self.n_bool += int(stripped.str.lower().isin(BOOL_TOKENS).sum())

        if not self.date_format_checked:
            non_numeric = stripped[~finite]
            if len(non_numeric) >= max(1, int(0.5 * len(stripped))):
                self.date_format = detect_date_format(non_numeric)
            self.date_format_checked = True
        if self.date_format:
            parsed = _parse_dates(stripped, self.date_format)
            ok = parsed.dropna()
            self.n_date += len(ok)
            if not ok.empty:
                self._add_dates(ok)

        if self.pattern_seen < self.limits.pattern_sample:
            take = t.head(self.limits.pattern_sample - self.pattern_seen)
            self.pattern_seen += len(take)
            shapes = (
                take.str.slice(0, 30)
                .str.replace(r"[A-Z]", "A", regex=True)
                .str.replace(r"[a-z]", "a", regex=True)
                .str.replace(r"[0-9]", "9", regex=True)
            )
            self.patterns.update(shapes.value_counts().to_dict())

    def _add_numeric(self, arr: np.ndarray) -> None:
        if arr.size == 0:
            return
        start = self.num_seen
        self.num_seen += arr.size
        lim = self.limits.exact_limit
        if self.num_stored + arr.size <= lim and self.reservoir is None:
            self.num_values.append(arr.copy())
            self.num_stored += arr.size
            return
        # Switch to a deterministic reservoir sample (Algorithm R, vectorised per chunk).
        if self.reservoir is None:
            existing = np.concatenate(self.num_values) if self.num_values else np.empty(0)
            room = lim - existing.size
            self.reservoir = np.concatenate([existing, arr[:room]])
            self.num_values = []
            self.num_stored = self.reservoir.size
            arr, start = arr[room:], start + room
            self.num_exact = False
        if arr.size == 0:
            return
        idx = np.arange(start + 1, start + arr.size + 1)
        j = (self.rng.random(arr.size) * idx).astype(np.int64)
        accept = j < lim
        self.reservoir[j[accept]] = arr[accept]

    def _add_dates(self, d: pd.Series) -> None:
        lo, hi = d.min(), d.max()
        self.date_min = lo if self.date_min is None else min(self.date_min, lo)
        self.date_max = hi if self.date_max is None else max(self.date_max, hi)
        self.date_months.update(d.dt.strftime("%Y-%m").value_counts().to_dict())

    def _update_distinct(self, v: pd.Series) -> None:
        if self.distinct_exact:
            self.hashes.update(hash_values(v).tolist())
            if len(self.hashes) > self.limits.max_distinct:
                self.distinct_exact = False
        vc = canonical_strings(v).value_counts()
        self.freq = vc if self.freq is None else self.freq.add(vc, fill_value=0)
        if len(self.freq) > self.limits.max_freq_keys:
            self.freq = self.freq.nlargest(self.limits.max_freq_keys // 5)
            self.freq_exact = False

    # ----------------------------------------------------------------------------- finalize
    def infer_type(self) -> tuple[str, int]:
        """Return (inferred_type, values_not_matching_type)."""
        nn = self.total - self.nulls
        if nn == 0:
            return "empty", 0
        thr = self.limits.type_threshold
        if self.native_kind == "boolean":
            return "boolean", nn - self.n_bool
        if self.native_kind == "datetime":
            return "datetime", nn - self.n_date
        if self.native_kind == "numeric":
            return ("integer" if self.n_int == nn else "float"), nn - self.n_float
        if self.n_bool / nn >= thr:
            return "boolean", nn - self.n_bool
        if self.n_int / nn >= thr and self.n_identifier_like > 0.5 * self.n_int:
            # e.g. '+14155550123' or '00123': digits, but numeric statistics would be meaningless.
            return "string", 0
        decimals = self.n_float - self.n_int
        if self.n_int / nn >= thr and decimals / nn <= 1 - thr:
            return "integer", nn - self.n_int
        if self.n_float / nn >= thr:
            return "float", nn - self.n_float
        if self.n_date / nn >= thr:
            return "date", nn - self.n_date
        unique = len(self.hashes)
        if unique <= 50 and unique / nn <= 0.05:
            return "categorical", 0
        return "string", 0

    def _numeric_stats(self) -> dict[str, Any] | None:
        arr = (
            self.reservoir
            if self.reservoir is not None
            else (np.concatenate(self.num_values) if self.num_values else None)
        )
        if arr is None or arr.size == 0:
            return None
        q = np.percentile(arr, [1, 5, 25, 50, 75, 95, 99])
        iqr = q[4] - q[2]
        lo_f, hi_f = q[2] - 1.5 * iqr, q[4] + 1.5 * iqr
        outliers = arr[(arr < lo_f) | (arr > hi_f)]
        counts, edges = np.histogram(arr, bins=self.limits.histogram_bins)
        uniq_outliers = np.unique(outliers)
        return {
            "count": int(self.num_seen),
            "sampled_count": int(arr.size),
            "exact": self.num_exact,
            "min": float(arr.min()),
            "max": float(arr.max()),
            "mean": float(arr.mean()),
            "median": float(q[3]),
            "std": float(arr.std(ddof=1)) if arr.size > 1 else 0.0,
            "p01": float(q[0]),
            "p05": float(q[1]),
            "q1": float(q[2]),
            "q3": float(q[4]),
            "p95": float(q[5]),
            "p99": float(q[6]),
            "iqr": float(iqr),
            "lower_fence": float(lo_f),
            "upper_fence": float(hi_f),
            "outlier_method": "IQR (1.5 × IQR beyond Q1/Q3)",
            "outlier_count": int(outliers.size),
            "outlier_examples": [
                float(x)
                for x in (
                    uniq_outliers
                    if uniq_outliers.size <= 10
                    else np.concatenate([uniq_outliers[:5], uniq_outliers[-5:]])
                )
            ],
            "histogram": [
                {"start": float(edges[i]), "end": float(edges[i + 1]), "count": int(counts[i])}
                for i in range(len(counts))
            ],
        }

    def finalize(self) -> dict[str, Any]:
        inferred, mismatched = self.infer_type()
        nn = self.total - self.nulls
        unique = len(self.hashes)
        top = (
            []
            if self.freq is None
            else [
                (str(k), int(c))
                for k, c in self.freq.sort_values(ascending=False, kind="stable").head(self.limits.top_k).items()
            ]
        )
        out: dict[str, Any] = {
            "name": self.name,
            "position": self.position,
            "inferred_type": inferred,
            "native_type": self.native_type,
            "total_count": self.total,
            "null_count": self.nulls,
            "non_null_count": nn,
            "missing_percentage": round(100.0 * self.nulls / self.total, 4) if self.total else 0.0,
            "blank_count": self.blanks,
            "unique_count": unique,
            "unique_exact": self.distinct_exact,
            "duplicate_count": max(nn - unique, 0) if self.distinct_exact else None,
            "cardinality_ratio": round(unique / nn, 6) if nn else 0.0,
            "type_mismatch_count": mismatched,
            "type_candidates": {
                "identifier_like": self.n_identifier_like,
                "integer": self.n_int,
                "float": self.n_float,
                "boolean": self.n_bool,
                "date": self.n_date,
            },
            "distinct_examples": [k for k, _ in top[:10]],
            "top_values": [
                {"value": k, "count": c, "percentage": round(100.0 * c / nn, 4) if nn else 0} for k, c in top
            ],
            "frequency_exact": self.freq_exact,
            "numeric": None,
            "string": None,
            "date": None,
            "boolean": None,
        }
        if inferred in ("integer", "float"):
            out["numeric"] = self._numeric_stats()
        if inferred == "boolean" and self.native_kind == "boolean":
            out["boolean"] = {"true_count": self.true_count, "false_count": nn - self.true_count}
        if inferred in ("date", "datetime") and self.date_min is not None:
            out["date"] = {
                "format": self.date_format,
                "earliest": self.date_min.isoformat(),
                "latest": self.date_max.isoformat() if self.date_max is not None else None,
                "invalid_count": mismatched,
                "distribution_by_month": [{"month": m, "count": c} for m, c in sorted(self.date_months.items())],
            }
        if self.len_n and inferred in ("string", "categorical", "date"):
            out["string"] = {
                "min_length": self.len_min,
                "max_length": self.len_max,
                "avg_length": round(self.len_sum / self.len_n, 4),
                "blank_count": self.blanks,
                "pattern_distribution": [{"pattern": p, "count": c} for p, c in self.patterns.most_common(10)],
                "pattern_exact": self.pattern_seen >= self.len_n,
            }
        return out


class DatasetProfiler:
    def __init__(self, limits: ProfilerLimits | None = None, native_types: dict[str, str] | None = None) -> None:
        self.limits = limits or ProfilerLimits()
        self.native_types = native_types or {}
        self.columns: dict[str, ColumnAccumulator] = {}
        self.records = 0
        self.row_hashes: set[int] = set()
        self.duplicate_rows = 0
        self.started = time.perf_counter()

    def update(self, df: pd.DataFrame) -> None:
        for name in df.columns:
            if name not in self.columns:
                acc = ColumnAccumulator(name, len(self.columns), self.limits, self.native_types.get(name))
                acc.add_missing_rows(self.records)
                self.columns[name] = acc
        for name, acc in self.columns.items():
            if name in df.columns:
                acc.update(df[name])
            else:
                acc.add_missing_rows(len(df))
        if len(df):
            aligned = df.reindex(columns=list(self.columns))
            h = hash_values(aligned)
            before = len(self.row_hashes)
            uniq_in_chunk = np.unique(h)
            self.row_hashes.update(uniq_in_chunk.tolist())
            self.duplicate_rows += len(h) - (len(self.row_hashes) - before)
        self.records += len(df)

    def finalize(self) -> dict[str, Any]:
        cols = [acc.finalize() for acc in self.columns.values()]
        total_cells = self.records * len(cols)
        null_cells = sum(c["null_count"] for c in cols)
        blank_cells = sum(c["blank_count"] for c in cols)
        return {
            "record_count": self.records,
            "column_count": len(cols),
            "total_cells": total_cells,
            "null_cells": null_cells,
            "blank_cells": blank_cells,
            "completeness_percentage": round(100.0 * (1 - (null_cells + blank_cells) / total_cells), 4)
            if total_cells
            else 100.0,
            "duplicate_row_count": self.duplicate_rows,
            "duplicate_row_definition": "rows identical in every column to an earlier row (first kept)",
            "duration_ms": round((time.perf_counter() - self.started) * 1000, 3),
            "columns": cols,
        }
