"""Report: chart builders on hand-made tables, wording rules, and `radar run` end to end."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import polars as pl
import pytest
from typer.testing import CliRunner

from conftest import FakeComtrade
from test_cli_fetch import workspace  # noqa: F401 - pytest fixture
from trade_radar import cli
from trade_radar.metrics import data_dates, describe_series
from trade_radar.rank import money
from trade_radar.report import build, charts
from trade_radar.report.build import (
    ReportError,
    ReportTables,
    mirror_year,
    plain_flag,
    plain_sentence,
)

runner = CliRunner()


# --- charts --------------------------------------------------------------------------------------


def _market(values: dict[int, float | None]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "year": list(values),
            "value_usd": list(values.values()),
            "kg": [None if v is None else v / 4 for v in values.values()],
            "kg_estimated": [True] * len(values),
        },
        schema={
            "year": pl.Int64,
            "value_usd": pl.Float64,
            "kg": pl.Float64,
            "kg_estimated": pl.Boolean,
        },
    )


def test_trend_chart_leaves_a_missing_year_empty_and_labels_it() -> None:
    fig = charts.trend_chart(_market({2021: 100.0, 2022: None, 2023: 140.0}))
    value, weight = fig.data
    assert list(value.y) == [100.0, None, 140.0]  # no zero, no interpolation
    assert list(weight.y) == [0.025, None, 0.035]  # tonnes
    labels = [a.text for a in fig.layout.annotations]
    assert labels.count("no data") == 2  # one per panel
    assert "Weight, tonnes (UNSD estimate)" in labels


def test_trend_chart_marks_the_hs_change_only_when_asked() -> None:
    market = _market({2021: 100.0, 2022: 110.0})
    assert not fig_shapes(charts.trend_chart(market, 2022, None))
    marked = charts.trend_chart(market, 2022, "HS2022: minor change")
    assert {s.x0 for s in marked.layout.shapes} == {2021.5}
    assert "HS2022: minor change" in [a.text for a in marked.layout.annotations]


def fig_shapes(fig: Any) -> list[Any]:
    return list(fig.layout.shapes)


def _shares(rows: list[tuple[int, str, float]]) -> pl.DataFrame:
    frame = pl.DataFrame(
        rows,
        schema={"year": pl.Int64, "origin_name": pl.String, "value_usd": pl.Float64},
        orient="row",
    )
    return frame.with_columns(
        (pl.col("value_usd") / pl.col("value_usd").sum().over("year")).alias("share")
    )


def test_share_chart_names_the_largest_origins_and_folds_the_rest() -> None:
    shares = _shares(
        [
            (2022, "China", 50.0),
            (2022, "Italy", 30.0),
            (2022, "Spain", 20.0),
            (2024, "China", 40.0),
            (2024, "Spain", 35.0),
            (2024, "Italy", 25.0),
        ]
    )
    fig = charts.share_chart(shares, 2024, 2)
    names = [trace.name for trace in fig.data]
    assert names == ["China", "Spain", charts.OTHER_ORIGINS]  # picked by 2024, not 2022
    assert list(fig.data[0].x) == [2022, 2024]  # 2023 has no data: no column at all
    totals = [sum(trace.y[i] for trace in fig.data) for i in range(2)]
    assert totals == pytest.approx([100.0, 100.0])
    assert list(fig.data[2].y) == pytest.approx([30.0, 25.0])  # Italy folded into Other
    assert fig.data[0].marker.color == charts.PALETTE[0]


def test_share_chart_has_no_other_bar_when_every_origin_is_named() -> None:
    fig = charts.share_chart(_shares([(2024, "China", 60.0), (2024, "Spain", 40.0)]), 2024, 6)
    assert [trace.name for trace in fig.data] == ["China", "Spain"]


def _price_tables() -> tuple[pl.DataFrame, pl.DataFrame]:
    summary = pl.DataFrame(
        {
            "series": ["090111", "090111", "090121"],
            "year": [2023, 2024, 2024],
            "hs_level": [6, 6, 6],
            "reliable": [True, False, False],
            "provisional": [False, True, True],
            "median_uv": [5.0, 5.5, 9.0],
            "p25_uv": [4.0, 4.5, 8.0],
            "p75_uv": [6.0, 6.5, 10.0],
        }
    )
    unit_values = pl.DataFrame(
        {
            "series": ["090111"] * 4,
            "year": [2023, 2023, 2023, 2024],
            "origin_name": ["Brazil", "India", "Tiny", "Brazil"],
            "unit_value": [6.0, 4.0, 50.0, 6.5],
            "value_usd": [900.0, 600.0, 1.0, 950.0],
            "kg": [150.0, 150.0, 0.02, 146.0],
            "value_share": [0.6, 0.4, 0.0007, 1.0],
            "in_price_summary": [True, True, False, True],
        }
    )
    return unit_values, summary


def test_price_panels_use_the_latest_reliable_year_and_counted_origins_only() -> None:
    unit_values, summary = _price_tables()
    panels = charts.price_panels(unit_values, summary, max_origins=10)
    assert [p["code"] for p in panels] == ["090111"]  # 090121 has no reliable year
    assert panels[0]["summary"]["year"] == 2023  # 2024 is not reliable
    assert [p["origin_name"] for p in panels[0]["points"]] == ["India", "Brazil"]  # cheapest first
    fig = charts.price_chart(panels, {"090111": "Coffee; not roasted"})
    assert "median $5.00/kg" in fig.layout.annotations[0].text
    assert fig.layout.shapes[0].x0 == 4.0  # the band starts at the 25th percentile


def test_score_chart_stacks_points_in_rank_order() -> None:
    frame = pl.DataFrame(
        {
            "rank": [2, 1],
            "product_line": ["B", "A"],
            "score": [40.0, None],
            **{f"{c}_points": [10.0, None] for c in ("market_size", "growth")},
            **{f"{c}_points": [10.0, None] for c in ("diversification", "price_spread")},
        }
    )
    fig = charts.score_chart(frame)
    assert list(fig.data[0].y) == ["1. A", "2. B"]
    assert list(fig.data[0].x) == [0, 10.0]  # a line without a score draws nothing
    assert list(fig.data[-1].text) == ["-", "40"]


# --- wording and choices -------------------------------------------------------------------------


def test_mirror_year_is_the_latest_complete_year_egypt_reported() -> None:
    reporting = pl.DataFrame(
        {
            "year": [2022, 2023, 2024, 2025],
            "egypt_reported": [True, True, True, False],
            "provisional": [False, False, True, True],
        }
    )
    assert mirror_year(reporting, 2025) == 2023
    assert mirror_year(reporting.with_columns(pl.lit(True).alias("provisional")), 2025) == 2025


def test_plain_flag_translates_known_flags_and_keeps_others() -> None:
    assert plain_flag("partner data differs by more than 25% on 80% ...").startswith("Egypt's")
    assert plain_flag("HS2022 split: no comparison across 2021/2022").startswith("the product")
    assert plain_flag("no Egypt data for 2021") == "no Egypt data for 2021"


def _tables_for_sentence(growth: dict[str, Any], hhi: float = 2500.0) -> ReportTables:
    line = {"series_level": "line", "series": "Cocoa"}
    empty = pl.DataFrame()
    return ReportTables(
        opportunity=empty,
        series=empty,
        reporting=empty,
        market_by_year=empty,
        growth=pl.DataFrame([{**line, **growth}]),
        origin_shares=empty,
        share_changes=empty,
        concentration=pl.DataFrame(
            [
                {
                    **line,
                    "year": 2025,
                    "hhi": hhi,
                    "top_origin_name": "Malaysia",
                    "top_origin_share": 0.4,
                }
            ]
        ),
        unit_values=empty,
        unit_value_summary=empty,
        mirror_gaps=empty,
        data_quality=empty,
    )


_OP = {
    "product_line": "Cocoa",
    "diversification_driver": "low concentration",
    "top_gainer": None,
    "price_spread": 1.5,
    "data_quality": "fair",
    "data_quality_flags": ["reliable kg for only 56% of partner-reported value"],
}


def test_plain_sentence_says_when_growth_is_price_not_volume() -> None:
    t = _tables_for_sentence({"value_t": 290.7e6, "cagr_5y": 0.254, "kg_cagr_5y": -0.025})
    text = plain_sentence(_OP, t, 2025, [3, 5])
    assert text.startswith("Egypt imported $290.7M in 2025.")
    assert "volume fell 2.5% a year, so the growth is mostly higher prices" in text
    assert "concentrated in few countries" in text
    assert "about 1.5 times" in text
    assert "Data quality is fair: few suppliers report real weights" in text


def test_plain_sentence_does_not_invent_missing_growth() -> None:
    t = _tables_for_sentence(
        {"value_t": 5e6, "cagr_5y": None, "kg_cagr_5y": None, "growth_status_5y": "hs_break"},
        hhi=800,
    )
    text = plain_sentence(_OP, t, 2025, [3, 5])
    assert "There is no 5-year growth figure: HS2022 split the codes" in text
    assert "spread across many countries" in text


# --- metric additions used by the report ------------------------------------------------------


def test_data_dates_and_descriptions() -> None:
    availability = pl.DataFrame(
        {
            "period": [2021, 2022, 2022],
            "reporter_code": [818, 818, 156],
            "classification_code": ["H4", "H6", "H6"],
            "last_released": [datetime(2023, 1, 5), datetime(2024, 4, 24), datetime(2024, 1, 1)],
        }
    )
    flows = pl.DataFrame(
        {
            "year": [2021, 2022, 2022],
            "hs_code": ["870830", "870830", "870830"],
            "hs_description": ["Brakes (HS2012 text)", "Brakes (HS2022 text)", None],
            "fetched_at": [
                datetime(2026, 12, 7, 1, tzinfo=UTC),
                datetime(2026, 12, 7, 2, tzinfo=UTC),
                datetime(2026, 12, 7, 3, tzinfo=UTC),
            ],
        }
    )
    dates = data_dates(availability, flows, [2021, 2022, 2023], 818)
    assert dates.get_column("egypt_hs_version").to_list() == ["H4", "H6", None]
    assert dates.get_column("hs_break").to_list() == [False, True, False]
    assert dates.get_column("egypt_released")[1] == datetime(2024, 4, 24)
    assert dates.get_column("fetched_at")[1] == datetime(2026, 12, 7, 3, tzinfo=UTC)
    assert dates.get_column("fetched_at")[2] is None  # not fetched: stays missing
    keys = pl.DataFrame(
        {"series_level": ["code", "line"], "series": ["870830", "Brakes"], "headline": [True, True]}
    )
    described = describe_series(keys, flows)
    assert described.get_column("description").to_list() == ["Brakes (HS2022 text)", None]


# --- end to end ----------------------------------------------------------------------------------


def _fake_comtrade(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeComtrade()
    monkeypatch.setattr(
        cli, "build_http_client", lambda settings: httpx.Client(transport=httpx.MockTransport(fake))
    )


def _invoke(*args: str) -> tuple[int, str]:
    result = runner.invoke(cli.app, list(args), env={"COLUMNS": "200"})
    return result.exit_code, result.output


def test_run_builds_a_report_whose_numbers_come_from_the_tables(
    workspace: Path,  # noqa: F811 - pytest fixture
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_comtrade(monkeypatch)
    code, output = _invoke("run", "--config-dir", str(workspace), "--no-png")
    assert code == 0, output
    assert "Report: outputs/report.html" in output
    html = Path("outputs/report.html").read_text(encoding="utf-8")
    summary = Path("outputs/summary.md").read_text(encoding="utf-8")
    assert not Path("outputs/charts").exists()  # --no-png

    growth = pl.read_parquet("outputs/tables/growth.parquet").filter(
        pl.col("series_level") == "line"
    )
    for row in growth.iter_rows(named=True):
        name, imported = row["series"], money(row["value_t"])
        assert f"**{name}**" in summary
        assert f"Egypt imported {imported} in {row['base_year']}" in summary
        assert f">{imported}<" in html  # the fact tile in the line's section
    library_end = html.index("</script>")  # the inlined plotly.js library comes first
    for text in (summary, html[library_end:]):
        assert "It does not say what to import." in text
        assert not re.search(r"\b(None|nan|NaN|inf)\b", text)
    assert html.count("Data: <code>outputs/tables/") >= 2 * growth.height
    assert "<script src=" not in html  # self-contained: plotly.js is inlined
    for table in ReportTables.names():
        assert f"<code>{table}.parquet</code>" in html


def test_report_needs_the_tables_first(workspace: Path) -> None:  # noqa: F811
    code, output = _invoke("report", "--config-dir", str(workspace), "--no-png")
    assert code == 2
    assert "Run `radar metrics`" in output


def test_report_refuses_tables_from_before_phase_3(tmp_path: Path) -> None:
    for name in ReportTables.names():
        pl.DataFrame({"series": ["x"]}).write_parquet(tmp_path / f"{name}.parquet")
    with pytest.raises(ReportError, match="predate this version"):
        ReportTables.load(tmp_path)


def test_png_failure_does_not_lose_the_report(
    workspace: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_comtrade(monkeypatch)
    assert _invoke("run", "--config-dir", str(workspace), "--no-png")[0] == 0

    def no_chrome(*args: object, **kwargs: object) -> None:
        raise RuntimeError("Chrome not found")

    monkeypatch.setattr(build.pio, "write_images", no_chrome)
    code, output = _invoke("report", "--config-dir", str(workspace))
    assert code == 0, output
    assert "PNG charts were not saved" in output
    assert "Chrome not found" in output
    assert Path("outputs/report.html").exists()
