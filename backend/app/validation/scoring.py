"""Explainable quality scoring (DESIGN_DECISIONS.md D9).

For each dimension d:
  record component    = 100 × (1 − R_d / N)        R_d = unique records failing ≥1 RECORD rule of d
  checks component    = 100 × passed / total        over COLUMN/DATASET checks of d
  cells component     = 100 × (1 − missing / cells) completeness only; missing = null + blank cells
  score_d             = mean of the components present
Overall = Σ w_d·score_d / Σ w_d over assessed dimensions (weights renormalised, never silently dropped).
"""

from __future__ import annotations

from typing import Any

from app.core.errors import ValidationConfigError
from app.validation.base import Dimension, RuleScope

DEFAULT_WEIGHTS: dict[str, float] = {
    Dimension.COMPLETENESS.value: 0.25,
    Dimension.UNIQUENESS.value: 0.20,
    Dimension.VALIDITY.value: 0.30,
    Dimension.CONSISTENCY.value: 0.10,
    Dimension.SCHEMA.value: 0.15,
}

EXPLANATIONS = {
    "completeness": "Share of non-missing cells (null or blank) plus record/column completeness rules.",
    "uniqueness": "Share of records that are not repeats under UNIQUE_COLUMN / COMPOSITE_UNIQUENESS / DUPLICATE_ROW.",
    "validity": "Share of records whose values pass all type, format and range rules.",
    "consistency": "Share of records passing outlier and cross-field rules, plus distribution checks.",
    "schema_compliance": "Share of schema checks (required, unexpected, drift) that pass.",
}


def validate_weights(weights: dict[str, float] | None) -> dict[str, float]:
    if weights is None:
        return dict(DEFAULT_WEIGHTS)
    unknown = set(weights) - set(DEFAULT_WEIGHTS)
    if unknown:
        raise ValidationConfigError(f"Unknown score dimensions: {sorted(unknown)}")
    merged = {**{k: 0.0 for k in DEFAULT_WEIGHTS}, **weights}
    if any(v < 0 for v in merged.values()):
        raise ValidationConfigError("Score weights must be non-negative")
    if sum(merged.values()) <= 0:
        raise ValidationConfigError("At least one score weight must be positive")
    return merged


def compute_quality_score(
    *,
    total_records: int,
    dimension_failing_records: dict[str, int],
    rule_summaries: list[dict[str, Any]],
    missing_cells: int | None,
    total_cells: int | None,
    weights: dict[str, float],
) -> dict[str, Any]:
    dims: dict[str, dict[str, Any]] = {}
    for d in DEFAULT_WEIGHTS:
        rules = [r for r in rule_summaries if r["dimension"] == d and r.get("status") == "COMPLETED"]
        record_rules = [r for r in rules if r["scope"] == RuleScope.RECORD.value]
        check_rules = [r for r in rules if r["scope"] != RuleScope.RECORD.value]
        components: list[dict[str, Any]] = []
        if record_rules and total_records > 0:
            failing = dimension_failing_records.get(d, 0)
            components.append(
                {
                    "type": "records",
                    "failing_records": failing,
                    "records_evaluated": total_records,
                    "score": round(100.0 * (1 - failing / total_records), 4),
                }
            )
        total_checks = sum(r["evaluated_count"] for r in check_rules)
        if total_checks > 0:
            passed = sum(r["passed_count"] for r in check_rules)
            components.append(
                {
                    "type": "checks",
                    "passed_checks": passed,
                    "total_checks": total_checks,
                    "score": round(100.0 * passed / total_checks, 4),
                }
            )
        if d == Dimension.COMPLETENESS.value and total_cells:
            components.append(
                {
                    "type": "cells",
                    "missing_cells": missing_cells or 0,
                    "total_cells": total_cells,
                    "score": round(100.0 * (1 - (missing_cells or 0) / total_cells), 4),
                }
            )
        score = round(sum(c["score"] for c in components) / len(components), 4) if components else None
        dims[d] = {
            "score": score,
            "assessed": score is not None,
            "configured_weight": weights[d],
            "components": components,
            "rules": [f"{r['rule_code']}#{r['rule_index']}" for r in rules],
            "explanation": EXPLANATIONS[d],
        }

    assessed = {d: v for d, v in dims.items() if v["assessed"] and weights[d] > 0}
    wsum = sum(weights[d] for d in assessed)
    for d, v in dims.items():
        v["effective_weight"] = round(weights[d] / wsum, 6) if d in assessed and wsum else 0.0
    overall = round(sum(dims[d]["score"] * dims[d]["effective_weight"] for d in assessed), 4) if assessed else None
    return {
        "overall_score": overall,
        "dimensions": dims,
        "weights": weights,
        "method": "weighted mean of assessed dimension scores; unassessed dimensions are excluded and the "
        "remaining weights are renormalised to sum to 1",
    }
