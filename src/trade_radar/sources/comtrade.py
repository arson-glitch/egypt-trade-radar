"""UN Comtrade client (https://comtradeapi.un.org).

Phase 0 covers what ``radar sources check`` needs: which periods exist for a reporter, in which HS
version, and whether the API key works. Trade-flow downloads arrive in Phase 1.

Endpoints (verified 2026-12-07, see docs/DATA_SOURCES.md):

* ``/public/v1/getDA/C/{freq}/HS``: data availability, anonymous, does not use the key quota.
* ``/data/v1/getDA/C/A/HS``: the same through the keyed data API; used only to validate the key.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from trade_radar.sources.base import HttpSource, SourceError, json_body, schema_error

SOURCE = "comtrade"
KEY_HEADER = "Ocp-Apim-Subscription-Key"

Freq = Literal["A", "M"]

HS_VERSION_NAMES: Mapping[str, str] = {
    "H0": "HS1992",
    "H1": "HS1996",
    "H2": "HS2002",
    "H3": "HS2007",
    "H4": "HS2012",
    "H5": "HS2017",
    "H6": "HS2022",
}


class AvailabilityRecord(BaseModel):
    """One published dataset (reporter x period x classification) from ``getDA``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    period: int
    reporter_code: int = Field(alias="reporterCode")
    classification_code: str = Field(alias="classificationCode", pattern=r"^H\d$")
    total_records: int = Field(alias="totalRecords", ge=0)
    first_released: datetime = Field(alias="firstReleased")
    last_released: datetime = Field(alias="lastReleased")


class _AvailabilityPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    data: list[AvailabilityRecord]
    error: str | None = None


def parse_availability(payload: object) -> list[AvailabilityRecord]:
    try:
        parsed = _AvailabilityPayload.model_validate(payload)
    except ValidationError as exc:
        raise schema_error(SOURCE, exc) from exc
    if parsed.error:
        raise SourceError(SOURCE, f"API returned an error: {parsed.error}")
    return parsed.data


@dataclass(frozen=True)
class AvailabilitySummary:
    freq: Freq
    first_period: int
    latest_period: int
    latest_classification: str
    latest_first_released: datetime
    classification_by_period: Mapping[int, str]


def summarise_availability(records: list[AvailabilityRecord], freq: Freq) -> AvailabilitySummary:
    if not records:
        raise SourceError(SOURCE, "no published datasets for this reporter")
    by_period: dict[int, AvailabilityRecord] = {}
    for record in records:
        current = by_period.get(record.period)
        if current is None or record.last_released > current.last_released:
            by_period[record.period] = record
    latest = by_period[max(by_period)]
    return AvailabilitySummary(
        freq=freq,
        first_period=min(by_period),
        latest_period=latest.period,
        latest_classification=latest.classification_code,
        latest_first_released=latest.first_released,
        classification_by_period={p: r.classification_code for p, r in sorted(by_period.items())},
    )


@dataclass(frozen=True)
class ClassificationRun:
    """Consecutive years reported in one HS version, e.g. 2015-2021 in H4."""

    code: str
    first_year: int
    last_year: int

    @property
    def label(self) -> str:
        name = HS_VERSION_NAMES.get(self.code, self.code)
        span = (
            str(self.first_year)
            if self.first_year == self.last_year
            else f"{self.first_year}-{self.last_year}"
        )
        return f"{span} {self.code} ({name})"


def classification_runs(
    classification_by_year: Mapping[int, str], first_year: int, last_year: int
) -> list[ClassificationRun]:
    """Collapse per-year HS versions within ``[first_year, last_year]`` into consecutive runs.

    A missing year ends a run, so a gap is never hidden inside a run.
    """
    runs: list[ClassificationRun] = []
    for year in range(first_year, last_year + 1):
        code = classification_by_year.get(year)
        if code is None:
            continue
        previous = runs[-1] if runs else None
        if previous and previous.code == code and previous.last_year == year - 1:
            runs[-1] = ClassificationRun(code, previous.first_year, year)
        else:
            runs.append(ClassificationRun(code, year, year))
    return runs


def missing_years(available: Mapping[int, str], first_year: int, last_year: int) -> list[int]:
    return [year for year in range(first_year, last_year + 1) if year not in available]


def format_period(period: int) -> str:
    """``2025`` stays ``2025``; monthly ``202608`` becomes ``2026-08``."""
    text = str(period)
    return f"{text[:4]}-{text[4:]}" if len(text) == 6 else text


class KeyStatus(StrEnum):
    MISSING = "missing"
    VALID = "valid"
    INVALID = "invalid"


class ComtradeClient:
    def __init__(self, http: HttpSource, base_url: str, api_key: str | None) -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self._key = api_key or None
        self.keyed_requests = 0

    def availability(self, reporter_code: int, freq: Freq) -> list[AvailabilityRecord]:
        response = self._http.get(
            f"{self._base}/public/v1/getDA/C/{freq}/HS",
            params={"reporterCode": reporter_code},
        )
        return parse_availability(json_body(SOURCE, response))

    def check_key(self, reporter_code: int) -> KeyStatus:
        """Validate the key with one call to the keyed availability endpoint."""
        if self._key is None:
            return KeyStatus.MISSING
        before = self._http.stats.requests
        try:
            response = self._http.get(
                f"{self._base}/data/v1/getDA/C/A/HS",
                params={"reporterCode": reporter_code},
                headers={KEY_HEADER: self._key},
                accept_status=frozenset({401, 403}),
            )
        finally:
            self.keyed_requests += self._http.stats.requests - before
        if response.status_code in (401, 403):
            return KeyStatus.INVALID
        parse_availability(json_body(SOURCE, response))
        return KeyStatus.VALID
