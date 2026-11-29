"""Statistical and cross-field consistency rules."""

from __future__ import annotations

from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import Field, model_validator

from app.core.frames import to_numeric
from app.validation.base import (
    AggregateCheck,
    DatasetContext,
    Dimension,
    RecordOutcome,
    Rule,
    RuleConfig,
    RuleScope,
    Severity,
    outcome,
)
from app.validation.rules.formats import _validate_formats, date_view


class RunningMoments:
    """Numerically stable streaming count/mean/M2 (Chan et al. parallel merge) plus min/max."""

    def __init__(self) -> None:
        self.n = 0
        self.mean = 0.0
        self.m2 = 0.0
        self.min = np.inf
        self.max = -np.inf

    def add(self, x: np.ndarray) -> None:
        x = x[np.isfinite(x)]
        if x.size == 0:
            return
        nb, mb = x.size, float(x.mean())
        m2b = float(((x - mb) ** 2).sum())
        n = self.n + nb
        delta = mb - self.mean
        self.mean += delta * nb / n
        self.m2 += m2b + delta**2 * self.n * nb / n
        self.n = n
        self.min = min(self.min, float(x.min()))
        self.max = max(self.max, float(x.max()))

    @property
    def std(self) -> float:
        return float(np.sqrt(self.m2 / (self.n - 1))) if self.n > 1 else 0.0


class OutlierConfig(RuleConfig):
    column: str = Field(min_length=1)
    method: Literal["iqr", "zscore"] = "iqr"
    iqr_multiplier: float = Field(default=1.5, gt=0, le=100)
    z_threshold: float = Field(default=3.0, gt=0, le=100)


class OutlierDetection(Rule):
    code = "OUTLIER_DETECTION"
    name = "Outlier detection"
    description = "Numeric values must not be statistical outliers (IQR fences or Z-score)."
    category = "statistical"
    dimension = Dimension.CONSISTENCY
    scope = RuleScope.RECORD
    default_severity = Severity.WARNING
    Config = OutlierConfig
    needs_prescan = True
    explanation = (
        "Pre-scan computes exact statistics over the whole column. IQR: fail if value < Q1 - k*IQR or "
        "> Q3 + k*IQR (k = iqr_multiplier, linear-interpolated percentiles). Z-score: fail if "
        "|x - mean| / std > z_threshold (sample std). Nulls and non-numeric values are skipped "
        "(type problems are reported by validity rules)."
    )

    def begin(self, ctx: DatasetContext) -> None:
        """Lifecycle: begin -> prescan* -> end_prescan -> evaluate*."""
        self.lower, self.upper = -np.inf, np.inf
        self.stats: dict[str, Any] = {}
        self._values: list[np.ndarray] = []
        self._moments = RunningMoments()

    def prescan(self, df: pd.DataFrame) -> None:
        v = to_numeric(df[self.config.column]).to_numpy()
        v = v[np.isfinite(v)]
        if self.config.method == "iqr":
            self._values.append(v)
        else:
            self._moments.add(v)

    def end_prescan(self) -> None:
        cfg = self.config
        if cfg.method == "iqr":
            arr = np.concatenate(self._values) if self._values else np.empty(0)
            if arr.size:
                q1, q3 = np.percentile(arr, [25, 75])
                iqr = q3 - q1
                self.lower, self.upper = q1 - cfg.iqr_multiplier * iqr, q3 + cfg.iqr_multiplier * iqr
                self.stats = {"q1": float(q1), "q3": float(q3), "iqr": float(iqr), "n": int(arr.size)}
            else:
                self.lower, self.upper, self.stats = -np.inf, np.inf, {"n": 0}
        else:
            m = self._moments
            if m.n > 1 and m.std > 0:
                self.lower = m.mean - cfg.z_threshold * m.std
                self.upper = m.mean + cfg.z_threshold * m.std
            else:
                self.lower, self.upper = -np.inf, np.inf
            self.stats = {"mean": m.mean, "std": m.std, "n": m.n}
        self.stats.update({"lower_bound": float(self.lower), "upper_bound": float(self.upper), "method": cfg.method})
        self._values = []

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        s = df[self.config.column]
        v = to_numeric(s).to_numpy()
        skipped = ~np.isfinite(v)
        with np.errstate(invalid="ignore"):
            failed = (v < self.lower) | (v > self.upper)
        reason = f"outside [{self.lower:.6g}, {self.upper:.6g}] ({self.config.method})"
        return outcome(failed, skipped, values=s, column=self.config.column, reasons=np.full(len(s), reason))


class DistributionConfig(RuleConfig):
    column: str = Field(min_length=1)
    min_mean: float | None = None
    max_mean: float | None = None
    min_std: float | None = Field(default=None, ge=0)
    max_std: float | None = Field(default=None, ge=0)
    min_value: float | None = None
    max_value: float | None = None
    max_non_numeric_percentage: float | None = Field(default=None, ge=0, le=100)

    @model_validator(mode="after")
    def _any(self) -> DistributionConfig:
        if all(
            getattr(self, f) is None
            for f in (
                "min_mean",
                "max_mean",
                "min_std",
                "max_std",
                "min_value",
                "max_value",
                "max_non_numeric_percentage",
            )
        ):
            raise ValueError("configure at least one distribution bound")
        return self


