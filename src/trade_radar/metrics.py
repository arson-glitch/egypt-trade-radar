"""Phase 2 metrics: pure functions from the normalized TRADE_FLOWS table to analysis tables.

Every definition, worked example and caveat is in ``docs/METHOD.md``, section "Metrics". Nothing
here reads or writes files, and nothing fills a gap: a missing input gives a missing (null)
output, with a status column that says why.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, fields
from typing import Literal

import polars as pl

from trade_radar.hs import CodeInfo

# Comtrade partner codes that are not countries: World, Bunkers, Free Zones, Special Categories,
# Neutral Zone and every "..., nes" area. From Comtrade's partnerAreas.json, checked 2026-12-07.
NON_COUNTRY_CODES: frozenset[int] = frozenset(
    {0, 129, 221, 290, 471, 472, 473, 490, 492, 527, 536, 568, 577, 636, 637, 697, 837, 838, 839,
     879, 899}
)  # fmt: skip

SeriesLevel = Literal["code", "line"]
SERIES = ["series_level", "series"]
SERIES_YEAR = [*SERIES, "year"]
_CONTINUITY_RANK = {"continuous": 0, "minor_break": 1, "break": 2}
_ROW_COLUMNS = [
    "view",
    "year",
    "origin_code",
    "origin_iso3",
    "origin_name",
    "is_world",
    "hs_code",
    "value_usd",
    "kg",
    "kg_estimated",
    "qty",
    "qty_unit",
    "value_basis",
]
_EPSILON = 1e-12


# --- scalar helpers (also used by rank.py and the tests) --------------------------------------


def cagr(start: float | None, end: float | None, years: int) -> float | None:
    """Compound annual growth rate from ``start`` to ``end`` over ``years``; None if undefined."""
    if start is None or end is None or start <= 0 or end < 0 or years < 1:
        return None
    return float((end / start) ** (1.0 / years) - 1.0)


def crosses_break(start_year: int, end_year: int, break_years: Sequence[int]) -> bool:
    """True if an HS revision takes effect after ``start_year`` and no later than ``end_year``."""
    return any(start_year < year <= end_year for year in break_years)


def weighted_quantile(values: Sequence[float], weights: Sequence[float], q: float) -> float:
    """The first value, in ascending order, at which the cumulative weight share reaches ``q``."""
    if not values or len(values) != len(weights) or not 0 < q <= 1:
        raise ValueError("need matching, non-empty values and weights and 0 < q <= 1")
    total = sum(weights)
    if total <= 0:
        raise ValueError("weights must add up to more than 0")
    running = 0.0
    for value, weight in sorted(zip(values, weights, strict=True)):
        running += weight
        if running / total >= q - _EPSILON:
            return value
    return max(values)


def is_country(code: pl.Expr) -> pl.Expr:
    return ~code.is_in(sorted(NON_COUNTRY_CODES))


# --- inputs: series, reporting years ----------------------------------------------------------


def series_keys(code_index: Mapping[str, CodeInfo]) -> pl.DataFrame:
    """One row per series: every code in the index, and every product line.

    ``headline`` marks the series that carry totals: watchlist codes and lines (not the 6-digit
    detail under a 4-digit heading). A line takes the worst continuity label of its codes.
    """
    rows: list[dict[str, object]] = []
    line_codes: dict[str, set[str]] = {}
    line_worst: dict[str, str] = {}
    for info in code_index.values():
        is_watch = info.hs_code == info.watchlist_code
        rows.append(
            {
                "series_level": "code",
                "series": info.hs_code,
                "product_line": info.product_line,
                "watchlist_code": info.watchlist_code,
                "hs_level": len(info.hs_code),
                "headline": is_watch,
                "continuity": info.code_continuity,
                "n_codes": 1,
            }
        )
        line_codes.setdefault(info.product_line, set()).add(info.watchlist_code)
        current = line_worst.get(info.product_line, "continuous")
        candidate = info.watchlist_code_continuity
        if _CONTINUITY_RANK[candidate] > _CONTINUITY_RANK[current]:
            current = candidate
        line_worst[info.product_line] = current
    for line, codes in line_codes.items():
        rows.append(
            {
                "series_level": "line",
                "series": line,
                "product_line": line,
                "watchlist_code": None,
                "hs_level": None,
                "headline": True,
                "continuity": line_worst[line],
                "n_codes": len(codes),
            }
        )
    schema = {
        "series_level": pl.String,
        "series": pl.String,
        "product_line": pl.String,
        "watchlist_code": pl.String,
        "hs_level": pl.Int64,
        "headline": pl.Boolean,
        "continuity": pl.String,
        "n_codes": pl.Int64,
    }
    return pl.DataFrame(rows, schema=schema)


def tag_series(flows: pl.DataFrame) -> pl.DataFrame:
    """Each flow row once per series it belongs to: its own code, and its line if it is a
    watchlist code's own row (children are never added into a line)."""
    code = flows.select(
        pl.lit("code").alias("series_level"), pl.col("hs_code").alias("series"), *_ROW_COLUMNS
    )
    line = flows.filter(pl.col("hs_code") == pl.col("watchlist_code")).select(
        pl.lit("line").alias("series_level"), pl.col("product_line").alias("series"), *_ROW_COLUMNS
    )
    return pl.concat([code, line], how="vertical")


