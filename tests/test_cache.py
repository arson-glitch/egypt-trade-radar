from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl

from conftest import make_record
from trade_radar.cache import CacheKey, CacheMeta, QuotaTracker, RawCache
from trade_radar.sources.comtrade import parse_trade, records_to_frame

KEY = CacheKey("comtrade", "818", "all", "240311", "2023", "M")


def _meta(key: CacheKey = KEY, records: int = 1) -> CacheMeta:
    return CacheMeta(
        key=key,
        fetched_at=datetime(2026, 12, 7, 1, 2, 3, tzinfo=UTC),
        records=records,
        endpoint="data",
        request={"period": "2023", "cmdCode": "240311"},
        dataset_last_released=datetime(2025, 7, 10, 12, 0, tzinfo=UTC),
    )


def _frame(count: int = 1) -> pl.DataFrame:
    records = [make_record(partnerCode=400 + i) for i in range(count)]
    return records_to_frame(parse_trade({"data": records}, max_records=100))


def test_roundtrip(tmp_path: Path) -> None:
    cache = RawCache(tmp_path)
    assert not cache.has(KEY)
    cache.write(_frame(2), _meta(records=2))
    assert cache.has(KEY)
    assert cache.read(KEY).height == 2
    assert cache.read_meta(KEY) == _meta(records=2)
    assert (
        tmp_path / "comtrade/reporter=818/partner=all/flow=M/period=2023/hs=240311.parquet"
    ).exists()


def test_empty_entry_is_cached_with_schema(tmp_path: Path) -> None:
    cache = RawCache(tmp_path)
    cache.write(_frame(0), _meta(records=0))
    assert cache.has(KEY)
    frame = cache.read(KEY)
    assert frame.height == 0
    assert frame.schema["primary_value"] == pl.Float64


def test_entry_without_sidecar_is_not_cached(tmp_path: Path) -> None:
    cache = RawCache(tmp_path)
    cache.write(_frame(), _meta())
    (tmp_path / KEY.stem()).with_suffix(".meta.json").unlink()
    assert not cache.has(KEY)


def test_iter_keys(tmp_path: Path) -> None:
    cache = RawCache(tmp_path)
    other = CacheKey("comtrade", "all", "818", "240311", "2023", "X")
    cache.write(_frame(), _meta())
    cache.write(_frame(), _meta(key=other))
    assert sorted(cache.iter_keys("comtrade")) == sorted([KEY, other])
    assert list(cache.iter_keys("eurostat")) == []


def test_quota_counts_per_utc_day(tmp_path: Path) -> None:
    today = [date(2026, 12, 7)]
    quota = QuotaTracker(tmp_path / "_quota.json", daily_limit=5, today=lambda: today[0])
    assert quota.remaining() == 5
    quota.record(2)
    quota.record()
    assert quota.used_today() == 3
    assert quota.remaining() == 2
    quota.record(10)
    assert quota.remaining() == 0  # never negative
    today[0] = date(2026, 12, 8)
    assert quota.used_today() == 0  # new day, fresh quota
