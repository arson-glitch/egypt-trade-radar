from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from conftest import SleepRecorder, fixture_bytes
from trade_radar.sources.base import HttpSource, SourceError, SourceSchemaError
from trade_radar.sources.comtrade import (
    KEY_HEADER,
    ClassificationRun,
    ComtradeClient,
    KeyStatus,
    classification_runs,
    format_period,
    missing_years,
    parse_availability,
    summarise_availability,
)

MakeSource = Callable[..., tuple[HttpSource, SleepRecorder]]
BASE = "https://comtradeapi.un.org"


def _annual_payload() -> dict[str, object]:
    payload: dict[str, object] = json.loads(fixture_bytes("comtrade/getda_annual_egy.json"))
    return payload


def test_parse_recorded_annual_availability() -> None:
    records = parse_availability(_annual_payload())
    summary = summarise_availability(records, "A")
    assert summary.latest_period == 2025
    assert summary.latest_classification == "H6"
    assert summary.classification_by_period[2021] == "H4"
    assert summary.classification_by_period[2022] == "H6"


def test_parse_recorded_monthly_availability() -> None:
    payload = json.loads(fixture_bytes("comtrade/getda_monthly_egy.json"))
    summary = summarise_availability(parse_availability(payload), "M")
    assert summary.latest_period == 202608
    assert format_period(summary.latest_period) == "2026-08"


def test_schema_drift_names_source_and_field() -> None:
    payload = _annual_payload()
    rows = payload["data"]
    assert isinstance(rows, list)
    del rows[0]["classificationCode"]
    with pytest.raises(SourceSchemaError) as excinfo:
        parse_availability(payload)
    assert excinfo.value.source == "comtrade"
    assert excinfo.value.field == "data.0.classificationCode"


def test_api_error_field_is_raised() -> None:
    with pytest.raises(SourceError, match="quota"):
        parse_availability({"data": [], "error": "quota exceeded"})


def test_no_records_is_an_error() -> None:
    with pytest.raises(SourceError, match="no published datasets"):
        summarise_availability([], "A")


def test_classification_runs_bridge_hs_versions() -> None:
    by_year = {2014: "H4", 2015: "H4", 2016: "H4", 2021: "H4", 2022: "H6", 2023: "H6"}
    runs = classification_runs(by_year, 2015, 2023)
    # 2017-2020 are missing, so the H4 run is split rather than spanning the gap.
    assert runs == [
        ClassificationRun("H4", 2015, 2016),
        ClassificationRun("H4", 2021, 2021),
        ClassificationRun("H6", 2022, 2023),
    ]
    assert runs[0].label == "2015-2016 H4 (HS2012)"
    assert runs[1].label == "2021 H4 (HS2012)"
    assert missing_years(by_year, 2015, 2023) == [2017, 2018, 2019, 2020]


def test_key_missing_makes_no_call(make_source: MakeSource) -> None:
    source, _ = make_source(lambda request: pytest.fail("no call expected"))
    client = ComtradeClient(source, BASE, api_key=None)
    assert client.check_key(818) is KeyStatus.MISSING
    assert client.keyed_requests == 0


def test_invalid_key_is_reported(make_source: MakeSource) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers[KEY_HEADER] == "secret"
        assert "secret" not in str(request.url)  # the key never goes in the URL
        return httpx.Response(401, content=fixture_bytes("comtrade/error_invalid_key.json"))

    source, _ = make_source(handler)
    client = ComtradeClient(source, BASE, api_key="secret")
    assert client.check_key(818) is KeyStatus.INVALID
    assert client.keyed_requests == 1


def test_valid_key_uses_keyed_endpoint(make_source: MakeSource) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/data/v1/getDA/C/A/HS"
        assert request.url.params["reporterCode"] == "818"
        return httpx.Response(200, content=fixture_bytes("comtrade/getda_annual_egy.json"))

    source, _ = make_source(handler)
    client = ComtradeClient(source, BASE, api_key="secret")
    assert client.check_key(818) is KeyStatus.VALID


def test_availability_uses_public_endpoint(make_source: MakeSource) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/public/v1/getDA/C/M/HS"
        assert KEY_HEADER not in request.headers
        return httpx.Response(200, content=fixture_bytes("comtrade/getda_monthly_egy.json"))

    source, _ = make_source(handler)
    records = ComtradeClient(source, BASE, api_key="secret").availability(818, "M")
    assert records[-1].period == 202608