def reporting_status(
    availability: pl.DataFrame, years: Sequence[int], reporter_code: int, provisional_share: float
) -> pl.DataFrame:
    """Per year: how many countries have published annual data, whether the reporter has, and
    whether partner data for the year is provisional (fewer reporters than usual)."""
    counts = (
        availability.filter(pl.col("period").is_in(list(years)))
        .group_by("period")
        .agg(
            pl.col("reporter_code").n_unique().alias("reporters"),
            (pl.col("reporter_code") == reporter_code).any().alias("egypt_reported"),
        )
        .rename({"period": "year"})
    )
    grid = pl.DataFrame({"year": list(years)}, schema={"year": pl.Int64})
    out = grid.join(counts, on="year", how="left").with_columns(
        pl.col("reporters").fill_null(0).cast(pl.Int64),  # a count: no datasets means 0
        pl.col("egypt_reported").fill_null(False),
    )
    median = out.get_column("reporters").median()
    threshold = provisional_share * float(median) if isinstance(median, int | float) else 0.0
    return out.with_columns((pl.col("reporters") < threshold).alias("provisional")).sort("year")


def hs_break_years(availability: pl.DataFrame, reporter_code: int) -> tuple[int, ...]:
    """Years in which the reporter switched HS version (2022 for Egypt: H4 to H6)."""
    own = availability.filter(pl.col("reporter_code") == reporter_code).sort("period")
    breaks = []
    previous: str | None = None
    for period, version in own.select("period", "classification_code").iter_rows():
        if previous is not None and version != previous:
            breaks.append(int(period))
        previous = str(version)
    return tuple(breaks)


def describe_series(keys: pl.DataFrame, flows: pl.DataFrame) -> pl.DataFrame:
    """The series table plus each code's HS description, the latest one Comtrade published for it
    (lines have none)."""
    names = (
        flows.filter(pl.col("hs_description").is_not_null())
        .group_by("hs_code")
        .agg(
            pl.col("hs_description").sort_by(["year", "hs_description"]).last().alias("description")
        )
        .rename({"hs_code": "series"})
        .with_columns(pl.lit("code").alias("series_level"))
    )
    return keys.join(names, on=SERIES, how="left")


def data_dates(
    availability: pl.DataFrame, flows: pl.DataFrame, years: Sequence[int], reporter_code: int
) -> pl.DataFrame:
    """Per year: the reporter's HS version, when Comtrade last released its data, whether the year
    starts a new HS version, and when this project last fetched any row for the year."""
    breaks = hs_break_years(availability, reporter_code)
    own = (
        availability.filter(pl.col("reporter_code") == reporter_code)
        .group_by("period")
        .agg(
            pl.col("classification_code").sort_by("last_released").last().alias("egypt_hs_version"),
            pl.col("last_released").max().alias("egypt_released"),
        )
        .rename({"period": "year"})
        .with_columns(pl.col("year").cast(pl.Int64))
    )
    fetched = flows.group_by("year").agg(pl.col("fetched_at").max())
    grid = pl.DataFrame({"year": list(years)}, schema={"year": pl.Int64})
    return (
        grid.join(own, on="year", how="left")
        .join(fetched.with_columns(pl.col("year").cast(pl.Int64)), on="year", how="left")
        .with_columns(pl.col("year").is_in(list(breaks)).alias("hs_break"))
        .sort("year")
    )


# --- market size and growth -------------------------------------------------------------------