class NumericDistributionCheck(Rule):
    code = "NUMERIC_DISTRIBUTION_CHECK"
    name = "Numeric distribution"
    description = "Column-level statistics (mean, std, min, max, non-numeric share) must meet thresholds."
    category = "statistical"
    dimension = Dimension.CONSISTENCY
    scope = RuleScope.COLUMN
    default_severity = Severity.WARNING
    Config = DistributionConfig
    explanation = (
        "Exact streaming statistics over non-null values. One check per configured bound. "
        "Std is the sample standard deviation."
    )

    def begin(self, ctx: DatasetContext) -> None:
        self.moments = RunningMoments()
        self.non_null = 0
        self.non_numeric = 0

    def accumulate(self, df: pd.DataFrame) -> None:
        s = df[self.config.column]
        nn = s.notna().to_numpy()
        v = to_numeric(s).to_numpy()
        self.non_null += int(nn.sum())
        self.non_numeric += int((nn & ~np.isfinite(v)).sum())
        self.moments.add(v)

    def finalize(self, ctx: DatasetContext) -> list[AggregateCheck]:
        cfg, m = self.config, self.moments
        col = cfg.column
        observed: dict[str, Any] = {
            "count": m.n,
            "mean": m.mean if m.n else None,
            "std": m.std if m.n else None,
            "min": m.min if m.n else None,
            "max": m.max if m.n else None,
            "non_numeric": self.non_numeric,
        }
        pct_nn = 100.0 * self.non_numeric / self.non_null if self.non_null else 0.0
        checks: list[AggregateCheck] = []

        def add(name: str, value: float | None, bound: float | None, op: str) -> None:
            if bound is None:
                return
            ok = value is not None and (value >= bound if op == ">=" else value <= bound)
            shown = "n/a" if value is None else f"{value:.6g}"
            checks.append(
                AggregateCheck(
                    f"{col}.{name}",
                    ok,
                    f"{col} {name} = {shown}; required {op} {bound}",
                    {**observed, "statistic": name, "bound": bound},
                )
            )

        has = m.n > 0
        add("mean", m.mean if has else None, cfg.min_mean, ">=")
        add("mean", m.mean if has else None, cfg.max_mean, "<=")
        add("std", m.std if m.n > 1 else None, cfg.min_std, ">=")
        add("std", m.std if m.n > 1 else None, cfg.max_std, "<=")
        add("min", m.min if has else None, cfg.min_value, ">=")
        add("max", m.max if has else None, cfg.max_value, "<=")
        add("non_numeric_percentage", pct_nn, cfg.max_non_numeric_percentage, "<=")
        return checks


_OPS = {
    "lt": np.less,
    "le": np.less_equal,
    "eq": np.equal,
    "ne": np.not_equal,
    "ge": np.greater_equal,
    "gt": np.greater,
}
_OP_TEXT = {"lt": "<", "le": "<=", "eq": "==", "ne": "!=", "ge": ">=", "gt": ">"}


class CrossFieldConfig(RuleConfig):
    left_column: str = Field(min_length=1)
    operator: Literal["lt", "le", "eq", "ne", "ge", "gt"]
    right_column: str = Field(min_length=1)
    value_type: Literal["numeric", "date"] = "numeric"
    date_formats: list[str] = Field(default_factory=lambda: ["%Y-%m-%d"])

    @model_validator(mode="after")
    def _check(self) -> CrossFieldConfig:
        if self.left_column == self.right_column:
            raise ValueError("left_column and right_column must differ")
        _validate_formats(self.date_formats)
        return self


class CrossFieldComparison(Rule):
    code = "CROSS_FIELD_COMPARISON"
    name = "Cross-field comparison"
    description = "Two columns of the same record must satisfy a comparison (e.g. start_date <= end_date)."
    category = "consistency"
    dimension = Dimension.CONSISTENCY
    scope = RuleScope.RECORD
    default_severity = Severity.ERROR
    Config = CrossFieldConfig
    explanation = (
        "Records where either side is null or not parseable as value_type are skipped "
        "(validity rules report unparseable values)."
    )

    def required_columns(self, ctx: DatasetContext) -> list[str]:
        return [self.config.left_column, self.config.right_column]

    @property
    def display_column(self) -> str | None:
        return f"{self.config.left_column},{self.config.right_column}"

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        cfg = self.config
        left, right = df[cfg.left_column], df[cfg.right_column]
        if cfg.value_type == "numeric":
            lv, rv = to_numeric(left).to_numpy(), to_numeric(right).to_numpy()
            skipped = ~np.isfinite(lv) | ~np.isfinite(rv)
        else:
            ld = date_view(left, list(cfg.date_formats))
            rd = date_view(right, list(cfg.date_formats))
            skipped = (ld.isna() | rd.isna()).to_numpy()
            lv = ld.to_numpy(dtype="datetime64[ns]").astype("int64")
            rv = rd.to_numpy(dtype="datetime64[ns]").astype("int64")
        with np.errstate(invalid="ignore"):
            ok = _OPS[cfg.operator](lv, rv)
        values = pd.Series(None, index=df.index, dtype=object)
        failed = ~ok & ~skipped
        if failed.any():
            values[failed] = (
                left[failed].astype("str").fillna("<null>") + " vs " + right[failed].astype("str").fillna("<null>")
            ).to_numpy()
        reason = f"{cfg.left_column} {_OP_TEXT[cfg.operator]} {cfg.right_column} is false"
        return outcome(~ok, skipped, values=values, column=self.display_column, reasons=np.full(len(df), reason))
