"""Opportunity score on hand-computed examples (docs/METHOD.md, "Opportunity score")."""

from __future__ import annotations

import polars as pl
import pytest

from trade_radar.rank import (
    RankInputs,
    line_price_spread,
    money,
    opportunity_table,
    percentile_ranks,
    weighted_total,
)

WEIGHTS = {"market_size": 0.3, "growth": 0.3, "diversification": 0.2, "price_spread": 0.2}


def test_percentile_ranks_with_ties_and_gaps() -> None:
    assert percentile_ranks([10, 20, 20, 40]) == [0.0, 0.5, 0.5, 1.0]
    assert percentile_ranks([3.0, None, 1.0]) == [1.0, None, 0.0]
    assert percentile_ranks([7.0]) == [0.5]
    assert percentile_ranks([None, float("nan")]) == [None, None]


def test_weighted_total_worked_example() -> None:
    components = {"market_size": 1.0, "growth": 0.5, "diversification": 0.75, "price_spread": None}
    assert weighted_total(components, WEIGHTS) == pytest.approx(75.0)
    assert weighted_total(dict.fromkeys(WEIGHTS), WEIGHTS) is None


def test_line_price_spread_is_value_weighted_over_reliable_codes() -> None:
    summary = pl.DataFrame(
        {
            "series_level": ["code"] * 4,
            "series": ["111111", "222222", "333333", "1111"],
            "product_line": ["A"] * 4,
            "hs_level": [6, 6, 6, 4],
            "year": [2025] * 4,
            "reliable": [True, True, False, True],
            "price_spread": [2.0, 4.0, 9.0, 50.0],
            "partner_value_usd": [300.0, 100.0, 100.0, 999.0],
        }
    )
    result = line_price_spread(summary, 2025).row(0, named=True)
    assert result["price_spread"] == pytest.approx((2.0 * 300 + 4.0 * 100) / 400)
    assert result["price_coverage"] == pytest.approx(400 / 500)  # the 4-digit row is ignored
    assert (result["price_codes_reliable"], result["price_codes"]) == (2, 3)


def _inputs() -> RankInputs:
    lines = ["A", "B", "C"]
    line = {"series_level": ["line"] * 3, "series": lines}
    return RankInputs(
        growth=pl.DataFrame(
            {**line, "value_t": [100e6, 50e6, 200e6], "cagr_5y": [0.10, 0.05, 0.20],
             "growth_status_5y": ["ok"] * 3, "kg_cagr_5y": [0.02, None, 0.01]}
        ),
        concentration=pl.DataFrame(
            {**line, "year": [2025] * 3, "hhi": [1000.0, 3000.0, 500.0],
             "effective_suppliers": [10.0, 3.3, 20.0]}
        ),
        share_changes=pl.DataFrame(
            {"series_level": ["line"] * 4, "series": [*lines, "C"],
             "origin_name": ["Brazil", "Viet Nam", "Peru", "Incumbent"],
             "share_t3": [0.02, 0.0, 0.01, 0.30], "share_t": [0.07, 0.20, 0.02, 0.90],
             "change_pp_3y": [5.0, 20.0, 1.0, 60.0]}
        ),
        unit_value_summary=pl.DataFrame(
            {"series_level": ["code"] * 3, "series": ["111111", "222222", "333333"],
             "product_line": lines, "hs_level": [6] * 3, "year": [2025] * 3,
             "reliable": [True, False, True], "price_spread": [3.0, 2.0, 4.0],
             "partner_value_usd": [10.0] * 3}
        ),
        data_quality=pl.DataFrame(
            {**line, "score": [90.0, 60.0, 40.0], "grade": ["good", "fair", "poor"],
             "flags": [[], ["partner data differs"], ["no Egypt data for 2021"]]}
        ),
    )  # fmt: skip


def test_opportunity_table_scores_ranks_and_demotes() -> None:
    table = opportunity_table(_inputs(), WEIGHTS, 2025, 5, 3, 0.05, demote_poor=True)
    rows = {r["product_line"]: r for r in table.iter_rows(named=True)}
    # percentiles: size A .5 B 0 C 1; growth same; diversification A .5 B 1 (shift) C 1 (low HHI);
    # price spread A 0, C 1, B missing (its only code is unreliable).
    assert rows["A"]["score"] == pytest.approx(40.0)
    assert rows["B"]["score"] == pytest.approx(25.0)  # 0.2 x 1 / 0.8
    assert rows["C"]["score"] == pytest.approx(100.0)
    assert [r["product_line"] for r in table.iter_rows(named=True)] == ["A", "B", "C"]
    assert rows["C"]["demoted"] is True
    assert rows["B"]["missing_components"] == ["price_spread"]
    assert rows["B"]["diversification_driver"] == "share shift"
    assert rows["C"]["diversification_driver"] == "low concentration"
    # C's incumbent went from 30% to 90%: a takeover, not a rising origin, so Peru counts.
    assert (rows["C"]["top_gainer"], rows["C"]["top_gain_pp"]) == ("Peru", 1.0)
    for r in rows.values():
        points = [r[f"{c}_points"] for c in WEIGHTS if r[f"{c}_points"] is not None]
        assert sum(points) == pytest.approx(r["score"])  # points add up to the total


def test_without_demotion_the_best_score_ranks_first() -> None:
    table = opportunity_table(_inputs(), WEIGHTS, 2025, 5, 3, 0.05, demote_poor=False)
    assert table.get_column("product_line").to_list() == ["C", "A", "B"]


def test_explanations_state_numbers_and_caveats() -> None:
    table = opportunity_table(_inputs(), WEIGHTS, 2025, 5, 3, 0.05, demote_poor=True)
    why = dict(zip(table.get_column("product_line"), table.get_column("why"), strict=True))
    assert why["A"].startswith(
        "Rank 1 of 3: $100.0M of imports in 2025; +10.0% a year in value over 2020-2025 "
        "(volume +2.0%, UNSD estimate)"
    )
    assert "HHI 1,000" in why["A"]
    assert "Data quality good (90/100)." in why["A"]
    assert "Viet Nam rose from 0.0% to 20.0% of imports since 2022" in why["B"]
    assert "no reliable price comparison" in why["B"]
    assert "Scored without price spread." in why["B"]
    assert "Data quality fair (60/100): partner data differs." in why["B"]
    assert why["C"].endswith("Listed after the other lines because its data quality is poor.")


def test_money() -> None:
    assert money(432_970_000) == "$433.0M"
    assert money(1_250_000_000) == "$1.2B"
    assert money(132_726) == "$132.7K"
    assert money(950) == "$950"
    assert money(None) == "missing"