def market_by_year(
    tagged: pl.DataFrame, keys: pl.DataFrame, years: Sequence[int], reporting: pl.DataFrame
) -> pl.DataFrame:
    """Per series and year: Egypt-reported value and kg (World rows) and the mirror total."""
    grid = keys.select(*SERIES, "product_line", "headline", "continuity", "n_codes").join(
        pl.DataFrame({"year": list(years)}, schema={"year": pl.Int64}), how="cross"
    )
    world = (
        tagged.filter((pl.col("view") == "reported") & pl.col("is_world"))
        .group_by(SERIES_YEAR)
        .agg(
            pl.len().alias("codes_reported"),
            pl.col("value_usd").sum().alias("_value"),
            pl.col("kg").count().alias("_kg_rows"),
            pl.col("kg").sum().alias("_kg"),
            pl.col("kg_estimated").any().alias("_kg_estimated"),
        )
    )
    mirror = (
        tagged.filter(pl.col("view") == "mirror")
        .group_by(SERIES_YEAR)
        .agg(
            pl.col("value_usd").sum().alias("mirror_value_usd"),
            pl.col("origin_code").n_unique().alias("mirror_reporters"),
        )
    )
    complete = pl.col("codes_reported") == pl.col("n_codes")
    kg_complete = complete & (pl.col("_kg_rows") == pl.col("n_codes"))
    return (
        grid.join(world, on=SERIES_YEAR, how="left")
        .join(mirror, on=SERIES_YEAR, how="left")
        .join(
            reporting.select("year", pl.col("provisional").alias("mirror_provisional")), on="year"
        )
        .with_columns(
            pl.col("codes_reported").fill_null(0).cast(pl.Int64),
            pl.when(complete).then(pl.col("_value")).alias("value_usd"),
            pl.when(kg_complete).then(pl.col("_kg")).alias("kg"),
            pl.when(kg_complete).then(pl.col("_kg_estimated")).alias("kg_estimated"),
        )
        .select(
            *SERIES_YEAR,
            "product_line",
            "headline",
            "continuity",
            "n_codes",
            "codes_reported",
            "value_usd",
            "kg",
            "kg_estimated",
            "mirror_value_usd",
            "mirror_reporters",
            "mirror_provisional",
        )
        .sort(SERIES_YEAR)
    )


def growth(
    market: pl.DataFrame, base_year: int, windows: Sequence[int], break_years: Sequence[int]
) -> pl.DataFrame:
    """Per series: value and kg in the base year T and T-n, and the CAGR of each over window n.

    Value growth is in current USD. Volume growth uses Egypt's kg, which are UNSD estimates.
    """
    out = market.filter(pl.col("year") == base_year).select(
        *SERIES,
        "product_line",
        "headline",
        "continuity",
        pl.lit(base_year).alias("base_year"),
        pl.col("value_usd").alias("value_t"),
        pl.col("kg").alias("kg_t"),
    )
    for n in windows:
        start = market.filter(pl.col("year") == base_year - n).select(
            *SERIES, pl.col("value_usd").alias(f"value_t{n}"), pl.col("kg").alias(f"kg_t{n}")
        )
        out = out.join(start, on=SERIES, how="left")
        crosses = pl.lit(crosses_break(base_year - n, base_year, break_years))
        for measure, prefix in (("value", "cagr"), ("kg", "kg_cagr")):
            v0, v1 = pl.col(f"{measure}_t{n}"), pl.col(f"{measure}_t")
            status = (
                pl.when(v0.is_null() | v1.is_null() | (v0 <= 0))
                .then(pl.lit("missing"))
                .when(crosses & (pl.col("continuity") == "break"))
                .then(pl.lit("hs_break"))
                .when(crosses & (pl.col("continuity") == "minor_break"))
                .then(pl.lit("minor_break"))
                .otherwise(pl.lit("ok"))
            )
            name = "growth_status" if measure == "value" else "kg_growth_status"
            out = out.with_columns(status.alias(f"{name}_{n}y")).with_columns(
                pl.when(pl.col(f"{name}_{n}y").is_in(["ok", "minor_break"]))
                .then((v1 / v0) ** (1.0 / n) - 1.0)
                .alias(f"{prefix}_{n}y")
            )
    return out.sort(SERIES)


# --- suppliers: shares, share changes, concentration ------------------------------------------


