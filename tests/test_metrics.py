"""Metrics on small hand-computed examples (the worked examples in docs/METHOD.md)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import polars as pl
import pytest

from conftest import fixture_json
from trade_radar.fetch import availability_frame
from trade_radar.hs import CodeInfo, build_code_index, load_correlation
from trade_radar.metrics import (
    MetricParams,
    QualityRules,
    cagr,
    compute_metrics,
    concentration,
    crosses_break,
    data_quality,
    growth,
    hs_break_years,
    market_by_year,
    mirror_gaps,
    origin_shares,
    reporting_status,
    series_keys,
    share_changes,
    tag_series,
    unit_value_summary,
    unit_values,
    weighted_quantile,
)
from trade_radar.normalize import View, normalize_comtrade
from trade_radar.schemas import TRADE_FLOWS_DTYPES
from trade_radar.sources.comtrade import parse_availability, parse_trade, records_to_frame

YEARS = [2020, 2021, 2022, 2023, 2024, 2025]
RULES = QualityRules(
    weights={"years": 1.0, "quantity": 1.0, "mirror": 1.0},
    good_from=75,
    fair_from=50,
    mirror_gap_flag=0.25,
    min_quantity_coverage=0.80,
)


def _info(code: str, line: str = "Moassel", continuity: str = "continuous") -> CodeInfo:
    return CodeInfo(code, code, line, continuity, continuity)  # type: ignore[arg-type]


INDEX = {"240311": _info("240311")}


def row(
    *,
    year: int = 2025,
    view: str = "reported",
    origin: tuple[int, str] = (400, "JOR"),
    value: float = 100.0,
    kg: float | None = 10.0,
    estimated: bool = False,
    hs: str = "240311",
    watch: str | None = None,
    line: str = "Moassel",
) -> dict[str, Any]:
    """One TRADE_FLOWS row. The origin is the partner (reported) or the reporter (mirror)."""
    code, iso3 = origin
    mirror = view == "mirror"
    return {
        "source": "comtrade",
        "view": view,
        "year": year,
        "reporter_code": code if mirror else 818,
        "reporter_iso3": iso3 if mirror else "EGY",
        "partner_code": 818 if mirror else code,
        "partner_iso3": "EGY" if mirror else iso3,
        "flow": "X" if mirror else "M",
        "origin_code": code,
        "origin_iso3": iso3,
        "origin_name": iso3,
        "is_world": code == 0,
        "hs_code": hs,
        "hs_level": len(hs),
        "hs_version": "H6",
        "hs_description": "",
        "watchlist_code": watch or hs,
        "product_line": line,
        "code_continuity": "continuous",
        "watchlist_code_continuity": "continuous",
        "value_usd": value,
        "value_basis": "FOB" if mirror else "CIF",
        "net_weight_kg": kg,
        "kg": kg,
        "kg_source": None if kg is None else "net_weight",
        "kg_estimated": None if kg is None else estimated,
        "qty": None,
        "qty_unit": None,
        "qty_estimated": None,
        "is_reported": True,
        "is_aggregate": False,
        "fetched_at": datetime(2026, 12, 7, tzinfo=UTC),
        "endpoint": "data",
    }


def frame(rows: list[dict[str, Any]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=pl.Schema(TRADE_FLOWS_DTYPES))


def availability(pairs: list[tuple[int, int]], version: str = "H6") -> pl.DataFrame:
    payload = {
        "data": [
            {
                "period": year,
                "reporterCode": code,
                "classificationCode": version,
                "totalRecords": 1,
                "firstReleased": "2025-01-01T00:00:00",
                "lastReleased": "2025-01-01T00:00:00",
            }
            for year, code in pairs
        ]
    }
    return availability_frame(parse_availability(payload), datetime(2026, 12, 7, tzinfo=UTC))


def everyone_reported(*codes: int) -> pl.DataFrame:
    return availability([(y, c) for y in YEARS for c in (818, *codes)])


REPORTING = reporting_status(everyone_reported(), YEARS, 818, 0.95)


# --- scalar helpers ---------------------------------------------------------------------------


def test_cagr_worked_example() -> None:
    assert cagr(100, 161.051, 5) == pytest.approx(0.10)
    assert cagr(100, 50, 1) == pytest.approx(-0.5)
    assert cagr(None, 100, 3) is None
    assert cagr(0, 100, 3) is None  # growth from nothing is undefined
    assert cagr(100, None, 3) is None


def test_crosses_break() -> None:
    assert crosses_break(2020, 2025, [2022])
    assert crosses_break(2021, 2022, [2022])
    assert not crosses_break(2022, 2025, [2022])  # starts in the new version
    assert not crosses_break(2015, 2021, [2022])


def test_weighted_quantile_worked_example() -> None:
    prices, kg = [8.0, 2.0, 3.0], [100.0, 600.0, 300.0]  # any order
    assert weighted_quantile(prices, kg, 0.25) == 2.0
    assert weighted_quantile(prices, kg, 0.50) == 2.0
    assert weighted_quantile(prices, kg, 0.60) == 2.0  # cumulative share exactly 0.6
    assert weighted_quantile(prices, kg, 0.61) == 3.0
    assert weighted_quantile(prices, kg, 0.75) == 3.0
    assert weighted_quantile(prices, kg, 1.0) == 8.0
    with pytest.raises(ValueError, match="non-empty"):
        weighted_quantile([], [], 0.5)


# --- reporting years --------------------------------------------------------------------------


def test_reporting_status_marks_thin_years_provisional() -> None:
    counts = {2020: 10, 2021: 10, 2022: 10, 2023: 10, 2024: 9, 2025: 6}
    pairs = [(y, 1000 + i) for y, n in counts.items() for i in range(n)] + [(2025, 818)]
    status = reporting_status(availability(pairs), YEARS, 818, 0.95)
    # median 10 -> provisional below 9.5 reporters
    assert status.filter(pl.col("provisional")).get_column("year").to_list() == [2024, 2025]
    assert status.filter(pl.col("egypt_reported")).get_column("year").to_list() == [2025]


def test_hs_break_years_from_egypts_classification() -> None:
    old = availability([(2020, 818), (2021, 818)], version="H4")
    new = availability([(2022, 818), (2023, 818)], version="H6")
    assert hs_break_years(pl.concat([old, new]), 818) == (2022,)


# --- market and growth ------------------------------------------------------------------------


def test_line_value_is_missing_when_one_code_is_missing() -> None:
    index = {"040210": _info("040210", "Milk"), "040221": _info("040221", "Milk")}
    world = (0, "W00")
    flows = frame(
        [
            row(year=2024, origin=world, hs="040210", value=100, line="Milk"),
            row(year=2025, origin=world, hs="040210", value=120, line="Milk"),
            row(year=2025, origin=world, hs="040221", value=30, line="Milk", kg=None),
        ]
    )
    market = market_by_year(tag_series(flows), series_keys(index), [2024, 2025], REPORTING)
    line = market.filter(pl.col("series_level") == "line").sort("year")
    assert line.get_column("value_usd").to_list() == [None, 150.0]  # 2024: 040221 missing
    assert line.get_column("codes_reported").to_list() == [1, 2]
    assert line.get_column("kg").to_list() == [None, None]  # 040221 has no kg in 2025
    code = market.filter(pl.col("series") == "040210").sort("year")
    assert code.get_column("value_usd").to_list() == [100.0, 120.0]


def test_growth_windows_missing_years_and_hs_breaks() -> None:
    index = {
        "111111": _info("111111", "Split", "break"),
        "222222": _info("222222", "Minor", "minor_break"),
        "333333": _info("333333", "Gap"),
    }
    world = (0, "W00")
    rows = []
    for code, line in [("111111", "Split"), ("222222", "Minor")]:
        rows += [
            row(year=2020, origin=world, hs=code, line=line, value=100),
            row(year=2022, origin=world, hs=code, line=line, value=120),
            row(year=2025, origin=world, hs=code, line=line, value=161.051),
        ]
    rows += [row(year=2025, origin=world, hs="333333", line="Gap", value=50)]  # 2020, 2022 missing
    market = market_by_year(tag_series(frame(rows)), series_keys(index), YEARS, REPORTING)
    table = growth(market, 2025, [3, 5], [2022]).filter(pl.col("series_level") == "code")
    by_code = {r["series"]: r for r in table.iter_rows(named=True)}

    split = by_code["111111"]
    assert (split["cagr_5y"], split["growth_status_5y"]) == (None, "hs_break")
    assert split["growth_status_3y"] == "ok"  # 2022-2025 is all HS2022
    assert split["cagr_3y"] == pytest.approx((161.051 / 120) ** (1 / 3) - 1)

    minor = by_code["222222"]
    assert minor["growth_status_5y"] == "minor_break"
    assert minor["cagr_5y"] == pytest.approx(0.10)
    assert minor["kg_cagr_5y"] == pytest.approx(0.0)  # 10 kg in both years

    gap = by_code["333333"]
    assert (gap["cagr_5y"], gap["growth_status_5y"]) == (None, "missing")


# --- suppliers --------------------------------------------------------------------------------


def _supplier_rows() -> list[dict[str, Any]]:
    a, b, c, d, nes = (1, "AAA"), (2, "BBB"), (3, "CCC"), (4, "DDD"), (568, "E19")
    return [
        row(year=2022, origin=a, value=60),
        row(year=2022, origin=b, value=20),
        row(year=2022, origin=d, value=20),
        row(year=2025, origin=a, value=50),
        row(year=2025, origin=b, value=35),
        row(year=2025, origin=c, value=15),
        row(year=2025, origin=nes, value=25),  # unallocated: in totals, never ranked
    ]


def test_share_changes_worked_example() -> None:
    shares = origin_shares(tag_series(frame(_supplier_rows())))
    table = share_changes(shares, series_keys(INDEX), 2025, [3, 5], 2, [2022])
    code = {
        r["origin_iso3"]: r
        for r in table.filter(pl.col("series") == "240311").iter_rows(named=True)
    }
    assert set(code) == {"AAA", "BBB", "CCC", "DDD"}  # E19 is not a country
    assert code["BBB"]["share_t"] == pytest.approx(35 / 125)
    assert code["BBB"]["share_t3"] == pytest.approx(0.20)
    assert code["BBB"]["change_pp_3y"] == pytest.approx(100 * (35 / 125 - 0.20))
    assert code["CCC"]["share_t3"] == 0.0  # no row in 2022, while the code had imports
    assert code["CCC"]["new_since_3y"] is True
    assert code["DDD"]["share_t"] == 0.0
    assert code["DDD"]["change_pp_3y"] == pytest.approx(-20.0)
    assert code["DDD"]["rank_t"] is None  # dropped out
    assert code["BBB"]["share_t5"] is None  # no imports at all in 2020: missing, not 0
    assert code["BBB"]["change_pp_5y"] is None
    assert [code[k]["rank_t"] for k in ("AAA", "BBB", "CCC")] == [1, 2, 3]
    assert [code[k]["top"] for k in ("AAA", "BBB", "CCC")] == [True, True, False]


def test_share_change_is_not_computed_across_an_hs_split() -> None:
    index = {"111111": _info("111111", "Split", "break")}
    rows = [row(year=y, hs="111111", line="Split", value=v) for y, v in [(2020, 10), (2025, 10)]]
    shares = origin_shares(tag_series(frame(rows)))
    table = share_changes(shares, series_keys(index), 2025, [5], 10, [2022])
    assert table.filter(pl.col("series_level") == "code").get_column("change_pp_5y").to_list() == [
        None
    ]


def test_hhi_worked_example_ignores_unallocated_areas() -> None:
    rows = [
        row(origin=(1, "AAA"), value=50),
        row(origin=(2, "BBB"), value=30),
        row(origin=(3, "CCC"), value=20),
        row(origin=(568, "E19"), value=25),
    ]
    result = concentration(origin_shares(tag_series(frame(rows)))).row(0, named=True)
    assert result["hhi"] == pytest.approx(3800)
    assert result["effective_suppliers"] == pytest.approx(10_000 / 3800)
    assert result["unallocated_share"] == pytest.approx(0.2)
    assert (result["top_origin_iso3"], result["top_origin_share"]) == ("AAA", pytest.approx(0.5))


def test_single_origin_is_fully_concentrated() -> None:
    result = concentration(origin_shares(tag_series(frame([row()])))).row(0, named=True)
    assert (result["hhi"], result["effective_suppliers"]) == (pytest.approx(10_000), 1.0)


# --- prices -----------------------------------------------------------------------------------


def _price_rows() -> list[dict[str, Any]]:
    mirror = {"view": "mirror", "year": 2025}
    return [
        row(**mirror, origin=(1, "AAA"), value=1200, kg=600),  # $2/kg
        row(**mirror, origin=(2, "BBB"), value=900, kg=300),  # $3/kg
        row(**mirror, origin=(3, "CCC"), value=800, kg=100),  # $8/kg
        row(**mirror, origin=(4, "DDD"), value=100, kg=None),  # zero/missing weight
        row(**mirror, origin=(5, "EEE"), value=100, kg=1, estimated=True),  # $100/kg, estimated
    ]


def test_unit_value_status() -> None:
    uv = unit_values(tag_series(frame(_price_rows())), series_keys(INDEX), 0.01)
    by_origin = {r["origin_iso3"]: r for r in uv.iter_rows(named=True)}
    assert by_origin["AAA"]["unit_value"] == 2.0
    assert by_origin["AAA"]["status"] == "ok"
    assert (by_origin["DDD"]["unit_value"], by_origin["DDD"]["status"]) == (None, "no_kg")
    assert by_origin["EEE"]["status"] == "estimated_kg"
    assert by_origin["EEE"]["reliable"] is False


def test_unit_value_summary_worked_example() -> None:
    uv = unit_values(tag_series(frame(_price_rows())), series_keys(INDEX), 0.01)
    summary = unit_value_summary(uv, REPORTING, 3, 0.80).row(0, named=True)
    assert (summary["n_origins"], summary["n_reliable"], summary["n_counted"]) == (5, 3, 3)
    # across origins, each once: quartiles of 2, 3, 8 by linear interpolation
    assert (summary["p25_uv"], summary["p75_uv"]) == (2.5, 5.5)
    assert summary["price_spread"] == pytest.approx(2.2)
    # where the volume is bought: kg-weighted quartiles
    assert (summary["kg_p25_uv"], summary["kg_p50_uv"], summary["kg_p75_uv"]) == (2.0, 2.0, 3.0)
    assert (summary["median_uv"], summary["min_uv"], summary["max_uv"]) == (3.0, 2.0, 8.0)
    assert (summary["min_origin"], summary["max_origin"]) == ("AAA", "CCC")
    assert summary["reliable_value_share"] == pytest.approx(2900 / 3100)
    assert summary["reliable"] is True


def test_small_shippers_do_not_count_for_prices() -> None:
    rows = [*_price_rows()[:3], row(view="mirror", origin=(9, "SMP"), value=20, kg=0.1)]  # $200/kg
    uv = unit_values(tag_series(frame(rows)), series_keys(INDEX), 0.01)
    sample = uv.filter(pl.col("origin_iso3") == "SMP").row(0, named=True)
    assert sample["value_share"] == pytest.approx(20 / 2920)
    assert (sample["reliable"], sample["in_price_summary"]) == (True, False)
    summary = unit_value_summary(uv, REPORTING, 3, 0.80).row(0, named=True)
    assert (summary["n_reliable"], summary["n_counted"], summary["max_uv"]) == (4, 3, 8.0)


def test_price_summary_needs_enough_origins_and_coverage() -> None:
    one = unit_values(tag_series(frame(_price_rows()[:1])), series_keys(INDEX), 0.01)
    single = unit_value_summary(one, REPORTING, 3, 0.80).row(0, named=True)
    assert (single["n_counted"], single["price_spread"], single["reliable"]) == (1, 1.0, False)
    rows = [*_price_rows()[:3], row(view="mirror", origin=(4, "DDD"), value=5000, kg=None)]
    thin = unit_value_summary(
        unit_values(tag_series(frame(rows)), series_keys(INDEX), 0.01), REPORTING, 3, 0.80
    ).row(0, named=True)
    assert thin["reliable_value_share"] == pytest.approx(2900 / 7900)
    assert thin["reliable"] is False


# --- mirror gaps ------------------------------------------------------------------------------


def test_mirror_gap_statuses() -> None:
    jor, tur, are, vnm, pol = (400, "JOR"), (792, "TUR"), (784, "ARE"), (704, "VNM"), (616, "POL")
    rows = [
        row(origin=jor, value=120),
        row(view="mirror", origin=jor, value=100),
        row(origin=tur, value=50),
        row(view="mirror", origin=tur, value=100),
        row(origin=are, value=80),  # ARE reported 2025 but shows no exports to Egypt
        row(origin=vnm, value=30),  # VNM did not report to Comtrade in 2025
        row(view="mirror", origin=pol, value=40),  # Egypt recorded nothing from POL
        row(origin=(568, "E19"), value=99),  # not a country: no mirror check
    ]
    avail = availability([(2025, c) for c in (818, 400, 792, 784, 616)])
    reporting = reporting_status(avail, [2025], 818, 0.95)
    gaps = mirror_gaps(tag_series(frame(rows)), series_keys(INDEX), avail, reporting, 0.25)
    code = {
        r["origin_iso3"]: r
        for r in gaps.filter(pl.col("series_level") == "code").iter_rows(named=True)
    }
    assert set(code) == {"JOR", "TUR", "ARE", "VNM", "POL"}
    assert (code["JOR"]["gap"], code["JOR"]["flagged"]) == (pytest.approx(20 / 120), False)
    assert (code["TUR"]["gap"], code["TUR"]["flagged"]) == (pytest.approx(-0.5), True)
    assert (code["ARE"]["status"], code["ARE"]["mirror_usd"], code["ARE"]["gap"]) == (
        "egypt_only",
        0.0,
        1.0,
    )
    assert (code["POL"]["status"], code["POL"]["reported_usd"], code["POL"]["gap"]) == (
        "partner_only",
        0.0,
        -1.0,
    )
    vnm_row = code["VNM"]
    assert (vnm_row["status"], vnm_row["mirror_usd"], vnm_row["gap"], vnm_row["flagged"]) == (
        "partner_not_reporting",
        None,
        None,
        False,
    )


# --- data quality -----------------------------------------------------------------------------


def _quality_inputs(missing_year: int | None = None) -> dict[str, pl.DataFrame]:
    world = (0, "W00")
    rows = [row(year=y, origin=world) for y in YEARS if y != missing_year]
    rows += [
        row(view="mirror", year=2025, origin=(1, "AAA"), value=900, kg=100),
        row(view="mirror", year=2025, origin=(2, "BBB"), value=100, kg=10, estimated=True),
    ]
    tagged = tag_series(frame(rows))
    keys = series_keys(INDEX)
    market = market_by_year(tagged, keys, YEARS, REPORTING)
    gaps = pl.DataFrame(
        {
            "series_level": ["code", "code", "code"],
            "series": ["240311"] * 3,
            "year": [2025] * 3,
            "reported_usd": [60.0, 10.0, 25.0],
            "mirror_usd": [55.0, 40.0, None],
            "flagged": [False, True, False],
            "status": ["both", "both", "partner_not_reporting"],
        }
    )
    return {"market": market, "tagged": tagged, "gaps": gaps, "keys": keys}


def test_data_quality_worked_example() -> None:
    table = data_quality(**_quality_inputs(), window=YEARS, rules=RULES)
    result = table.filter(pl.col("series_level") == "code").row(0, named=True)
    assert (result["years"], result["quantity"], result["mirror"]) == (1.0, 0.9, 0.6)
    assert result["score"] == pytest.approx(100 * 2.5 / 3)
    assert result["grade"] == "good"
    assert result["mirror_checked_share"] == pytest.approx(70 / 95)
    assert result["mirror_total_gap"] == pytest.approx((70 - 95) / 95)
    assert result["flags"] == [
        "partner data differs by more than 25% on 40% of checked trade by origin "
        "(totals differ by 26%)"
    ]


def test_data_quality_flags_a_missing_year() -> None:
    table = data_quality(**_quality_inputs(missing_year=2021), window=YEARS, rules=RULES)
    result = table.filter(pl.col("series_level") == "code").row(0, named=True)
    assert result["years"] == pytest.approx(5 / 6)
    assert result["missing_years"] == [2021]
    assert result["flags"][0] == "no Egypt data for 2021"


# --- everything, on the recorded API fixtures -------------------------------------------------


def test_compute_metrics_on_recorded_moassel_fixtures() -> None:
    index = build_code_index([("Moassel", ["240311"])], load_correlation())
    frames = []
    for view, name in [(View.REPORTED, "reported"), (View.MIRROR, "mirror")]:
        records = [
            record
            for year in (2023, 2024)
            for record in fixture_json(f"comtrade/trade_{name}_240311_{year}.json")["data"]
        ]
        raw = records_to_frame(parse_trade({"data": records}, max_records=1000)).with_columns(
            pl.lit(datetime(2026, 12, 7, tzinfo=UTC), dtype=pl.Datetime("us", "UTC")).alias(
                "fetched_at"
            ),
            pl.lit("preview").alias("endpoint"),
        )
        frames.append(normalize_comtrade(raw, view, index))
    flows = pl.concat(frames)
    avail = availability_frame(
        parse_availability(fixture_json("comtrade/getda_annual_all.json")),
        datetime(2026, 12, 7, tzinfo=UTC),
    )
    params = MetricParams(
        base_year=2024,
        first_year=2023,
        reporter_code=818,
        windows=(1,),
        top_origins=10,
        min_origins_for_prices=3,
        min_origin_share_for_prices=0.01,
        provisional_reporter_share=0.95,
        quality=RULES,
    )
    tables = compute_metrics(flows, avail, index, params)
    uae = tables.mirror_gaps.filter(
        (pl.col("series_level") == "code") & (pl.col("origin_iso3") == "ARE")
    ).sort("year")
    # The UAE reported to Comtrade for 2023 but shows no moassel exports to Egypt; not for 2024.
    assert uae.get_column("status").to_list() == ["egypt_only", "partner_not_reporting"]
    market = tables.market_by_year.filter(pl.col("series_level") == "code").sort("year")
    assert market.get_column("kg").to_list()[1] is None  # Egypt's 2024 moassel rows lack weights
    assert tables.growth.get_column("cagr_1y").null_count() == 0
    assert set(dict(tables.items())) == set(type(tables).names())
