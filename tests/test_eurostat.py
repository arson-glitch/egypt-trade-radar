from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from conftest import SleepRecorder, fixture_bytes
from trade_radar.sources.base import HttpSource, SourceSchemaError
from trade_radar.sources.eurostat import (
    EurostatClient,
    iter_observations,
    latest_period,
    parse_dataflow,
    parse_jsonstat,
)

MakeSource = Callable[..., tuple[HttpSource, SleepRecorder]]
BASE = "https://ec.europa.eu/eurostat/api/comext/dissemination"


def test_parse_recorded_dataflow() -> None:
    xml = fixture_bytes("eurostat/dataflow_ds045409.xml").decode("utf-8")
    info = parse_dataflow(xml, "DS-045409")
    assert info.name == "EU trade since 1988 by HS2-4-6 and CN8"
    assert info.data_updated == datetime(2026, 11, 13, 10, 0, tzinfo=UTC)


def test_dataflow_for_other_dataset_is_schema_error() -> None:
    xml = fixture_bytes("eurostat/dataflow_ds045409.xml").decode("utf-8")
    with pytest.raises(SourceSchemaError, match="DS-999999"):
        parse_dataflow(xml, "DS-999999")


def test_dataflow_garbage_is_schema_error() -> None:
    with pytest.raises(SourceSchemaError, match="not valid SDMX XML"):
        parse_dataflow("<html>maintenance</html", "DS-045409")


def test_latest_period_skips_empty_future_months() -> None:
    dataset = parse_jsonstat(json.loads(fixture_bytes("eurostat/latest_total_eu27_eg.json")))
    # The recorded cube runs to 2026-12, but only months up to 2026-09 hold values.
    assert dataset.size[-1] == 12
    assert latest_period(dataset) == "2026-09"


def _cube(values: dict[str, float] | list[float | None]) -> dict[str, object]:
    return {
        "id": ["product", "indicators", "time"],
        "size": [2, 1, 3],
        "dimension": {
            "product": {"category": {"index": {"0901": 0, "1509": 1}}},
            "indicators": {"category": {"index": ["VALUE_IN_EUROS"]}},
            "time": {"category": {"index": {"2026-01": 0, "2026-02": 1, "2026-03": 2}}},
        },
        "value": values,
    }


def test_iter_observations_decodes_row_major_index() -> None:
    dataset = parse_jsonstat(_cube({"1": 10.0, "3": 20.0, "5": 30.0}))
    observed = [(dict(o.coords), o.value) for o in iter_observations(dataset)]
    assert observed == [
        ({"product": "0901", "indicators": "VALUE_IN_EUROS", "time": "2026-02"}, 10.0),
        ({"product": "1509", "indicators": "VALUE_IN_EUROS", "time": "2026-01"}, 20.0),
        ({"product": "1509", "indicators": "VALUE_IN_EUROS", "time": "2026-03"}, 30.0),
    ]


def test_iter_observations_accepts_dense_list_with_gaps() -> None:
    dataset = parse_jsonstat(_cube([None, 1.0, None, None, None, None]))
    observed = list(iter_observations(dataset))
    assert len(observed) == 1
    assert observed[0].coords["time"] == "2026-02"


def test_empty_cube_has_no_latest_period() -> None:
    assert latest_period(parse_jsonstat(_cube({}))) is None


def test_inconsistent_cube_is_schema_error() -> None:
    cube = _cube({})
    cube["size"] = [2, 1, 4]
    with pytest.raises(SourceSchemaError) as excinfo:
        parse_jsonstat(cube)
    assert excinfo.value.source == "eurostat"


def test_out_of_range_cell_is_schema_error() -> None:
    dataset = parse_jsonstat(_cube({"6": 1.0}))
    with pytest.raises(SourceSchemaError, match="outside the cube"):
        list(iter_observations(dataset))


def test_client_requests_total_exports_since_month(make_source: MakeSource) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        assert request.url.path.endswith("/statistics/1.0/data/DS-045409")
        assert params["sinceTimePeriod"] == "2025-12"
        assert params["partner"] == "EG"
        assert params["flow"] == "2"
        return httpx.Response(200, content=fixture_bytes("eurostat/latest_total_eu27_eg.json"))

    source, _ = make_source(handler)
    client = EurostatClient(source, BASE, "DS-045409")
    assert client.latest_export_month("EU27_2020", "EG", "2025-12") == "2026-09"