def origin_shares(tagged: pl.DataFrame) -> pl.DataFrame:
    """Per series, year and origin: Egypt-reported value and its share of all partner rows."""
    return (
        tagged.filter((pl.col("view") == "reported") & ~pl.col("is_world"))
        .group_by(*SERIES_YEAR, "origin_code")
        .agg(
            pl.col("origin_iso3").first(),
            pl.col("origin_name").first(),
            pl.col("value_usd").sum(),
        )
        .with_columns(
            (pl.col("value_usd") / pl.col("value_usd").sum().over(SERIES_YEAR)).alias("share"),
            is_country(pl.col("origin_code")).alias("is_country"),
        )
        .sort([*SERIES_YEAR, "value_usd"], descending=[False, False, False, True])
    )


def share_changes(
    shares: pl.DataFrame,
    keys: pl.DataFrame,
    base_year: int,
    windows: Sequence[int],
    top_n: int,
    break_years: Sequence[int],
) -> pl.DataFrame:
    """Per series and country origin seen in T, T-3 or T-5: share in each year, change in
    percentage points, whether the origin is new, and its rank in T."""
    labelled = [(base_year, "t")] + [(base_year - n, f"t{n}") for n in windows]
    wanted = [year for year, _ in labelled]
    totals = shares.filter(pl.col("year").is_in(wanted)).group_by(SERIES_YEAR).len()
    country = shares.filter(pl.col("is_country") & pl.col("year").is_in(wanted))
    out = country.group_by(*SERIES, "origin_code").agg(
        pl.col("origin_iso3").first(), pl.col("origin_name").first()
    )
    for year, label in labelled:
        found = country.filter(pl.col("year") == year).select(
            *SERIES, "origin_code", pl.col("share").alias("_share")
        )
        has_total = totals.filter(pl.col("year") == year).select(
            *SERIES, pl.lit(True).alias("_has_total")
        )
        out = (
            out.join(found, on=[*SERIES, "origin_code"], how="left")
            .join(has_total, on=SERIES, how="left")
            .with_columns(
                # No row while the series had imports that year: nothing recorded, share 0.
                pl.when(pl.col("_share").is_not_null())
                .then(pl.col("_share"))
                .when(pl.col("_has_total"))
                .then(0.0)
                .alias(f"share_{label}"),
                pl.col("_share").is_not_null().alias(f"_row_{label}"),
            )
            .drop("_share", "_has_total")
        )
    out = out.join(keys.select(*SERIES, "product_line", "continuity"), on=SERIES, how="left")
    for n in windows:
        broken = crosses_break(base_year - n, base_year, break_years)
        change = 100 * (pl.col("share_t") - pl.col(f"share_t{n}"))
        out = out.with_columns(
            pl.when(pl.lit(broken) & (pl.col("continuity") == "break"))
            .then(None)
            .otherwise(change)
            .alias(f"change_pp_{n}y"),
            (
                ~pl.col(f"_row_t{n}")
                & pl.col(f"share_t{n}").is_not_null()
                & (pl.col("share_t") > 0)
            ).alias(f"new_since_{n}y"),
        )
    out = out.sort(
        [*SERIES, "share_t", "origin_iso3"],
        descending=[False, False, True, False],
        nulls_last=True,
    ).with_columns(pl.int_range(1, pl.len() + 1).over(SERIES).alias("_order"))
    return (
        out.with_columns(
            pl.when(pl.col("share_t") > 0).then(pl.col("_order")).alias("rank_t"),
        )
        .with_columns((pl.col("rank_t") <= top_n).fill_null(False).alias("top"))
        .drop("_order", *[c for c in out.columns if c.startswith("_row_")])
        .with_columns(pl.lit(base_year).alias("base_year"))
    )


def concentration(shares: pl.DataFrame) -> pl.DataFrame:
    """Per series and year: HHI over country origins (0-10,000), effective number of suppliers,
    top origin, and the unallocated share."""
    totals = shares.group_by(SERIES_YEAR).agg(pl.col("value_usd").sum().alias("total_usd"))
    country = (
        shares.filter(pl.col("is_country") & (pl.col("value_usd") > 0))
        .with_columns(
            (pl.col("value_usd") / pl.col("value_usd").sum().over(SERIES_YEAR)).alias("_alloc")
        )
        .sort([*SERIES_YEAR, "value_usd"], descending=[False, False, False, True])
    )
    hhi = country.group_by(SERIES_YEAR, maintain_order=True).agg(
        ((100 * pl.col("_alloc")) ** 2).sum().alias("hhi"),
        pl.len().alias("country_origins"),
        pl.col("value_usd").sum().alias("allocated_usd"),
        pl.col("origin_iso3")
        .sort_by("value_usd", descending=True)
        .first()
        .alias("top_origin_iso3"),
        pl.col("origin_name")
        .sort_by("value_usd", descending=True)
        .first()
        .alias("top_origin_name"),
        pl.col("_alloc").max().alias("top_origin_share"),
    )
    return (
        totals.join(hhi, on=SERIES_YEAR, how="left")
        .with_columns(
            pl.col("country_origins").fill_null(0).cast(pl.Int64),
            pl.col("allocated_usd").fill_null(0.0),  # sum over no country rows
        )
        .with_columns(
            pl.when(pl.col("total_usd") > 0)
            .then(1 - pl.col("allocated_usd") / pl.col("total_usd"))
            .alias("unallocated_share"),
            pl.when(pl.col("hhi") > 0).then(10_000 / pl.col("hhi")).alias("effective_suppliers"),
        )
        .sort(SERIES_YEAR)
    )


