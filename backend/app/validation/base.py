"""Rule framework.

A rule class declares metadata plus a Pydantic config model. An *instance* is one configured
application of the rule inside a validation plan.

Scopes (DESIGN_DECISIONS.md D8):
* RECORD rules return a `RecordOutcome` per chunk (boolean masks aligned with the chunk rows).
* COLUMN / DATASET rules accumulate state and return `AggregateCheck`s from `finalize()`.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any, ClassVar

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict


class RuleScope(enum.StrEnum):
    RECORD = "RECORD"
    COLUMN = "COLUMN"
    DATASET = "DATASET"


class Dimension(enum.StrEnum):
    COMPLETENESS = "completeness"
    UNIQUENESS = "uniqueness"
    VALIDITY = "validity"
    CONSISTENCY = "consistency"
    SCHEMA = "schema_compliance"


class Severity(enum.StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class RuleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(slots=True)
class DatasetContext:
    """What a rule may know about the dataset before reading records."""

    columns: list[str]
    schema: dict[str, Any] = field(default_factory=dict)  # dataset.schema JSON
    file_format: str = "csv"
    record_count: int | None = None
    baselines: dict[str, dict[str, Any]] = field(default_factory=dict)  # baseline_id -> schema


@dataclass(slots=True)
class RecordOutcome:
    failed: np.ndarray  # bool, len == chunk rows
    skipped: np.ndarray  # bool, len == chunk rows (never overlaps failed)
    values: pd.Series | None = None  # value shown in issues for failing rows
    reasons: np.ndarray | None = None  # optional per-row reason strings (only read where failed)
    column: str | None = None


@dataclass(slots=True)
class AggregateCheck:
    target: str  # column name or check name
    passed: bool
    message: str
    observed: dict[str, Any] = field(default_factory=dict)


class Rule:
    code: ClassVar[str]
    name: ClassVar[str]
    description: ClassVar[str]
    category: ClassVar[str]
    dimension: ClassVar[Dimension]
    scope: ClassVar[RuleScope]
    default_severity: ClassVar[Severity] = Severity.ERROR
    Config: ClassVar[type[RuleConfig]]
    needs_prescan: ClassVar[bool] = False
    explanation: ClassVar[str] = ""

    def __init__(self, config: RuleConfig, index: int = 0, severity: Severity | None = None) -> None:
        self.config = config
        self.index = index
        self.severity = severity or self.default_severity

    # -- planning -------------------------------------------------------------------------
    def required_columns(self, ctx: DatasetContext) -> list[str]:
        col = getattr(self.config, "column", None)
        return [col] if col else []

    def prescan_columns(self, ctx: DatasetContext) -> list[str]:
        return self.required_columns(ctx) if self.needs_prescan else []

    @property
    def display_column(self) -> str | None:
        col = getattr(self.config, "column", None)
        if col:
            return col
        cols = getattr(self.config, "columns", None)
        return ",".join(cols) if cols else None

    # -- lifecycle ------------------------------------------------------------------------
    def begin(self, ctx: DatasetContext) -> None:  # noqa: B027 - optional hook
        """Called once before the main pass."""

    def prescan(self, df: pd.DataFrame) -> None:  # noqa: B027
        """Called per chunk during the pre-scan (only if needs_prescan)."""

    def end_prescan(self) -> None:  # noqa: B027
        pass

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        """RECORD rules: evaluate one chunk. COLUMN rules may accumulate here and return None-like."""
        raise NotImplementedError

    def accumulate(self, df: pd.DataFrame) -> None:  # noqa: B027
        """COLUMN rules: accumulate chunk statistics."""

    def finalize(self, ctx: DatasetContext) -> list[AggregateCheck]:
        return []

    # -- messages -------------------------------------------------------------------------
    def message(self, value: Any, reason: str | None) -> str:
        col = self.display_column or "record"
        base = f"{col}: {reason}" if reason else f"{col} failed {self.code}"
        return base if value is None else f"{base} (value: {value!r})"

    # -- metadata -------------------------------------------------------------------------
    @classmethod
    def metadata(cls) -> dict[str, Any]:
        return {
            "rule_code": cls.code,
            "name": cls.name,
            "description": cls.description,
            "category": cls.category,
            "dimension": cls.dimension.value,
            "scope": cls.scope.value,
            "default_severity": cls.default_severity.value,
            "configuration_schema": cls.Config.model_json_schema(),
            "explanation": cls.explanation,
        }


def outcome(failed: np.ndarray, skipped: np.ndarray, **kw: Any) -> RecordOutcome:
    failed = np.asarray(failed, dtype=bool) & ~np.asarray(skipped, dtype=bool)
    return RecordOutcome(failed=failed, skipped=np.asarray(skipped, dtype=bool), **kw)
