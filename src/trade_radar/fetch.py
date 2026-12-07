"""``radar fetch``: plan the Comtrade calls the watchlist needs, run them, cache and normalize.

Two views are pulled for every watchlist code (and the 6-digit codes under 4-digit headings):

* ``reported``: Egypt's own imports, reporter 818, all partners (World total included), flow M.
* ``mirror``: every other country's exports to Egypt, all reporters, partner 818, flow X.

One call covers one view x one year x up to ``max_codes_per_call`` HS codes. The response is split
into one cache entry per HS code, so a later ``--hs`` or ``--force`` run touches only what it needs.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import polars as pl

from trade_radar.cache import ALL, CacheKey, CacheMeta, RawCache
from trade_radar.hs import CodeInfo
from trade_radar.normalize import View, load_cached, normalize_comtrade
from trade_radar.schemas import TRADE_FLOWS_DTYPES, empty_frame
from trade_radar.sources import comtrade
from trade_radar.sources.base import SourceError
from trade_radar.sources.comtrade import (
    AvailabilityRecord,
    ComtradeClient,
    Endpoint,
    Flow,
    records_to_frame,
)

log = logging.getLogger(__name__)


AVAILABILITY_DTYPES: Mapping[str, pl.DataType] = {
    "period": pl.Int64(),
    "reporter_code": pl.Int64(),
    "classification_code": pl.String(),
    "total_records": pl.Int64(),
    "first_released": pl.Datetime("us"),
    "last_released": pl.Datetime("us"),
    "fetched_at": pl.Datetime("us", "UTC"),
}


def availability_path(data_dir: Path) -> Path:
    """Where ``radar fetch`` keeps every reporter's annual Comtrade datasets."""
    return data_dir / "raw" / comtrade.SOURCE / "availability_annual.parquet"


def availability_frame(records: Sequence[AvailabilityRecord], fetched_at: datetime) -> pl.DataFrame:
    """One row per reporter and year with annual HS data. Comtrade timestamps carry no zone."""
    rows = [
        {
            "period": r.period,
            "reporter_code": r.reporter_code,
            "classification_code": r.classification_code,
            "total_records": r.total_records,
            "first_released": r.first_released.replace(tzinfo=None),
            "last_released": r.last_released.replace(tzinfo=None),
            "fetched_at": fetched_at,
        }
        for r in records
    ]
    return pl.DataFrame(rows, schema=pl.Schema(AVAILABILITY_DTYPES)).sort("period", "reporter_code")


def load_availability(data_dir: Path) -> pl.DataFrame:
    path = availability_path(data_dir)
    if not path.exists():
        raise SourceError(
            comtrade.SOURCE, f"{path} is missing: run `radar fetch` to record who reported when"
        )
    return pl.read_parquet(path)


def _code_or_all(code: int | None) -> str:
    return ALL if code is None else str(code)


@dataclass(frozen=True)
class ViewSpec:
    view: View
    reporter_code: int | None
    partner_code: int | None
    flow: Flow

    def cache_key(self, hs: str, year: int) -> CacheKey:
        return CacheKey(
            source=comtrade.SOURCE,
            reporter=_code_or_all(self.reporter_code),
            partner=_code_or_all(self.partner_code),
            hs=hs,
            period=str(year),
            flow=self.flow,
        )


def view_specs(reporter_code: int, include_mirror: bool = True) -> list[ViewSpec]:
    specs = [ViewSpec(View.REPORTED, reporter_code, None, "M")]
    if include_mirror:
        specs.append(ViewSpec(View.MIRROR, None, reporter_code, "X"))
    return specs


@dataclass(frozen=True)
class PlannedCall:
    spec: ViewSpec
    year: int
    codes: tuple[str, ...]


def plan_calls(
    specs: Sequence[ViewSpec],
    years: Sequence[int],
    codes: Sequence[str],
    is_cached: Callable[[CacheKey], bool],
    *,
    force: bool,
    max_codes_per_call: int,
) -> list[PlannedCall]:
    """Calls needed to fill the cache for ``codes`` x ``years`` x views. Pure: no I/O."""
    if max_codes_per_call < 1:
        raise ValueError("max_codes_per_call must be >= 1")
    plan: list[PlannedCall] = []
    for spec in specs:
        for year in years:
            todo = [c for c in codes if force or not is_cached(spec.cache_key(c, year))]
            for start in range(0, len(todo), max_codes_per_call):
                plan.append(
                    PlannedCall(spec, year, tuple(todo[start : start + max_codes_per_call]))
                )
    return plan


@dataclass
class FetchReport:
    calls: int = 0
    records: int = 0
    entries_written: int = 0
    per_call: list[str] = field(default_factory=list)