# --- prices -----------------------------------------------------------------------------------


def unit_values(tagged: pl.DataFrame, keys: pl.DataFrame, min_origin_share: float) -> pl.DataFrame:
    """Per HS code, year and origin, from the mirror view: unit value (USD/kg), its status, the
    origin's share of the code's partner-reported value, and whether it counts for summaries
    (reliable kg and at least ``min_origin_share`` of the value: no sample-sized shipments)."""
    status = (
        pl.when(pl.col("kg").is_null())
        .then(pl.lit("no_kg"))
        .when(pl.col("kg_estimated"))
        .then(pl.lit("estimated_kg"))
        .otherwise(pl.lit("ok"))
    )
    return (
        tagged.filter((pl.col("series_level") == "code") & (pl.col("view") == "mirror"))
        .select(
            *SERIES_YEAR,
            "origin_code",
            "origin_iso3",
            "origin_name",
            "value_usd",
            "value_basis",
            "kg",
            "kg_estimated",
            "qty",
            "qty_unit",
        )
        .with_columns(
            status.alias("status"),
            pl.when(pl.col("kg").is_not_null())
            .then(pl.col("value_usd") / pl.col("kg"))
            .alias("unit_value"),
        )
        .with_columns(
            (pl.col("status") == "ok").alias("reliable"),
            (pl.col("value_usd") / pl.col("value_usd").sum().over(SERIES_YEAR)).alias(
                "value_share"
            ),
        )
        .with_columns(
            (pl.col("reliable") & (pl.col("value_share") >= min_origin_share - _EPSILON)).alias(
                "in_price_summary"
            )
        )
        .join(keys.select(*SERIES, "product_line", "watchlist_code", "hs_level"), on=SERIES)
        .sort([*SERIES_YEAR, "origin_code"])
    )


def _kg_quantile(q: float) -> pl.Expr:
    # _cum rises with unit_value, so the cheapest value past q is the first one in price order.
    return pl.col("unit_value").filter(pl.col("_cum") >= q - _EPSILON).min()


def unit_value_summary(
    uv: pl.DataFrame, reporting: pl.DataFrame, min_origins: int, min_coverage: float
) -> pl.DataFrame:
    """Per HS code and year, over the origins that count (``in_price_summary``): median, min and
    max unit value, quartiles across origins and the price spread (P75/P25, each origin once),
    kg-weighted quartiles (where the volume is bought), and whether the summary is reliable."""
    counted = (
        uv.filter(pl.col("in_price_summary"))
        .sort([*SERIES_YEAR, "unit_value"])
        .with_columns(
            (pl.col("kg").cum_sum().over(SERIES_YEAR) / pl.col("kg").sum().over(SERIES_YEAR)).alias(
                "_cum"
            )
        )
    )
    price = pl.col("unit_value")
    stats = counted.group_by(SERIES_YEAR).agg(
        pl.len().alias("n_counted"),
        price.median().alias("median_uv"),
        price.min().alias("min_uv"),
        price.max().alias("max_uv"),
        pl.col("origin_iso3").sort_by("unit_value").first().alias("min_origin"),
        pl.col("origin_iso3").sort_by("unit_value").last().alias("max_origin"),
        price.quantile(0.25, interpolation="linear").alias("p25_uv"),
        price.quantile(0.75, interpolation="linear").alias("p75_uv"),
        _kg_quantile(0.25).alias("kg_p25_uv"),
        _kg_quantile(0.50).alias("kg_p50_uv"),
        _kg_quantile(0.75).alias("kg_p75_uv"),
    )
    everything = uv.group_by(*SERIES_YEAR, "product_line", "watchlist_code", "hs_level").agg(
        pl.len().alias("n_origins"),
        pl.col("reliable").sum().alias("n_reliable"),
        pl.col("value_usd").sum().alias("partner_value_usd"),
        pl.col("value_usd").filter(pl.col("reliable")).sum().alias("_reliable_value"),
    )
    return (
        everything.join(stats, on=SERIES_YEAR, how="left")
        .join(reporting.select("year", "provisional"), on="year", how="left")
        .with_columns(
            pl.col("n_counted").fill_null(0).cast(pl.Int64),  # a count of origins
            pl.col("n_reliable").cast(pl.Int64),
            pl.when(pl.col("partner_value_usd") > 0)
            .then(pl.col("_reliable_value") / pl.col("partner_value_usd"))
            .alias("reliable_value_share"),
            (pl.col("p75_uv") / pl.col("p25_uv")).alias("price_spread"),
        )
        .with_columns(
            (
                (pl.col("n_counted") >= min_origins)
                & (pl.col("reliable_value_share") >= min_coverage - _EPSILON)
            )
            .fill_null(False)
            .alias("reliable")
        )
        .drop("_reliable_value")
        .sort(SERIES_YEAR)
    )


