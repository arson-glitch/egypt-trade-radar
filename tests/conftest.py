"""Shared test fixtures. Tests never touch the network: every HTTP call goes to a MockTransport."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from trade_radar.sources.base import HttpSource, RateLimiter

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = REPO_ROOT / "tests" / "fixtures"
CONFIG_DIR = REPO_ROOT / "config"

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def _block_live_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _refuse(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        raise RuntimeError(f"live network call blocked in tests: {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _refuse)


def fixture_bytes(relative: str) -> bytes:
    return (FIXTURES / relative).read_bytes()


class SleepRecorder:
    """Stands in for time.sleep and remembers every requested delay."""

    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
def make_source() -> Callable[..., tuple[HttpSource, SleepRecorder]]:
    def _make(
        handler: Handler, *, name: str = "test", max_retries: int = 3, backoff_max: float = 30.0
    ) -> tuple[HttpSource, SleepRecorder]:
        sleeps = SleepRecorder()
        client = httpx.Client(transport=httpx.MockTransport(handler))
        source = HttpSource(
            name,
            client,
            RateLimiter(0, sleep=sleeps),
            max_retries=max_retries,
            backoff_base=1.0,
            backoff_max=backoff_max,
            sleep=sleeps,
        )
        return source, sleeps

    return _make


def fixture_json(relative: str) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(fixture_bytes(relative))
    return payload


def make_record(**overrides: Any) -> dict[str, Any]:
    """A minimal valid Comtrade trade record in API (camelCase) form."""
    record: dict[str, Any] = {
        "typeCode": "C",
        "freqCode": "A",
        "refYear": 2023,
        "reporterCode": 818,
        "reporterISO": "EGY",
        "reporterDesc": "Egypt",
        "flowCode": "M",
        "partnerCode": 400,
        "partnerISO": "JOR",
        "partnerDesc": "Jordan",
        "partner2Code": 0,
        "classificationCode": "H6",
        "isOriginalClassification": True,
        "cmdCode": "240311",
        "cmdDesc": "Water pipe tobacco",
        "customsCode": "C00",
        "motCode": 0,
        "qtyUnitCode": 8,
        "qtyUnitAbbr": "kg",
        "qty": 100.0,
        "isQtyEstimated": False,
        "netWgt": 100.0,
        "isNetWgtEstimated": False,
        "cifvalue": 1000.0,
        "fobvalue": None,
        "primaryValue": 1000.0,
        "isReported": True,
        "isAggregate": False,
    }
    record.update(overrides)
    return record


class FakeComtrade:
    """Serves the recorded trade fixtures as if it were the keyed data API, filtering like the API.

    Records from every ``trade_*.json`` fixture are pooled; a request gets those matching its
    period, flow, reporter/partner (when given) and cmdCode list. Unknown paths return 404.
    """

    def __init__(self) -> None:
        self.records = [
            record
            for path in sorted((FIXTURES / "comtrade").glob("trade_*.json"))
            for record in json.loads(path.read_bytes())["data"]
        ]
        self.trade_requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/public/v1/getDA/C/A/HS":
            if "reporterCode" in request.url.params:
                return httpx.Response(200, content=fixture_bytes("comtrade/getda_annual_egy.json"))
            return httpx.Response(200, content=fixture_bytes("comtrade/getda_annual_all.json"))
        if path == "/data/v1/get/C/A/HS":
            self.trade_requests.append(request)
            params = request.url.params
            codes = set(params["cmdCode"].split(","))
            selected = [
                r
                for r in self.records
                if str(r["refYear"]) == params["period"]
                and r["flowCode"] == params["flowCode"]
                and r["cmdCode"] in codes
                and (
                    "reporterCode" not in params or str(r["reporterCode"]) == params["reporterCode"]
                )
                and ("partnerCode" not in params or str(r["partnerCode"]) == params["partnerCode"])
            ]
            return httpx.Response(200, json={"count": len(selected), "data": selected, "error": ""})
        return httpx.Response(404, text=f"unexpected path {path}")