def run_plan(
    plan: Sequence[PlannedCall],
    client: ComtradeClient,
    cache: RawCache,
    *,
    max_records: int,
    endpoint: Endpoint,
    released: Mapping[int, datetime],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FetchReport:
    """Execute ``plan``, writing one cache entry per requested HS code (empty if no trade)."""
    report = FetchReport()
    for call in plan:
        records = client.trade(
            year=call.year,
            flow=call.spec.flow,
            cmd_codes=call.codes,
            reporter_code=call.spec.reporter_code,
            partner_code=call.spec.partner_code,
            max_records=max_records,
            endpoint=endpoint,
        )
        frame = records_to_frame(records)
        fetched_at = now()
        request = {
            "endpoint": endpoint,
            "period": str(call.year),
            "flowCode": call.spec.flow,
            "reporterCode": _code_or_all(call.spec.reporter_code),
            "partnerCode": _code_or_all(call.spec.partner_code),
            "cmdCode": ",".join(call.codes),
        }
        release = released.get(call.year) if call.spec.view is View.REPORTED else None
        for code in call.codes:
            part = frame.filter(pl.col("cmd_code") == code)
            meta = CacheMeta(
                key=call.spec.cache_key(code, call.year),
                fetched_at=fetched_at,
                records=part.height,
                endpoint=endpoint,
                request=request,
                dataset_last_released=release,
            )
            cache.write(part, meta)
            report.entries_written += 1
        report.calls += 1
        report.records += frame.height
        line = f"{call.spec.view} {call.year}: {len(call.codes)} codes, {frame.height} records"
        report.per_call.append(line)
        log.info("comtrade %s", line)
    return report


def check_quota(plan: Sequence[PlannedCall], remaining: int, endpoint: Endpoint) -> None:
    if endpoint == "data" and len(plan) > remaining:
        raise SourceError(
            comtrade.SOURCE,
            f"this fetch needs {len(plan)} keyed calls but only {remaining} remain today "
            "(free tier: 500/day, resets at 00:00 UTC). Narrow it with --hs or wait.",
        )


def stale_keys(
    cache: RawCache, keys: Iterable[CacheKey], released: Mapping[int, datetime]
) -> list[CacheKey]:
    """Cached ``reported`` entries fetched before Comtrade's latest release of that year."""
    stale = []
    for key in keys:
        if not cache.has(key):
            continue
        current = released.get(int(key.period))
        cached_release = cache.read_meta(key).dataset_last_released
        if current is not None and (cached_release is None or cached_release < current):
            stale.append(key)
    return stale


def build_trade_flows(
    cache: RawCache,
    specs: Sequence[ViewSpec],
    years: Sequence[int],
    code_index: Mapping[str, CodeInfo],
) -> tuple[pl.DataFrame, list[CacheKey]]:
    """Normalize every cached entry for the watchlist; also return the entries still missing."""
    frames = []
    missing: list[CacheKey] = []
    for spec in specs:
        keys = [spec.cache_key(code, year) for year in years for code in code_index]
        present = [key for key in keys if cache.has(key)]
        missing += [key for key in keys if not cache.has(key)]
        frames.append(normalize_comtrade(load_cached(cache, present), spec.view, code_index))
    flows = pl.concat(frames, how="vertical") if frames else empty_frame(TRADE_FLOWS_DTYPES)
    return flows.sort(["view", "watchlist_code", "hs_code", "year", "origin_code"]), missing


def _reported_value(condition: pl.Expr) -> pl.Expr:
    return pl.col("value_usd").filter((pl.col("view") == "reported") & condition).sum()


def coverage_summary(flows: pl.DataFrame) -> pl.DataFrame:
    """Per product line: years present per view, origins, and the share of value with usable kg.

    Uses rows at the watchlist code's own level, excluding the World total, so nothing is counted
    twice. This is a fetch sanity check, not an analysis (metrics come in Phase 2).
    """
    rows = flows.filter((pl.col("hs_code") == pl.col("watchlist_code")) & ~pl.col("is_world"))
    return (
        rows.group_by("product_line", maintain_order=True)
        .agg(
            pl.col("year").filter(pl.col("view") == "reported").n_unique().alias("years_reported"),
            pl.col("year").filter(pl.col("view") == "mirror").n_unique().alias("years_mirror"),
            pl.col("origin_code").filter(pl.col("view") == "reported").n_unique().alias("origins"),
            pl.when(_reported_value(pl.lit(True)) > 0)
            .then(_reported_value(pl.col("kg").is_not_null()) / _reported_value(pl.lit(True)))
            .alias("value_with_kg"),
        )
        .sort("product_line")
    )