# --- mirror check -----------------------------------------------------------------------------


def mirror_gaps(
    tagged: pl.DataFrame,
    keys: pl.DataFrame,
    availability: pl.DataFrame,
    reporting: pl.DataFrame,
    threshold: float,
) -> pl.DataFrame:
    """Per headline series, year and country origin: Egypt-reported imports (R), the origin's
    reported exports to Egypt (M), the gap (R - M) / max(R, M), and a status."""
    headline = keys.filter(pl.col("headline")).select(SERIES)
    years = reporting.get_column("year").to_list()
    base = tagged.filter(
        is_country(pl.col("origin_code")) & ~pl.col("is_world") & pl.col("year").is_in(years)
    ).join(headline, on=SERIES, how="semi")
    group = [*SERIES_YEAR, "origin_code"]
    reported = (
        base.filter(pl.col("view") == "reported")
        .group_by(group)
        .agg(
            pl.col("origin_iso3").first(),
            pl.col("origin_name").first(),
            pl.col("value_usd").sum().alias("_r"),
        )
    )
    mirrored = (
        base.filter(pl.col("view") == "mirror")
        .group_by(group)
        .agg(
            pl.col("origin_iso3").first().alias("_iso3_m"),
            pl.col("origin_name").first().alias("_name_m"),
            pl.col("value_usd").sum().alias("_m"),
        )
    )
    partner_reported = availability.select(
        pl.col("period").alias("year"),
        pl.col("reporter_code").alias("origin_code"),
        pl.lit(True).alias("partner_reported"),
    ).unique()
    r, m = pl.col("reported_usd"), pl.col("mirror_usd")
    status = (
        pl.when(m.is_null())
        .then(pl.lit("partner_not_reporting"))
        .when(r.is_null())
        .then(pl.lit("egypt_not_reporting"))
        .when(r == 0)
        .then(pl.lit("partner_only"))
        .when(m == 0)
        .then(pl.lit("egypt_only"))
        .otherwise(pl.lit("both"))
    )
    biggest = pl.max_horizontal(r, m)
    return (
        reported.join(mirrored, on=group, how="full", coalesce=True)
        .join(partner_reported, on=["year", "origin_code"], how="left")
        .join(reporting.select("year", "egypt_reported", "provisional"), on="year", how="left")
        .with_columns(
            pl.coalesce("origin_iso3", "_iso3_m").alias("origin_iso3"),
            pl.coalesce("origin_name", "_name_m").alias("origin_name"),
            # No row while that side reported the year: nothing was recorded, so 0.
            pl.when(pl.col("_r").is_not_null())
            .then(pl.col("_r"))
            .when(pl.col("egypt_reported"))
            .then(0.0)
            .alias("reported_usd"),
            pl.when(pl.col("_m").is_not_null())
            .then(pl.col("_m"))
            .when(pl.col("partner_reported"))
            .then(0.0)
            .alias("mirror_usd"),
        )
        .with_columns(status.alias("status"))
        .with_columns(
            pl.when(r.is_not_null() & m.is_not_null() & (biggest > 0))
            .then((r - m) / biggest)
            .alias("gap")
        )
        .with_columns((pl.col("gap").abs() > threshold).fill_null(False).alias("flagged"))
        .join(keys.select(*SERIES, "product_line"), on=SERIES, how="left")
        .select(
            *group,
            "origin_iso3",
            "origin_name",
            "product_line",
            "reported_usd",
            "mirror_usd",
            "gap",
            "flagged",
            "status",
            "provisional",
        )
        .sort([*SERIES_YEAR, "reported_usd"], descending=[False, False, False, True])
    )


