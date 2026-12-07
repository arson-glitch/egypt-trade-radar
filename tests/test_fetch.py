from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from conftest import FakeComtrade, SleepRecorder
from trade_radar.cache import CacheKey, CacheMeta, RawCache
from trade_radar.fetch import (
    PlannedCall,
    build_trade_flows,
    check_quota,
    coverage_summary,
    plan_calls,
    run_plan,
    stale_keys,
    view_specs,
)
from trade_radar.hs import build_code_index, load_correlation
from trade_radar.sources.base import HttpSource, SourceError
from trade_radar.sources.comtrade import ComtradeClient, records_to_frame

MakeSource = Callable[..., tuple[HttpSource, SleepRecorder]]
REPORTED, MIRROR = view_specs(818)
RELEASED = {2023: datetime(2025, 7, 10, tzinfo=UTC), 2024: datetime(2025, 4, 17, tzinfo=UTC)}


def test_view_specs() -> None:
    assert (REPORTED.reporter_code, REPORTED.partner_code, REPORTED.flow) == (818, None, "M")
    assert (MIRROR.reporter_code, MIRROR.partner_code, MIRROR.flow) == (None, 818, "X")
    assert REPORTED.cache_key("2401", 2023) == CacheKey(
        "comtrade", "818", "all", "2401", "2023", "M"
    )
    assert len(view_specs(818, include_mirror=False)) == 1


def test_plan_batches_codes_per_view_and_year() -> None:
    plan = plan_calls(
        [REPORTED, MIRROR], [2023, 2024], ["a", "b", "c"], lambda key: False,
        force=False, max_codes_per_call=2,
    )  # fmt: skip
    assert [(c.spec.view, c.year, c.codes) for c in plan] == [
        ("reported", 2023, ("a", "b")),
        ("reported", 2023, ("c",)),
        ("reported", 2024, ("a", "b")),
        ("reported", 2024, ("c",)),
        ("mirror", 2023, ("a", "b")),
        ("mirror", 2023, ("c",)),
        ("mirror", 2024, ("a", "b")),
        ("mirror", 2024, ("c",)),
    ]


def test_plan_skips_cached_unless_forced() -> None:
    cached = {REPORTED.cache_key("a", 2023), REPORTED.cache_key("b", 2023)}
    plan = plan_calls([REPORTED], [2023], ["a", "b", "c"], cached.__contains__,
                      force=False, max_codes_per_call=50)  # fmt: skip
    assert [c.codes for c in plan] == [("c",)]
    everything = plan_calls([REPORTED], [2023], ["a", "b", "c"], cached.__contains__,
                            force=True, max_codes_per_call=50)  # fmt: skip
    assert [c.codes for c in everything] == [("a", "b", "c")]
    nothing = plan_calls([REPORTED], [2023], ["a", "b"], cached.__contains__,
                         force=False, max_codes_per_call=50)  # fmt: skip
    assert nothing == []


def test_quota_guard() -> None:
    plan = [PlannedCall(REPORTED, 2023, ("a",))] * 3
    check_quota(plan, remaining=3, endpoint="data")
    with pytest.raises(SourceError, match="needs 3 keyed calls but only 2 remain"):
        check_quota(plan, remaining=2, endpoint="data")
    check_quota(plan, remaining=0, endpoint="preview")  # preview does not use the key quota


def _client(make_source: MakeSource, fake: FakeComtrade) -> ComtradeClient:
    source, _ = make_source(fake)
    return ComtradeClient(source, "https://comtradeapi.un.org", api_key="k")


def test_run_plan_writes_one_entry_per_code_even_when_empty(
    tmp_path: Path, make_source: MakeSource
) -> None:
    fake = FakeComtrade()
    cache = RawCache(tmp_path)
    plan = [
        PlannedCall(REPORTED, 2023, ("240311", "0901")),
        PlannedCall(MIRROR, 2023, ("240311",)),
    ]
    report = run_plan(plan, _client(make_source, fake), cache, max_records=1000,
                      endpoint="data", released=RELEASED)  # fmt: skip
    assert report.calls == 2
    assert report.entries_written == 3
    moassel = cache.read_meta(REPORTED.cache_key("240311", 2023))
    coffee = cache.read_meta(REPORTED.cache_key("0901", 2023))  # no coffee in the fixtures
    mirror = cache.read_meta(MIRROR.cache_key("240311", 2023))
    assert moassel.records > 0
    assert coffee.records == 0
    assert cache.read(REPORTED.cache_key("0901", 2023)).height == 0
    assert moassel.dataset_last_released == RELEASED[2023]
    assert mirror.dataset_last_released is None  # many reporters: no single release date
    assert moassel.request["cmdCode"] == "240311,0901"
    assert "k" not in moassel.request.values()  # no key in the stored request
    params = fake.trade_requests[1].url.params
    assert "reporterCode" not in params  # mirror asks every reporter
    assert params["partnerCode"] == "818"


def test_stale_keys(tmp_path: Path) -> None:
    cache = RawCache(tmp_path)
    key = REPORTED.cache_key("240311", 2023)
    frame = records_to_frame([])
    meta = CacheMeta(key, datetime(2026, 1, 1, tzinfo=UTC), 0, "data", {},
                     datetime(2024, 3, 21, tzinfo=UTC))  # fmt: skip
    cache.write(frame, meta)
    assert stale_keys(cache, [key], RELEASED) == [key]  # Comtrade re-released 2023 in 2025
    assert stale_keys(cache, [key], {2023: datetime(2024, 3, 21, tzinfo=UTC)}) == []
    assert stale_keys(cache, [REPORTED.cache_key("0901", 2023)], RELEASED) == []  # not cached


def test_build_trade_flows_and_coverage(tmp_path: Path, make_source: MakeSource) -> None:
    fake = FakeComtrade()
    cache = RawCache(tmp_path)
    index = build_code_index([("Moassel", ["240311"])], load_correlation())
    plan = plan_calls([REPORTED, MIRROR], [2023, 2024], list(index), cache.has,
                      force=False, max_codes_per_call=50)  # fmt: skip
    run_plan(plan, _client(make_source, fake), cache, max_records=1000, endpoint="data",
             released=RELEASED)  # fmt: skip
    flows, missing = build_trade_flows(cache, [REPORTED, MIRROR], [2023, 2024, 2025], index)
    assert {(k.period, k.flow) for k in missing} == {("2025", "M"), ("2025", "X")}
    assert set(flows.get_column("view")) == {"reported", "mirror"}
    assert set(flows.get_column("year")) == {2023, 2024}
    summary = coverage_summary(flows).row(0, named=True)
    assert summary["product_line"] == "Moassel"
    assert (summary["years_reported"], summary["years_mirror"]) == (2, 2)
    assert 0 < summary["value_with_kg"] < 1  # 2024 has no weights


def test_unrequested_codes_in_a_response_are_refused(make_source: MakeSource) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return FakeComtrade()(
            httpx.Request("GET", str(request.url.copy_set_param("cmdCode", "240311,1509")))
        )

    source, _ = make_source(handler)
    client = ComtradeClient(source, "https://comtradeapi.un.org", api_key="k")
    with pytest.raises(SourceError, match="codes not requested"):
        client.trade(year=2023, flow="M", cmd_codes=["1509"], reporter_code=818,
                     partner_code=None, max_records=1000)  # fmt: skip
