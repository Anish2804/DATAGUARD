"""Type and format rules."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
from pandas.api import types as pdt
from pydantic import Field, field_validator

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

MAX_PATTERN_LENGTH = 500


def _validate_formats(formats: list[str]) -> list[str]:
    for f in formats:
        if "%" not in f:
            raise ValueError(f"invalid strftime format {f!r}")
        try:
            datetime(2001, 2, 3, 4, 5, 6).strftime(f)
        except ValueError as exc:
            raise ValueError(f"invalid strftime format {f!r}") from exc
    return formats


def parse_dates(text: pd.Series, formats: list[str]) -> pd.Series:
    """Parse with each format in order; values not matching any format become NaT."""
    result = pd.Series(pd.NaT, index=text.index, dtype="datetime64[ns]")
    remaining = text.notna().to_numpy().copy()
    for fmt in formats:
        if not remaining.any():
            break
        part = text[remaining]
        parsed = pd.to_datetime(part, format=fmt, errors="coerce", utc="%z" in fmt)
        if getattr(parsed.dt, "tz", None) is not None:
            parsed = parsed.dt.tz_convert(None)
        ok = parsed.notna().to_numpy()
        if ok.any():
            result.loc[part.index[ok]] = parsed[ok].astype("datetime64[ns]")
            remaining[np.flatnonzero(remaining)[ok]] = False
    return result


def date_view(s: pd.Series, formats: list[str]) -> pd.Series:
    if pdt.is_datetime64_any_dtype(s.dtype):
        if getattr(s.dt, "tz", None) is not None:
            return s.dt.tz_convert(None).astype("datetime64[ns]")
        return s.astype("datetime64[ns]")
    return parse_dates(as_text(s).str.strip(), formats)


# ----------------------------------------------------------------------------- DATA_TYPE_CHECK

ExpectedType = Literal["integer", "float", "boolean", "string", "date", "datetime"]


class DataTypeConfig(RuleConfig):
    column: str = Field(min_length=1)
    expected_type: ExpectedType
    date_formats: list[str] = Field(default_factory=lambda: ["%Y-%m-%d"])
    true_values: list[str] = Field(default_factory=lambda: ["true", "yes", "1"])
    false_values: list[str] = Field(default_factory=lambda: ["false", "no", "0"])
    strict_string: bool = Field(default=False, description="If true, native non-string values fail 'string'")

    @field_validator("date_formats")
    @classmethod
    def _check_formats(cls, v: list[str]) -> list[str]:
        return _validate_formats(v)


class DataTypeCheck(Rule):
    code = "DATA_TYPE_CHECK"
    name = "Data type"
    description = "Values must be representable as the expected data type."
    category = "type_schema"
    dimension = Dimension.VALIDITY
    scope = RuleScope.RECORD
    default_severity = Severity.ERROR
    Config = DataTypeConfig
    explanation = (
        "Nulls are skipped. Text values are parsed (e.g. '42' is a valid integer, '4.2' is not). "
        "Native float values are valid integers only if integral. Booleans are never numbers."
    )

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        cfg = self.config
        s = df[cfg.column]
        skipped = s.isna().to_numpy()
        t = cfg.expected_type
        dtype = s.dtype
        if t == "integer":
            if pdt.is_bool_dtype(dtype):
                ok = np.zeros(len(s), dtype=bool)
            elif pdt.is_integer_dtype(dtype):
                ok = np.ones(len(s), dtype=bool)
            elif pdt.is_float_dtype(dtype):
                v = s.to_numpy(dtype="float64", na_value=np.nan)
                ok = np.isfinite(v) & (np.mod(np.nan_to_num(v), 1) == 0)
            else:
                text = as_text(s)
                ok = text.str.strip().str.fullmatch(r"[+-]?\d+").fillna(False).to_numpy(dtype=bool)
                if dtype == object:
                    ok = ok & ~s.map(lambda x: isinstance(x, bool)).to_numpy(dtype=bool)
        elif t == "float":
            ok = to_numeric(s).notna().to_numpy()
        elif t == "boolean":
            if pdt.is_bool_dtype(dtype):
                ok = np.ones(len(s), dtype=bool)
            else:
                tokens = {v.lower() for v in cfg.true_values + cfg.false_values}
                ok = as_text(s).str.strip().str.lower().isin(tokens).to_numpy(dtype=bool)
        elif t == "string":
            if cfg.strict_string and not (pdt.is_string_dtype(dtype) and dtype != object):
                ok = s.map(lambda x: isinstance(x, str)).to_numpy(dtype=bool)
            else:
                ok = np.ones(len(s), dtype=bool)
        else:  # date / datetime
            ok = date_view(s, cfg.date_formats).notna().to_numpy()
        return outcome(~ok, skipped, values=s, column=cfg.column, reasons=np.full(len(s), f"value is not a valid {t}"))


# -------------------------------------------------------------------------------- EMAIL_FORMAT

_ATEXT = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]"
EMAIL_RE = (
    rf"{_ATEXT}+(?:\.{_ATEXT}+)*@"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}"
)
_EMAIL_COMPILED = re.compile(EMAIL_RE)


def email_failure_reason(value: str) -> str:
    v = value.strip()
    if " " in v:
        return "contains whitespace"
    if v.count("@") == 0:
        return "missing '@'"
    if v.count("@") > 1:
        return "more than one '@'"
    local, domain = v.split("@")
    if not local:
        return "empty local part"
    if len(local) > 64:
        return "local part longer than 64 characters"
    if len(v) > 254:
        return "address longer than 254 characters"
    if ".." in v:
        return "consecutive dots"
    if "." not in domain:
        return "domain has no top-level domain"
    if not re.fullmatch(r"[A-Za-z]{2,63}", domain.rsplit(".", 1)[-1]):
        return "invalid top-level domain"
    if not re.fullmatch(rf"{_ATEXT}+(?:\.{_ATEXT}+)*", local):
        return "invalid characters in local part"
    return "invalid domain"


class EmailConfig(RuleConfig):
    column: str = Field(min_length=1)


class EmailFormat(Rule):
    code = "EMAIL_FORMAT"
    name = "Email format"
    description = "Values must be syntactically valid email addresses (pragmatic RFC 5322 subset)."
    category = "format"
    dimension = Dimension.VALIDITY
    scope = RuleScope.RECORD
    default_severity = Severity.ERROR
    Config = EmailConfig
    explanation = (
        "Checks syntax only: dot-atom local part (<=64 chars), one '@', hostname labels, alphabetic "
        "TLD of 2-63 chars, total <=254. Does NOT accept quoted local parts, IP-literal domains or "
        "non-ASCII (IDN) addresses, and does NOT verify that the mailbox exists. Nulls are skipped."
    )

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        s = df[self.config.column]
        text = as_text(s)
        stripped = text.str.strip()
        ok = stripped.str.fullmatch(EMAIL_RE).fillna(False).to_numpy(dtype=bool)
        ok = ok & (stripped.str.len().fillna(0) <= 254).to_numpy() & (stripped.str.find("@").fillna(0) <= 64).to_numpy()
        skipped = s.isna().to_numpy()
        failed = ~ok & ~skipped
        reasons = np.full(len(s), None, dtype=object)
        if failed.any():
            reasons[failed] = [email_failure_reason(v) for v in text[failed].tolist()]
        return outcome(failed, skipped, values=s, column=self.config.column, reasons=reasons)


# -------------------------------------------------------------------------------- PHONE_FORMAT

PhoneStyle = Literal["E164", "NANP", "DIGITS"]
_PHONE_SEPARATORS = r"[\s\-.()]"


class PhoneConfig(RuleConfig):
    column: str = Field(min_length=1)
    format: PhoneStyle = "E164"
    min_digits: int = Field(default=7, ge=1, le=20)
    max_digits: int = Field(default=15, ge=1, le=20)
    allow_separators: bool = True


class PhoneFormat(Rule):
    code = "PHONE_FORMAT"
    name = "Phone format"
    description = "Values must match the configured phone number format."
    category = "format"
    dimension = Dimension.VALIDITY
    scope = RuleScope.RECORD
    default_severity = Severity.ERROR
    Config = PhoneConfig
    explanation = (
        "Separators (space, '-', '.', parentheses) are removed when allow_separators is true. "
        "E164: '+', non-zero first digit, 8-15 digits total. NANP: optional +1, area code and "
        "exchange not starting with 0/1. DIGITS: digits only, between min_digits and max_digits. "
        "Limitation: no country-specific numbering-plan validation."
    )

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        cfg = self.config
        s = df[cfg.column]
        text = as_text(s).str.strip()
        norm = text.str.replace(_PHONE_SEPARATORS, "", regex=True) if cfg.allow_separators else text
        if cfg.format == "E164":
            pattern = r"\+[1-9]\d{7,14}"
        elif cfg.format == "NANP":
            pattern = r"(?:\+?1)?[2-9]\d{2}[2-9]\d{6}"
        else:
            pattern = rf"\d{{{cfg.min_digits},{cfg.max_digits}}}"
        ok = norm.str.fullmatch(pattern).fillna(False).to_numpy(dtype=bool)
        return outcome(
            ~ok,
            s.isna().to_numpy(),
            values=s,
            column=cfg.column,
            reasons=np.full(len(s), f"not a valid {cfg.format} phone number"),
        )


# ------------------------------------------------------------------------------- REGEX_PATTERN


class RegexConfig(RuleConfig):
    column: str = Field(min_length=1)
    pattern: str = Field(min_length=1, max_length=MAX_PATTERN_LENGTH)
    full_match: bool = True
    case_insensitive: bool = False

    @field_validator("pattern")
    @classmethod
    def _compiles(cls, v: str) -> str:
        try:
            re.compile(v)
        except re.error as exc:
            raise ValueError(f"invalid regular expression: {exc}") from exc
        return v


def is_linear_time(pattern: str) -> bool:
    """True if RE2 can run the pattern. RE2 never backtracks, so it cannot hang; it lacks lookaround and backrefs."""
    try:
        pc.match_substring_regex(pa.array([""]), f"^(?:{pattern})$")
    except pa.ArrowInvalid:
        return False
    return True


class RegexPattern(Rule):
    code = "REGEX_PATTERN"
    name = "Regular expression"
    description = "Values must match a configured regular expression."
    category = "format"
    dimension = Dimension.VALIDITY
    scope = RuleScope.RECORD
    default_severity = Severity.ERROR
    Config = RegexConfig
    explanation = (
        "Python 're' syntax, pattern length <= 500. full_match=false means 'pattern found anywhere'. "
        "Nulls are skipped. Runs on the linear-time RE2 engine; only lookaround and backreferences use Python's "
        "backtracking engine (not allowed in the public demo)."
    )

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        cfg = self.config
        s = df[cfg.column]
        text = as_text(s)
        if is_linear_time(cfg.pattern):
            pattern = f"^(?:{cfg.pattern})$" if cfg.full_match else cfg.pattern
            hit = pc.match_substring_regex(
                pa.array(text, type=pa.large_string(), from_pandas=True), pattern, ignore_case=cfg.case_insensitive
            )
            ok = pc.fill_null(hit, False).to_numpy(zero_copy_only=False)
        else:
            flags = re.IGNORECASE if cfg.case_insensitive else 0
            matcher = text.str.fullmatch if cfg.full_match else text.str.contains
            ok = matcher(cfg.pattern, flags=flags).fillna(False).to_numpy(dtype=bool)
        return outcome(
            ~ok, s.isna().to_numpy(), values=s, column=cfg.column, reasons=np.full(len(s), "does not match pattern")
        )


# --------------------------------------------------------------------------------- DATE_FORMAT


class DateFormatConfig(RuleConfig):
    column: str = Field(min_length=1)
    formats: list[str] = Field(default_factory=lambda: ["%Y-%m-%d"], min_length=1)

    @field_validator("formats")
    @classmethod
    def _check_formats(cls, v: list[str]) -> list[str]:
        return _validate_formats(v)


class DateFormat(Rule):
    code = "DATE_FORMAT"
    name = "Date format"
    description = "Values must be real calendar dates in one of the accepted formats."
    category = "format"
    dimension = Dimension.VALIDITY
    scope = RuleScope.RECORD
    default_severity = Severity.ERROR
    Config = DateFormatConfig
    explanation = (
        "Parsed with strict strptime semantics, so impossible dates such as 2021-02-30 fail. "
        "Native timestamp columns pass. Nulls are skipped."
    )

    def evaluate(self, df: pd.DataFrame) -> RecordOutcome:
        s = df[self.config.column]
        ok = date_view(s, list(self.config.formats)).notna().to_numpy()
        fmts = ", ".join(self.config.formats)
        return outcome(
            ~ok,
            s.isna().to_numpy(),
            values=s,
            column=self.config.column,
            reasons=np.full(len(s), f"not a valid date in format {fmts}"),
        )