# --- data quality -----------------------------------------------------------------------------


@dataclass(frozen=True)
class QualityRules:
    weights: Mapping[str, float]  # keys: years, quantity, mirror
    good_from: float
    fair_from: float
    mirror_gap_flag: float
    min_quantity_coverage: float


def _grade(score: float | None, rules: QualityRules) -> str | None:
    if score is None:
        return None
    if score >= rules.good_from:
        return "good"
    return "fair" if score >= rules.fair_from else "poor"


def data_quality(
    market: pl.DataFrame,
    tagged: pl.DataFrame,
    gaps: pl.DataFrame,
    keys: pl.DataFrame,
    window: Sequence[int],
    rules: QualityRules,
) -> pl.DataFrame:
    """Per headline series over ``window``: the three components, the score, grade and flags."""
    window = list(window)
    in_window = pl.col("year").is_in(window)
    years = (
        market.filter(in_window & pl.col("headline"))
        .group_by(SERIES)
        .agg(
            pl.col("year").filter(pl.col("value_usd").is_null()).sort().alias("missing_years"),
            (pl.col("value_usd").is_not_null().sum() / len(window)).alias("years"),
        )
    )
    reliable_kg = pl.col("kg").is_not_null() & ~pl.col("kg_estimated").fill_null(True)
    quantity = (
        tagged.filter((pl.col("view") == "mirror") & in_window)
        .group_by(SERIES)
        .agg(
            pl.col("value_usd").filter(reliable_kg).sum().alias("_q_ok"),
            pl.col("value_usd").sum().alias("_q_all"),
        )
        .with_columns(
            pl.when(pl.col("_q_all") > 0).then(pl.col("_q_ok") / pl.col("_q_all")).alias("quantity")
        )
        .select(*SERIES, "quantity")
    )
    checked = pl.col("status").is_in(["both", "egypt_only", "partner_only"])
    weight = pl.max_horizontal("reported_usd", "mirror_usd")
    mirror = (
        gaps.filter(in_window)
        .group_by(SERIES)
        .agg(
            weight.filter(checked & ~pl.col("flagged")).sum().alias("_m_ok"),
            weight.filter(checked).sum().alias("_m_all"),
            pl.col("reported_usd").filter(checked).sum().alias("_r_checked"),
            pl.col("mirror_usd").filter(checked).sum().alias("_m_checked"),
            pl.col("reported_usd").sum().alias("_r_all"),
        )
        .with_columns(
            pl.when(pl.col("_m_all") > 0).then(pl.col("_m_ok") / pl.col("_m_all")).alias("mirror"),
            pl.when(pl.col("_r_all") > 0)
            .then(pl.col("_r_checked") / pl.col("_r_all"))
            .alias("mirror_checked_share"),
            pl.when(pl.max_horizontal("_r_checked", "_m_checked") > 0)
            .then(
                (pl.col("_r_checked") - pl.col("_m_checked"))
                / pl.max_horizontal("_r_checked", "_m_checked")
            )
            .alias("mirror_total_gap"),
        )
        .select(*SERIES, "mirror", "mirror_checked_share", "mirror_total_gap")
    )
    table = (
        keys.filter(pl.col("headline"))
        .select(*SERIES, "product_line", "continuity")
        .join(years, on=SERIES, how="left")
        .join(quantity, on=SERIES, how="left")
        .join(mirror, on=SERIES, how="left")
        .sort(SERIES)
    )
    good = rules.good_from / 100
    rows = []
    for row in table.iter_rows(named=True):
        parts = {name: row[name] for name in ("years", "quantity", "mirror")}
        usable = {k: v for k, v in parts.items() if v is not None and rules.weights[k] > 0}
        total_weight = sum(rules.weights[k] for k in usable)
        score = (
            100 * sum(rules.weights[k] * v for k, v in usable.items()) / total_weight
            if total_weight > 0
            else None
        )
        flags: list[str] = []
        if row["missing_years"]:
            flags.append("no Egypt data for " + ", ".join(str(y) for y in row["missing_years"]))
        if parts["quantity"] is None:
            flags.append("no partner-reported weights")
        elif parts["quantity"] < max(good, rules.min_quantity_coverage):
            flags.append(f"reliable kg for only {parts['quantity']:.0%} of partner-reported value")
        if parts["mirror"] is None:
            flags.append("no mirror check possible: suppliers do not report to Comtrade")
        elif parts["mirror"] < good:
            flags.append(
                f"partner data differs by more than {rules.mirror_gap_flag:.0%} "
                f"on {1 - parts['mirror']:.0%} of checked trade by origin "
                f"(totals differ by {abs(row['mirror_total_gap'] or 0):.0%})"
            )
        if row["continuity"] == "break":
            flags.append("HS2022 split: no comparison across 2021/2022")
        elif row["continuity"] == "minor_break":
            flags.append("HS2022 minor change joined across 2021/2022")
        rows.append({**row, "score": score, "grade": _grade(score, rules), "flags": flags})
    schema = pl.Schema(
        {**table.schema, "score": pl.Float64(), "grade": pl.String(), "flags": pl.List(pl.String())}
    )
    return pl.DataFrame(rows, schema=schema).with_columns(
        pl.lit(window[0]).alias("window_start"), pl.lit(window[-1]).alias("window_end")
    )


