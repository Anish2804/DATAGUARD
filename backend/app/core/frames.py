"""DataFrame helpers shared by profiling, validation and cleaning."""

from __future__ import annotations

import numpy as np
import pandas as pd
from pandas.api import types as pdt

_MAX_EXACT_FLOAT_INT = 2**53


def is_string_like(s: pd.Series) -> bool:
    return pdt.is_string_dtype(s.dtype) or s.dtype == object


def _canon_scalar(v: object) -> object:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return np.nan
    if isinstance(v, bool | np.bool_):
        return "True" if v else "False"
    if isinstance(v, float | np.floating) and float(v).is_integer() and abs(v) < _MAX_EXACT_FLOAT_INT:
        return str(int(v))
    return str(v)


def canonical_strings(s: pd.Series) -> pd.Series:
    """Map values to a dtype-independent string form so that 1, 1.0 and "1" hash identically.

    Needed because the same column can arrive as int64 in one chunk and float64 (nulls present)
    or object (mixed JSON types) in another. Nulls stay null.
    """
    if pdt.is_string_dtype(s.dtype) and s.dtype != object:
        return s
    if pdt.is_bool_dtype(s.dtype):
        return s.map({True: "True", False: "False"}).astype("str")
    if pdt.is_integer_dtype(s.dtype):
        return s.astype("str")
    if pdt.is_float_dtype(s.dtype):
        vals = s.to_numpy(dtype="float64", na_value=np.nan)
        integral = np.isfinite(vals) & (np.mod(vals, 1) == 0) & (np.abs(vals) < _MAX_EXACT_FLOAT_INT)
        out = np.where(integral, np.where(integral, vals, 0).astype("int64").astype(str), vals.astype(str))
        res = pd.Series(out, index=s.index, dtype="str")
        res[np.isnan(vals)] = np.nan
        return res
    if pdt.is_datetime64_any_dtype(s.dtype):
        res = s.dt.strftime("%Y-%m-%dT%H:%M:%S.%f")
        return res.astype("str")
    return s.map(_canon_scalar).astype("str")


def hash_values(frame: pd.DataFrame | pd.Series) -> np.ndarray:
    """64-bit hash per row of the canonical string form (nulls hash consistently)."""
    if isinstance(frame, pd.Series):
        frame = frame.to_frame()
    canon = pd.DataFrame({c: canonical_strings(frame[c]) for c in frame.columns}, index=frame.index)
    return pd.util.hash_pandas_object(canon, index=False).to_numpy()


def null_mask(s: pd.Series) -> np.ndarray:
    return s.isna().to_numpy()


def as_text(s: pd.Series) -> pd.Series:
    """String view of a series for text-based rules; nulls preserved."""
    if pdt.is_string_dtype(s.dtype) and s.dtype != object:
        return s
    return canonical_strings(s)


def to_numeric(s: pd.Series) -> pd.Series:
    """Numeric view: non-parseable values become NaN. Booleans are not treated as numbers."""
    if pdt.is_bool_dtype(s.dtype):
        return pd.Series(np.nan, index=s.index, dtype="float64")
    if pdt.is_numeric_dtype(s.dtype):
        return s.astype("float64")
    if s.dtype == object:
        s = s.map(lambda v: np.nan if isinstance(v, bool) else v)
    text = s.astype("str") if s.dtype == object else s
    out = pd.to_numeric(text.str.strip(), errors="coerce").astype("float64")
    return out.where(np.isfinite(out))


def preview(v: object, limit: int = 200) -> str | None:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return None
    text = str(v)
    return text if len(text) <= limit else text[:limit] + "…"
