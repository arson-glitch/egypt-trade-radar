"""UN Comtrade client (https://comtradeapi.un.org).

Endpoints (verified 2026-12-07, see docs/DATA_SOURCES.md):

* ``/public/v1/getDA/C/{freq}/HS``: data availability, anonymous, does not use the key quota.
* ``/data/v1/getDA/C/A/HS``: the same through the keyed data API; used only to validate the key.
* ``/data/v1/get/C/A/HS``: annual trade records (keyed; free tier 500 calls/day, 100k records).
* ``/public/v1/preview/C/A/HS``: the same records, anonymous, capped at 500 records and 1 period.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal

import polars as pl
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from trade_radar.schemas import RAW_COMTRADE, RAW_COMTRADE_DTYPES, validate
from trade_radar.sources.base import (
    HttpSource,
    QueryParams,
    SourceError,
    SourceSchemaError,
    json_body,
    schema_error,
)

SOURCE = "comtrade"
KEY_HEADER = "Ocp-Apim-Subscription-Key"

Freq = Literal["A", "M"]
Flow = Literal["M", "X"]
Endpoint = Literal["data", "preview"]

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


class TradeRecord(BaseModel):
    """One annual trade record, as returned by ``/data/v1/get`` and ``/public/v1/preview``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    type_code: Literal["C"] = Field(alias="typeCode")
    freq_code: Literal["A"] = Field(alias="freqCode")
    ref_year: int = Field(alias="refYear")
    reporter_code: int = Field(alias="reporterCode")
    reporter_iso: str | None = Field(alias="reporterISO")
    reporter_desc: str | None = Field(alias="reporterDesc")
    flow_code: Flow = Field(alias="flowCode")
    partner_code: int = Field(alias="partnerCode")
    partner_iso: str | None = Field(alias="partnerISO")
    partner_desc: str | None = Field(alias="partnerDesc")
    partner2_code: int = Field(alias="partner2Code")
    classification_code: str = Field(alias="classificationCode", pattern=r"^H\d$")
    is_original_classification: bool = Field(alias="isOriginalClassification")
    cmd_code: str = Field(alias="cmdCode", pattern=r"^\d{4}(\d{2})?$")
    cmd_desc: str | None = Field(alias="cmdDesc")
    customs_code: str = Field(alias="customsCode")
    mot_code: int = Field(alias="motCode")
    qty_unit_code: int = Field(alias="qtyUnitCode")
    qty_unit_abbr: str | None = Field(alias="qtyUnitAbbr")
    qty: float | None
    is_qty_estimated: bool = Field(alias="isQtyEstimated")
    net_wgt: float | None = Field(alias="netWgt")
    is_net_wgt_estimated: bool = Field(alias="isNetWgtEstimated")
    cifvalue: float | None
    fobvalue: float | None
    primary_value: float = Field(alias="primaryValue")
    is_reported: bool = Field(alias="isReported")
    is_aggregate: bool = Field(alias="isAggregate")


class _TradePayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    data: list[TradeRecord] | None = None
    error: str | None = None


def parse_trade(payload: object, max_records: int) -> list[TradeRecord]:
    """Validate a trade response. Refuse anything that might be truncated or double counted."""
    try:
        parsed = _TradePayload.model_validate(payload)
    except ValidationError as exc:
        raise schema_error(SOURCE, exc) from exc
    if parsed.error:
        raise SourceError(SOURCE, f"API returned an error: {parsed.error}")
    records = parsed.data or []
    if len(records) >= max_records:
        raise SourceError(
            SOURCE,
            f"response holds {len(records)} records, the per-call maximum: it may be truncated. "
            "Request fewer HS codes per call.",
        )
    for i, record in enumerate(records):
        # Classic breakdown returns totals only. Anything else would double count if summed.
        if (record.customs_code, record.mot_code, record.partner2_code) != ("C00", 0, 0):
            raise SourceSchemaError(
                SOURCE,
                f"data.{i}.customsCode/motCode/partner2Code",
                "expected totals only (C00, 0, 0) from breakdownMode=classic, got "
                f"({record.customs_code}, {record.mot_code}, {record.partner2_code})",
            )
    return records


def records_to_frame(records: Sequence[TradeRecord]) -> pl.DataFrame:
    """Records to a validated ``RAW_COMTRADE`` frame (the schema is kept even when empty)."""
    columns = list(RAW_COMTRADE_DTYPES)
    rows = [record.model_dump(include=set(columns)) for record in records]
    frame = pl.DataFrame(rows, schema=dict(RAW_COMTRADE_DTYPES), orient="row")
    return validate(frame.select(columns), RAW_COMTRADE, SOURCE)


class KeyStatus(StrEnum):
    MISSING = "missing"
    VALID = "valid"
    INVALID = "invalid"


class ComtradeClient:
    def __init__(
        self,
        http: HttpSource,
        base_url: str,
        api_key: str | None,
        on_keyed_request: Callable[[int], None] | None = None,
    ) -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self._key = api_key or None
        self._on_keyed_request = on_keyed_request
        self.keyed_requests = 0

    @property
    def has_key(self) -> bool:
        return self._key is not None

    def _count_keyed(self, before: int) -> None:
        used = self._http.stats.requests - before
        self.keyed_requests += used
        if self._on_keyed_request is not None and used:
            self._on_keyed_request(used)

    def trade(
        self,
        *,
        year: int,
        flow: Flow,
        cmd_codes: Sequence[str],
        reporter_code: int | None,
        partner_code: int | None,
        max_records: int,
        endpoint: Endpoint = "data",
    ) -> list[TradeRecord]:
        """Annual records for ``cmd_codes`` in one year. ``None`` reporter/partner means all."""
        if not cmd_codes:
            raise ValueError("cmd_codes must not be empty")
        params: dict[str, str | int] = {
            "period": str(year),
            "flowCode": flow,
            "cmdCode": ",".join(cmd_codes),
            "includeDesc": "true",
            "breakdownMode": "classic",
            "maxRecords": max_records,
        }
        if reporter_code is not None:
            params["reporterCode"] = reporter_code
        if partner_code is not None:
            params["partnerCode"] = partner_code
        query: QueryParams = params
        if endpoint == "preview":
            response = self._http.get(f"{self._base}/public/v1/preview/C/A/HS", params=query)
        else:
            if self._key is None:
                raise SourceError(
                    SOURCE, "COMTRADE_API_KEY is not set: the data API needs the free key"
                )
            before = self._http.stats.requests
            try:
                response = self._http.get(
                    f"{self._base}/data/v1/get/C/A/HS",
                    params=query,
                    headers={KEY_HEADER: self._key},
                )
            finally:
                self._count_keyed(before)
        records = parse_trade(json_body(SOURCE, response), max_records)
        unexpected = {r.cmd_code for r in records} - set(cmd_codes)
        if unexpected:
            raise SourceSchemaError(
                SOURCE, "data.cmdCode", f"codes not requested: {sorted(unexpected)}"
            )
        return records

    def availability(self, reporter_code: int | None, freq: Freq) -> list[AvailabilityRecord]:
        """Published datasets for one reporter, or for every reporter when ``reporter_code`` is
        None (one public call, about 5,500 records for annual data)."""
        params: dict[str, str | int] = (
            {} if reporter_code is None else {"reporterCode": reporter_code}
        )
        response = self._http.get(f"{self._base}/public/v1/getDA/C/{freq}/HS", params=params)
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
            self._count_keyed(before)
        if response.status_code in (401, 403):
            return KeyStatus.INVALID
        parse_availability(json_body(SOURCE, response))
        return KeyStatus.VALID