# --- everything together ----------------------------------------------------------------------


@dataclass(frozen=True)
class MetricParams:
    base_year: int
    first_year: int
    reporter_code: int
    windows: tuple[int, ...]
    top_origins: int
    min_origins_for_prices: int
    min_origin_share_for_prices: float
    provisional_reporter_share: float
    quality: QualityRules

    @property
    def years(self) -> list[int]:
        return list(range(self.first_year, self.base_year + 1))


@dataclass(frozen=True)
class MetricTables:
    """Every table `radar metrics` writes, one Parquet file each in outputs/tables/."""

    series: pl.DataFrame
    reporting: pl.DataFrame
    market_by_year: pl.DataFrame
    growth: pl.DataFrame
    origin_shares: pl.DataFrame
    share_changes: pl.DataFrame
    concentration: pl.DataFrame
    unit_values: pl.DataFrame
    unit_value_summary: pl.DataFrame
    mirror_gaps: pl.DataFrame
    data_quality: pl.DataFrame

    def items(self) -> Iterator[tuple[str, pl.DataFrame]]:
        for item in fields(self):
            yield item.name, getattr(self, item.name)

    @classmethod
    def names(cls) -> list[str]:
        return [item.name for item in fields(cls)]


def compute_metrics(
    flows: pl.DataFrame,
    availability: pl.DataFrame,
    code_index: Mapping[str, CodeInfo],
    params: MetricParams,
) -> MetricTables:
    years = params.years
    flows = flows.filter(pl.col("year").is_in(years))
    keys = series_keys(code_index)
    tagged = tag_series(flows)
    reporting = reporting_status(
        availability, years, params.reporter_code, params.provisional_reporter_share
    )
    dates = data_dates(availability, flows, years, params.reporter_code)
    breaks = hs_break_years(availability, params.reporter_code)
    market = market_by_year(tagged, keys, years, reporting)
    shares = origin_shares(tagged)
    uv = unit_values(tagged, keys, params.min_origin_share_for_prices)
    gaps = mirror_gaps(tagged, keys, availability, reporting, params.quality.mirror_gap_flag)
    longest = max(params.windows)
    window = [y for y in years if y >= params.base_year - longest]
    return MetricTables(
        series=describe_series(keys, flows),
        reporting=reporting.join(dates, on="year", how="left"),
        market_by_year=market,
        growth=growth(market, params.base_year, params.windows, breaks),
        origin_shares=shares,
        share_changes=share_changes(
            shares, keys, params.base_year, params.windows, params.top_origins, breaks
        ),
        concentration=concentration(shares),
        unit_values=uv,
        unit_value_summary=unit_value_summary(
            uv, reporting, params.min_origins_for_prices, params.quality.min_quantity_coverage
        ),
        mirror_gaps=gaps,
        data_quality=data_quality(market, tagged, gaps, keys, window, params.quality),
    )


def latest_reported_year(flows: pl.DataFrame) -> int:
    """The latest year with Egypt-reported rows: the base year when ``years.end`` is latest."""
    latest = flows.filter(pl.col("view") == "reported").get_column("year").max()
    if not isinstance(latest, int):
        raise ValueError("no Egypt-reported rows: run `radar fetch` first")
    return latest
