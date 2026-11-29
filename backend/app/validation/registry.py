"""Rule registry: the single source of truth for available rules."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.core.errors import NotFoundError, ValidationConfigError
from app.validation.base import Rule, Severity
from app.validation.rules.completeness import BlankStringCheck, MissingValueThreshold, RequiredNotNull
from app.validation.rules.formats import DataTypeCheck, DateFormat, EmailFormat, PhoneFormat, RegexPattern
from app.validation.rules.ranges import AllowedValues, DateRange, NumericMinMax, StringLength
from app.validation.rules.schema import RequiredColumns, SchemaDrift, UnexpectedColumns
from app.validation.rules.statistical import CrossFieldComparison, NumericDistributionCheck, OutlierDetection
from app.validation.rules.uniqueness import CompositeUniqueness, DuplicateRow, UniqueColumn

RULES: dict[str, type[Rule]] = {
    cls.code: cls
    for cls in (
        RequiredNotNull,
        MissingValueThreshold,
        BlankStringCheck,
        UniqueColumn,
        CompositeUniqueness,
        DuplicateRow,
        DataTypeCheck,
        RequiredColumns,
        UnexpectedColumns,
        SchemaDrift,
        EmailFormat,
        PhoneFormat,
        RegexPattern,
        DateFormat,
        NumericMinMax,
        StringLength,
        AllowedValues,
        DateRange,
        OutlierDetection,
        NumericDistributionCheck,
        CrossFieldComparison,
    )
}


def get_rule_class(code: str) -> type[Rule]:
    try:
        return RULES[code]
    except KeyError:
        raise NotFoundError(f"Unknown rule {code!r}") from None


def build_rule(code: str, config: dict[str, Any], index: int = 0, severity: str | None = None) -> Rule:
    cls = get_rule_class(code)
    try:
        cfg = cls.Config.model_validate(config)
    except ValidationError as exc:
        details = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        raise ValidationConfigError(f"Invalid configuration for rule #{index} {code}", details) from None
    try:
        sev = Severity(severity) if severity else None
    except ValueError:
        raise ValidationConfigError(f"Invalid severity {severity!r} for rule #{index} {code}") from None
    return cls(cfg, index=index, severity=sev)


def catalogue() -> list[dict[str, Any]]:
    return [cls.metadata() for cls in RULES.values()]
