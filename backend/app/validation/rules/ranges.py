"""Range and domain rules."""

from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pandas as pd
from pydantic import Field, field_validator, model_validator

from app.core.frames import as_text, to_numeric
from app.validation.base import (
    Dimension,
    RecordOutcome,
    Rule,
    RuleConfig,
    RuleScope,
    Severity,
    outcome,
)
from app.validation.rules.formats import _validate_formats, date_view


class NumericMinMaxConfig(RuleConfig):
    column: str = Field(min_length=1)
    min: float | None = None
    max: float | None = None
    inclusive: bool = True

    @model_validator(mode="after")
    def _bounds(self) -> NumericMinMaxConfig:
        if self.min is None and self.max is None:
            raise ValueError("at least one of min or max is required")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("min must be <= max")
        return self


class NumericMinMax(Rule):
    code = "NUMERIC_MIN_MAX"
    name = "Numeric range"
    description = "Numeric values must lie within configured bounds."
    category = "range"
    dimension = Dimension.VALIDITY
    scope = RuleScope.RECORD
    default_severity = Severity.ERROR
    Config = NumericMinMaxConfig
    explanation = "Nulls are skipped. Non-numeric values fail with 'not numeric' (D5). Bounds inclusive by default."

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        cfg = self.config
        s = df[cfg.column]
        skipped = s.isna().to_numpy()
        v = to_numeric(s).to_numpy()
        not_num = np.isnan(v) & ~skipped
        too_low = np.zeros(len(v), dtype=bool)
        too_high = np.zeros(len(v), dtype=bool)
        with np.errstate(invalid="ignore"):
            if cfg.min is not None:
                too_low = (v < cfg.min) if cfg.inclusive else (v <= cfg.min)
            if cfg.max is not None:
                too_high = (v > cfg.max) if cfg.inclusive else (v >= cfg.max)
        failed = not_num | too_low | too_high
        reasons = np.full(len(v), None, dtype=object)
        reasons[too_low] = f"below minimum {cfg.min}"
        reasons[too_high] = f"above maximum {cfg.max}"
        reasons[not_num] = "not numeric"
        return outcome(failed, skipped, values=s, column=cfg.column, reasons=reasons)


class StringLengthConfig(RuleConfig):
    column: str = Field(min_length=1)
    min_length: int | None = Field(default=None, ge=0)
    max_length: int | None = Field(default=None, ge=0)
    strip_whitespace: bool = False

    @model_validator(mode="after")
    def _bounds(self) -> StringLengthConfig:
        if self.min_length is None and self.max_length is None:
            raise ValueError("at least one of min_length or max_length is required")
        if self.min_length is not None and self.max_length is not None and self.min_length > self.max_length:
            raise ValueError("min_length must be <= max_length")
        return self


class StringLength(Rule):
    code = "STRING_LENGTH"
    name = "String length"
    description = "String length (in characters) must lie within configured bounds."
    category = "range"
    dimension = Dimension.VALIDITY
    scope = RuleScope.RECORD
    default_severity = Severity.WARNING
    Config = StringLengthConfig
    explanation = "Length counts Unicode code points. Non-string values are measured on their text form. Nulls skipped."

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        cfg = self.config
        s = df[cfg.column]
        text = as_text(s)
        if cfg.strip_whitespace:
            text = text.str.strip()
        n = text.str.len().to_numpy(dtype="float64", na_value=np.nan)
        failed = np.zeros(len(n), dtype=bool)
        reasons = np.full(len(n), None, dtype=object)
        with np.errstate(invalid="ignore"):
            if cfg.min_length is not None:
                short = n < cfg.min_length
                failed |= short
                reasons[short] = f"shorter than {cfg.min_length} characters"
            if cfg.max_length is not None:
                long_ = n > cfg.max_length
                failed |= long_
                reasons[long_] = f"longer than {cfg.max_length} characters"
        return outcome(failed, s.isna().to_numpy(), values=s, column=cfg.column, reasons=reasons)


class AllowedValuesConfig(RuleConfig):
    column: str = Field(min_length=1)
    allowed_values: list[str | int | float | bool] = Field(min_length=1, max_length=10_000)
    case_sensitive: bool = True
    strip_whitespace: bool = False


class AllowedValues(Rule):
    code = "ALLOWED_VALUES"
    name = "Allowed values"
    description = "Values must belong to an approved set."
    category = "range"
    dimension = Dimension.VALIDITY
    scope = RuleScope.RECORD
    default_severity = Severity.ERROR
    Config = AllowedValuesConfig
    explanation = "Comparison on canonical text (1 == 1.0 == '1'). Case-sensitive by default. Nulls skipped."

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        cfg = self.config
        s = df[cfg.column]
        text = as_text(s)
        allowed = as_text(pd.Series(list(cfg.allowed_values), dtype=object)).tolist()
        if cfg.strip_whitespace:
            text = text.str.strip()
            allowed = [a.strip() for a in allowed]
        if not cfg.case_sensitive:
            text = text.str.lower()
            allowed = [a.lower() for a in allowed]
        ok = text.isin(set(allowed)).to_numpy(dtype=bool)
        return outcome(
            ~ok,
            s.isna().to_numpy(),
            values=s,
            column=cfg.column,
            reasons=np.full(len(s), "value is not in the allowed set"),
        )


class DateRangeConfig(RuleConfig):
    column: str = Field(min_length=1)
    min_date: date | datetime | None = None
    max_date: date | datetime | None = None
    formats: list[str] = Field(default_factory=lambda: ["%Y-%m-%d"], min_length=1)

    @field_validator("formats")
    @classmethod
    def _check_formats(cls, v: list[str]) -> list[str]:
        return _validate_formats(v)

    @model_validator(mode="after")
    def _bounds(self) -> DateRangeConfig:
        if self.min_date is None and self.max_date is None:
            raise ValueError("at least one of min_date or max_date is required")
        if self.min_date and self.max_date and pd.Timestamp(self.min_date) > pd.Timestamp(self.max_date):
            raise ValueError("min_date must be <= max_date")
        return self


class DateRange(Rule):
    code = "DATE_RANGE"
    name = "Date range"
    description = "Dates must lie within configured boundaries (inclusive)."
    category = "range"
    dimension = Dimension.VALIDITY
    scope = RuleScope.RECORD
    default_severity = Severity.ERROR
    Config = DateRangeConfig
    explanation = (
        "Values are parsed with the configured formats. Unparseable values fail with 'not a valid date' "
        "(D5). Bounds are inclusive. Nulls skipped."
    )

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        cfg = self.config
        s = df[cfg.column]
        skipped = s.isna().to_numpy()
        d = date_view(s, list(cfg.formats))
        invalid = d.isna().to_numpy() & ~skipped
        failed = invalid.copy()
        reasons = np.full(len(s), None, dtype=object)
        if cfg.min_date is not None:
            lo = (d < pd.Timestamp(cfg.min_date)).to_numpy(dtype=bool)
            failed |= lo
            reasons[lo] = f"before {cfg.min_date}"
        if cfg.max_date is not None:
            hi_bound = pd.Timestamp(cfg.max_date)
            if isinstance(cfg.max_date, date) and not isinstance(cfg.max_date, datetime):
                hi = (d >= hi_bound + pd.Timedelta(days=1)).to_numpy(dtype=bool)
            else:
                hi = (d > hi_bound).to_numpy(dtype=bool)
            failed |= hi
            reasons[hi] = f"after {cfg.max_date}"
        reasons[invalid] = "not a valid date"
        return outcome(failed, skipped, values=s, column=cfg.column, reasons=reasons)
