"""Re-record the API fixtures in tests/fixtures from the live APIs.

Run on demand only, never in CI:

    uv run python scripts/refresh_fixtures.py

Responses are trimmed so fixtures stay small. After re-recording, run the tests: a failure means the
API changed shape and the schemas need a look.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
COMTRADE = "https://comtradeapi.un.org"
EUROSTAT = "https://ec.europa.eu/eurostat/api/comext/dissemination"
EGYPT = 818
PAUSE_SECONDS = 3.5  # the anonymous preview endpoint returns HTTP 429 at 2 s gaps

# Small real trade responses from the anonymous preview endpoint (same record format as the keyed
# data API). Each exercises a case the code must handle; see tests/test_normalize.py.
TRADE_FIXTURES: dict[str, dict[str, str | int]] = {
    # moassel: Egypt-reported and mirror, a normal year and 2024, when Egypt's weights are missing
    "trade_reported_240311_2023": {
        "reporterCode": EGYPT,
        "period": 2023,
        "cmdCode": "240311",
        "flowCode": "M",
    },
    "trade_reported_240311_2024": {
        "reporterCode": EGYPT,
        "period": 2024,
        "cmdCode": "240311",
        "flowCode": "M",
    },
    "trade_mirror_240311_2023": {
        "partnerCode": EGYPT,
        "period": 2023,
        "cmdCode": "240311",
        "flowCode": "X",
    },
    "trade_mirror_240311_2024": {
        "partnerCode": EGYPT,
        "period": 2024,
        "cmdCode": "240311",
        "flowCode": "X",
    },
    # olive oil across the HS2012 -> HS2022 split of 150910
    "trade_reported_1509_2021": {
        "reporterCode": EGYPT,
        "period": 2021,
        "cmdCode": "1509,150910,150990",
        "flowCode": "M",
    },
    "trade_reported_1509_2022": {
        "reporterCode": EGYPT,
        "period": 2022,
        "cmdCode": "1509,150920,150930,150940,150990",
        "flowCode": "M",
    },
    # belts 2015: value but zero net weight and no quantity unit
    "trade_reported_4010_2015_world": {
        "reporterCode": EGYPT,
        "partnerCode": 0,
        "period": 2015,
        "cmdCode": "4010",
        "flowCode": "M",
    },
}


def _get(client: httpx.Client, url: str, **kwargs: Any) -> httpx.Response:
    time.sleep(PAUSE_SECONDS)
    response = client.get(url, **kwargs)
    print(f"{response.status_code} {response.url}")
    return response


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")


def _trim_availability(payload: dict[str, Any], keep_last: int) -> dict[str, Any]:
    payload["data"] = payload["data"][-keep_last:]
    payload["count"] = len(payload["data"])
    return payload


def _trim_to_moassel(payload: dict[str, Any]) -> dict[str, Any]:
    codes = {EGYPT}
    for path in sorted((FIXTURES / "comtrade").glob("trade_*240311*.json")):
        for record in json.loads(path.read_text(encoding="utf-8"))["data"]:
            codes |= {record["reporterCode"], record["partnerCode"]}
    payload["data"] = [
        r for r in payload["data"] if r["reporterCode"] in codes and 2015 <= r["period"] <= 2025
    ]
    payload["count"] = len(payload["data"])
    return payload


def record_comtrade(client: httpx.Client) -> None:
    annual = _get(client, f"{COMTRADE}/public/v1/getDA/C/A/HS", params={"reporterCode": EGYPT})
    annual.raise_for_status()
    _write_json(
        FIXTURES / "comtrade" / "getda_annual_egy.json", _trim_availability(annual.json(), 14)
    )

    # Every reporter's annual datasets (radar fetch stores this to tell "did not report" apart from
    # "reported no trade"). Trimmed to Egypt and the countries in the moassel trade fixtures.
    everyone = _get(client, f"{COMTRADE}/public/v1/getDA/C/A/HS")
    everyone.raise_for_status()
    _write_json(FIXTURES / "comtrade" / "getda_annual_all.json", _trim_to_moassel(everyone.json()))

    monthly = _get(client, f"{COMTRADE}/public/v1/getDA/C/M/HS", params={"reporterCode": EGYPT})
    monthly.raise_for_status()
    _write_json(
        FIXTURES / "comtrade" / "getda_monthly_egy.json", _trim_availability(monthly.json(), 6)
    )

    invalid = _get(
        client,
        f"{COMTRADE}/data/v1/getDA/C/A/HS",
        params={"reporterCode": EGYPT},
        headers={"Ocp-Apim-Subscription-Key": "not-a-real-key"},
    )
    if invalid.status_code != 401:
        raise SystemExit(f"expected 401 for an invalid key, got {invalid.status_code}")
    _write_json(FIXTURES / "comtrade" / "error_invalid_key.json", invalid.json())


def record_comtrade_trade(client: httpx.Client) -> None:
    for name, params in TRADE_FIXTURES.items():
        response = _get(
            client,
            f"{COMTRADE}/public/v1/preview/C/A/HS",
            params={**params, "includeDesc": "true", "breakdownMode": "classic"},
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("error"):
            raise SystemExit(f"{name}: API error {payload['error']}")
        _write_json(FIXTURES / "comtrade" / f"{name}.json", payload)


def record_eurostat(client: httpx.Client) -> None:
    dataflow = _get(client, f"{EUROSTAT}/sdmx/2.1/dataflow/ESTAT/DS-045409")
    dataflow.raise_for_status()
    (FIXTURES / "eurostat" / "dataflow_ds045409.xml").write_text(dataflow.text, encoding="utf-8")

    latest = _get(
        client,
        f"{EUROSTAT}/statistics/1.0/data/DS-045409",
        params={
            "format": "JSON",
            "lang": "EN",
            "freq": "M",
            "reporter": "EU27_2020",
            "partner": "EG",
            "product": "TOTAL",
            "flow": "2",
            "indicators": "VALUE_IN_EUROS",
            "sinceTimePeriod": "2026-01",
        },
    )
    latest.raise_for_status()
    _write_json(FIXTURES / "eurostat" / "latest_total_eu27_eg.json", latest.json())


def main() -> None:
    with httpx.Client(timeout=60, headers={"User-Agent": "egypt-trade-radar/fixtures"}) as client:
        record_comtrade(client)
        record_comtrade_trade(client)
        record_eurostat(client)
    print("Fixtures refreshed. Now run: uv run pytest")


if __name__ == "__main__":
    main()
