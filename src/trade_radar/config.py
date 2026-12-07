"""Typed, validated loading of ``config/settings.yaml`` and ``config/watchlist.yaml``.

Every config file is checked strictly: unknown keys, malformed HS codes, unquoted HS codes and
overlapping codes are errors, because each of them would silently corrupt the numbers later.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

HS_CODE_PATTERN = re.compile(r"^(\d{4}|\d{6})$")


class ConfigError(Exception):
    """A config file is missing, unreadable or invalid."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Reporter(_Strict):
    name: str
    iso3: str = Field(pattern=r"^[A-Z]{3}$")
    comtrade_code: int = Field(gt=0)
    eurostat_code: str = Field(pattern=r"^[A-Z]{2}$")


class Years(_Strict):
    start: int = Field(ge=1988)
    end: int | Literal["latest"] = "latest"

    @model_validator(mode="after")
    def _end_not_before_start(self) -> Years:
        if isinstance(self.end, int) and self.end < self.start:
            raise ValueError(f"years.end ({self.end}) is before years.start ({self.start})")
        return self


class HttpSettings(_Strict):
    timeout_seconds: float = Field(gt=0)
    max_retries: int = Field(ge=0, le=10)
    backoff_base_seconds: float = Field(gt=0)
    backoff_max_seconds: float = Field(gt=0)
    user_agent: str = Field(min_length=1)


class ComtradeSettings(_Strict):
    base_url: str = Field(pattern=r"^https://")
    min_seconds_between_calls: float = Field(ge=0)
    daily_call_limit: int = Field(gt=0)
    max_records_per_call: int = Field(gt=0)
    max_codes_per_call: int = Field(gt=0, le=200)
    preview_max_records: int = Field(gt=0)
    preview_min_seconds_between_calls: float = Field(ge=0)


class Paths(_Strict):
    data_dir: Path
    outputs_dir: Path


class EurostatSettings(_Strict):
    base_url: str = Field(pattern=r"^https://")
    dataset: str = Field(pattern=r"^DS-\d+$")
    reporter: str = Field(min_length=2)
    min_seconds_between_calls: float = Field(ge=0)
    probe_months: int = Field(ge=1, le=60)


class Thresholds(_Strict):
    mirror_gap_flag: float = Field(gt=0, le=1)
    min_quantity_coverage: float = Field(ge=0, le=1)


class Settings(_Strict):
    paths: Paths
    reporter: Reporter
    years: Years
    http: HttpSettings
    comtrade: ComtradeSettings
    eurostat: EurostatSettings
    thresholds: Thresholds


class Product(_Strict):
    line: str = Field(min_length=1)
    hs: tuple[str, ...] = Field(min_length=1)
    note: str | None = None

    @field_validator("hs", mode="before")
    @classmethod
    def _codes_must_be_quoted_strings(cls, value: Any) -> Any:
        if isinstance(value, list | tuple):
            for code in value:
                if not isinstance(code, str):
                    raise ValueError(
                        f"HS code {code!r} is not a quoted string. Quote every HS code in YAML "
                        '(e.g. "040210"); unquoted codes can be misread as octal numbers.'
                    )
        return value

    @field_validator("hs")
    @classmethod
    def _codes_well_formed(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for code in value:
            if not HS_CODE_PATTERN.match(code):
                raise ValueError(f"HS code {code!r} must be 4 or 6 digits")
        if len(set(value)) != len(value):
            raise ValueError(f"duplicate HS codes in {list(value)}")
        return value


class Watchlist(_Strict):
    products: tuple[Product, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _no_overlapping_codes(self) -> Watchlist:
        """Reject a code that equals or nests inside another one: it would be counted twice."""
        owners: list[tuple[str, str]] = [(code, p.line) for p in self.products for code in p.hs]
        lines = [p.line for p in self.products]
        if len(set(lines)) != len(lines):
            raise ValueError("product line names must be unique")
        for i, (code_a, line_a) in enumerate(owners):
            for code_b, line_b in owners[i + 1 :]:
                if code_a.startswith(code_b) or code_b.startswith(code_a):
                    raise ValueError(
                        f"HS codes overlap: {code_a} ({line_a}) and {code_b} ({line_b}); "
                        "trade would be double counted"
                    )
        return self

    def all_codes(self) -> tuple[str, ...]:
        return tuple(code for product in self.products for code in product.hs)


def _read_yaml(path: Path) -> object:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Cannot read config file {path}: {exc}") from exc
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc


def _format_validation_error(path: Path, exc: ValidationError) -> str:
    problems = []
    for err in exc.errors():
        location = ".".join(str(part) for part in err["loc"]) or "<root>"
        problems.append(f"  - {location}: {err['msg']}")
    return f"{path} is invalid:\n" + "\n".join(problems)


def load_settings(path: Path) -> Settings:
    data = _read_yaml(path)
    try:
        return Settings.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(_format_validation_error(path, exc)) from exc


def load_watchlist(path: Path) -> Watchlist:
    data = _read_yaml(path)
    try:
        return Watchlist.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(_format_validation_error(path, exc)) from exc
