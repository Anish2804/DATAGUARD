"""Schema rules (DATASET scope; they read metadata, not records)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field, model_validator

from app.schema_drift.diff import compare_schemas
from app.validation.base import (
    AggregateCheck,
    DatasetContext,
    Dimension,
    Rule,
    RuleConfig,
    RuleScope,
    Severity,
)


class _SchemaRule(Rule):
    dimension = Dimension.SCHEMA
    scope = RuleScope.DATASET
    category = "schema"

    def required_columns(self, ctx: DatasetContext) -> list[str]:
        return []

    @property
    def display_column(self) -> str | None:
        return None


class RequiredColumnsConfig(RuleConfig):
    columns: list[str] = Field(min_length=1)


class RequiredColumns(_SchemaRule):
    code = "REQUIRED_COLUMNS"
    name = "Required columns"
    description = "All listed columns must exist in the dataset."
    default_severity = Severity.CRITICAL
    Config = RequiredColumnsConfig
    explanation = "One check per required column. A missing column fails its check."

    def finalize(self, ctx: DatasetContext) -> list[AggregateCheck]:
        present = set(ctx.columns)
        return [
            AggregateCheck(c, c in present, f"column {c!r} " + ("present" if c in present else "is missing"))
            for c in self.config.columns
        ]


class UnexpectedColumnsConfig(RuleConfig):
    allowed_columns: list[str] = Field(min_length=1)


class UnexpectedColumns(_SchemaRule):
    code = "UNEXPECTED_COLUMNS"
    name = "Unexpected columns"
    description = "The dataset must not contain columns outside the approved list."
    default_severity = Severity.WARNING
    Config = UnexpectedColumnsConfig
    explanation = "One check per dataset column. A column not in allowed_columns fails."

    def finalize(self, ctx: DatasetContext) -> list[AggregateCheck]:
        allowed = set(self.config.allowed_columns)
        return [
            AggregateCheck(c, c in allowed, f"column {c!r} " + ("approved" if c in allowed else "is not approved"))
            for c in ctx.columns
        ]


DriftKind = Literal["added", "removed", "type_changed", "nullability_changed"]


class SchemaDriftConfig(RuleConfig):
    baseline_id: uuid.UUID | None = None
    baseline_schema: dict[str, Any] | None = None
    fail_on: list[DriftKind] = Field(
        default_factory=lambda: ["added", "removed", "type_changed", "nullability_changed"]
    )

    @model_validator(mode="after")
    def _one_source(self) -> SchemaDriftConfig:
        if (self.baseline_id is None) == (self.baseline_schema is None):
            raise ValueError("provide exactly one of baseline_id or baseline_schema")
        if self.baseline_schema is not None and not isinstance(self.baseline_schema.get("columns"), list):
            raise ValueError("baseline_schema must contain a 'columns' list")
        return self


class SchemaDrift(_SchemaRule):
    code = "SCHEMA_DRIFT"
    name = "Schema drift"
    description = "The dataset schema must match a stored baseline."
    default_severity = Severity.ERROR
    Config = SchemaDriftConfig
    explanation = (
        "One check per column in the union of baseline and dataset columns. A column fails when "
        "it shows a drift kind listed in fail_on."
    )

    def finalize(self, ctx: DatasetContext) -> list[AggregateCheck]:
        if self.config.baseline_schema is not None:
            baseline = self.config.baseline_schema
        else:
            baseline = ctx.baselines.get(str(self.config.baseline_id))
            if baseline is None:
                return [AggregateCheck("baseline", False, f"baseline {self.config.baseline_id} not found")]
        diff = compare_schemas(baseline, ctx.schema)
        fail_on = set(self.config.fail_on)
        problems: dict[str, list[str]] = {}
        if "added" in fail_on:
            for c in diff["added_columns"]:
                problems.setdefault(c, []).append("added")
        if "removed" in fail_on:
            for c in diff["removed_columns"]:
                problems.setdefault(c, []).append("removed")
        if "type_changed" in fail_on:
            for t in diff["type_changes"]:
                problems.setdefault(t["column"], []).append(f"type {t['from']} -> {t['to']}")
        if "nullability_changed" in fail_on:
            for t in diff["nullability_changes"]:
                problems.setdefault(t["column"], []).append(t["direction"])
        names = list(dict.fromkeys([c["name"] for c in baseline.get("columns", [])] + list(ctx.columns)))
        return [
            AggregateCheck(
                n,
                n not in problems,
                f"column {n!r}: " + ("; ".join(problems[n]) if n in problems else "matches baseline"),
                {"drift": problems.get(n, [])},
            )
            for n in names
        ]
