"""Missing-data rules."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from pydantic import Field

from app.core.frames import as_text, is_string_like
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


def blank_mask(s: pd.Series) -> np.ndarray:
    """True where a non-null string value is empty or whitespace-only."""
    if not is_string_like(s):
        return np.zeros(len(s), dtype=bool)
    t = as_text(s)
    return (t.str.strip() == "").fillna(False).to_numpy(dtype=bool)


class RequiredNotNullConfig(RuleConfig):
    column: str = Field(min_length=1)
    treat_blank_as_null: bool = False


class RequiredNotNull(Rule):
    code = "REQUIRED_NOT_NULL"
    name = "Required value"
    description = "Every record must have a non-null value in the column."
    category = "missing_data"
    dimension = Dimension.COMPLETENESS
    scope = RuleScope.RECORD
    default_severity = Severity.ERROR
    Config = RequiredNotNullConfig
    explanation = (
        "Null cells fail. With treat_blank_as_null, whitespace-only strings also fail. "
        "No record is skipped by this rule."
    )

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        s = df[self.config.column]
        failed = s.isna().to_numpy()
        reasons = None
        if self.config.treat_blank_as_null:
            blanks = blank_mask(s)
            reasons = np.where(blanks, "value is blank", "value is null")
            failed = failed | blanks
        return outcome(
            failed,
            np.zeros(len(s), dtype=bool),
            values=s,
            column=self.config.column,
            reasons=reasons if reasons is not None else np.full(len(s), "value is null"),
        )


class BlankStringConfig(RuleConfig):
    column: str = Field(min_length=1)


class BlankStringCheck(Rule):
    code = "BLANK_STRING_CHECK"
    name = "Blank string"
    description = "String values must not be empty or whitespace-only."
    category = "missing_data"
    dimension = Dimension.COMPLETENESS
    scope = RuleScope.RECORD
    default_severity = Severity.WARNING
    Config = BlankStringConfig
    explanation = (
        "Nulls are skipped (REQUIRED_NOT_NULL covers them). Non-string values such as numbers are evaluated and pass."
    )

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        s = df[self.config.column]
        return outcome(
            blank_mask(s),
            s.isna().to_numpy(),
            values=s,
            column=self.config.column,
            reasons=np.full(len(s), "value is empty or whitespace-only"),
        )


class MissingThresholdConfig(RuleConfig):
    column: str = Field(min_length=1)
    max_missing_percentage: float = Field(ge=0, le=100)
    treat_blank_as_missing: bool = True


class MissingValueThreshold(Rule):
    code = "MISSING_VALUE_THRESHOLD"
    name = "Missing value threshold"
    description = "The percentage of missing values in a column must not exceed a limit."
    category = "missing_data"
    dimension = Dimension.COMPLETENESS
    scope = RuleScope.COLUMN
    default_severity = Severity.WARNING
    Config = MissingThresholdConfig
    explanation = "One check per column: passes when missing% <= max_missing_percentage."

    def begin(self, ctx: DatasetContext) -> None:
        self.total = 0
        self.missing = 0

    def accumulate(self, df: pd.DataFrame) -> None:
        s = df[self.config.column]
        m = s.isna().to_numpy()
        if self.config.treat_blank_as_missing:
            m = m | blank_mask(s)
        self.total += len(s)
        self.missing += int(m.sum())

    def finalize(self, ctx: DatasetContext) -> list[AggregateCheck]:
        pct = 100.0 * self.missing / self.total if self.total else 0.0
        passed = pct <= self.config.max_missing_percentage
        observed: dict[str, Any] = {
            "missing": self.missing,
            "total": self.total,
            "missing_percentage": round(pct, 4),
            "limit_percentage": self.config.max_missing_percentage,
        }
        verb = "within" if passed else "exceeds"
        return [
            AggregateCheck(
                self.config.column,
                passed,
                f"{self.config.column}: {pct:.2f}% missing {verb} limit {self.config.max_missing_percentage}%",
                observed,
            )
        ]
