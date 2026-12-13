"""Build the HTML report and the one-page Markdown summary from the metric tables.

Reads only ``outputs/tables/*.parquet`` (plus the watchlist notes), so every number in the report
traces back to a table there. Nothing here computes a new metric: it selects rows, formats them
and names the table each number comes from. Defined in ``docs/METHOD.md``, section "Report".
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import plotly.io as pio
import polars as pl
from jinja2 import Environment, PackageLoader, StrictUndefined
from markupsafe import Markup
from plotly.offline import get_plotlyjs

from trade_radar.rank import COMPONENT_LABELS, COMPONENTS, DISCLAIMER, component_text, money
from trade_radar.report import charts

TABLE_DESCRIPTIONS: dict[str, str] = {
    "opportunity": "Opportunity score per product line: component scores and points, the raw "
    "metrics behind them, and the reason sentence.",
    "series": "Every series (product line or HS code), its HS description, and whether it is "
    "comparable across Egypt's 2022 HS change.",
    "reporting": "Per year: countries that have reported, whether Egypt has, whether partner data "
    "is provisional, Egypt's HS version and release date, and when it was fetched.",
    "market_by_year": "Egypt's imports per series and year: value (US$), weight (kg), and "
    "partners' reported exports to Egypt.",
    "growth": "Base-year value and weight, and 3- and 5-year growth per year (CAGR).",
    "origin_shares": "Each origin's value and share of Egypt's imports, per series and year.",
    "share_changes": "Top origins' shares in the base year and 3 and 5 years earlier, with the "
    "change in percentage points.",
    "concentration": "HHI, effective number of suppliers and the largest supplier, per series and "
    "year.",
    "unit_values": "Export price per kg by origin, HS code and year, from partners' data, with "
    "a reliability flag.",
    "unit_value_summary": "Per HS code and year: median, quartiles, cheapest and dearest origin "
    "price, and the price spread.",
    "mirror_gaps": "Egypt-recorded imports against partner-reported exports, per origin and year, "
    "with the gap and its status.",
    "data_quality": "Data-quality score per series: years present, weight coverage, mirror "
    "consistency, and the flags behind them.",
}

_GROWTH_STATUS = {
    "missing": "a year is missing",
    "hs_break": "HS2022 split the codes, so the years are not comparable",
    "minor_break": "joined across a minor HS2022 change",
    "ok": "",
}
_MIRROR_STATUS = {
    "both": "",
    "egypt_only": "Egypt records imports; the supplier reports none",
    "partner_only": "Supplier reports exports; Egypt records none",
    "partner_not_reporting": "Supplier has not reported this year yet",
    "egypt_not_reporting": "Egypt has not reported this year",
}
_CONTINUITY = {
    "continuous": "comparable across all years",
    "minor_break": "minor HS2022 change: joined across 2021/2022, flagged",
    "break": "split by HS2022: no comparison across 2021/2022",
}
_BREAK_LABEL = {"break": "HS2022: codes split", "minor_break": "HS2022: minor change"}


class ReportError(Exception):
    """The tables cannot make a report (missing, or from an older version of the tool)."""


@dataclass(frozen=True)
class ReportTables:
    """Every table the report reads: one Parquet file each in outputs/tables/."""

    opportunity: pl.DataFrame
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

    @classmethod
    def names(cls) -> list[str]:
        return [item.name for item in fields(cls)]

    @classmethod
    def load(cls, tables_dir: Path) -> ReportTables:
        missing = [n for n in cls.names() if not (tables_dir / f"{n}.parquet").exists()]
        if missing:
            raise ReportError(
                f"Missing tables in {tables_dir}: {', '.join(missing)}. "
                "Run `radar metrics` and `radar rank`."
            )
        frames = {n: pl.read_parquet(tables_dir / f"{n}.parquet") for n in cls.names()}
        needed = {"series": "description", "reporting": "egypt_released"}
        stale = [t for t, column in needed.items() if column not in frames[t].columns]
        if stale:
            raise ReportError(
                f"The tables {', '.join(stale)} predate this version. Run `radar metrics`."
            )
        return cls(**frames)


@dataclass(frozen=True)
class ReportOptions:
    title: str
    chart_origins: int
    price_origins: int
    mirror_rows: int
    summary_lines: int
    weights: Mapping[str, float]
    mirror_gap_flag: float
    notes: Mapping[str, str]
    generated_at: datetime


@dataclass(frozen=True)
class TableView:
    headers: list[str]
    rows: list[list[str]]
    numeric: list[bool]
    flagged: list[bool] = field(default_factory=list)


@dataclass(frozen=True)
class Chart:
    key: str
    title: str
    figure: Any
    caption: str
    source: str
    table: TableView
    html: Markup = field(default_factory=Markup)


@dataclass(frozen=True)
class Fact:
    label: str
    value: str
    detail: str
    source: str


@dataclass(frozen=True)
class Section:
    anchor: str
    name: str
    rank: int
    score: str
    demoted: bool
    grade: str
    why: str
    plain: str
    codes: list[tuple[str, str, str]]
    note: str
    facts: list[Fact]
    charts: list[Chart]
    no_prices: str
    mirror_year: int
    mirror_note: str
    mirror: TableView
    mirror_source: str
    quality: list[tuple[str, str]]
    quality_flags: list[str]
    quality_codes: TableView


@dataclass(frozen=True)
class Report:
    html: str
    summary: str
    charts: list[Chart]


# --- formatting --------------------------------------------------------------------------------


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def pct(value: float | None, digits: int = 0) -> str:
    return "missing" if value is None else f"{value:.{digits}%}"


def signed_pct(value: float | None) -> str:
    return "missing" if value is None else f"{value:+.1%}"


def tonnes(kg: float | None) -> str:
    return "missing" if kg is None else f"{kg / 1000:,.0f} t"


def price(value: float | None) -> str:
    return "missing" if value is None else f"${value:,.2f}/kg"


def pp(points: float | None) -> str:
    """A change already in percentage points."""
    return "-" if points is None else f"{points:+.1f} pp"


def day(value: datetime | None) -> str:
    return "unknown" if value is None else value.strftime("%Y-%m-%d")


def _one(frame: pl.DataFrame) -> dict[str, Any] | None:
    return frame.to_dicts()[0] if frame.height else None


# --- one product line --------------------------------------------------------------------------


def _line(frame: pl.DataFrame, name: str) -> pl.DataFrame:
    return frame.filter((pl.col("series_level") == "line") & (pl.col("series") == name))


def _windows(share_changes: pl.DataFrame) -> list[int]:
    found = (re.fullmatch(r"share_t(\d+)", c) for c in share_changes.columns)
    return sorted(int(m.group(1)) for m in found if m)


def mirror_year(reporting: pl.DataFrame, base_year: int) -> int:
    """The latest year up to the base year that Egypt reported and partners have reported in
    full (not provisional); the base year when there is none."""
    years = reporting.filter(
        pl.col("egypt_reported") & ~pl.col("provisional") & (pl.col("year") <= base_year)
    ).get_column("year")
    return base_year if years.is_empty() else int(years.max())  # type: ignore[arg-type]


def _trend(t: ReportTables, name: str, continuity: str, break_year: int | None) -> Chart:
    market = _line(t.market_by_year, name).sort("year")
    rows = []
    provisional = set(t.reporting.filter(pl.col("provisional")).get_column("year").to_list())
    for r in market.iter_rows(named=True):
        weight_source = "" if r["kg"] is None else ("UNSD estimate" if r["kg_estimated"] else "")
        partner = money(r["mirror_value_usd"]) if r["mirror_value_usd"] is not None else "missing"
        rows.append(
            [
                str(r["year"]),
                money(r["value_usd"]),
                tonnes(r["kg"]),
                weight_source,
                partner + (" (provisional)" if r["year"] in provisional else ""),
            ]
        )
    label = _BREAK_LABEL.get(continuity)
    figure = charts.trend_chart(market, break_year if label else None, label)
    return Chart(
        key=f"{slug(name)}-trend",
        title="How much Egypt imports",
        figure=figure,
        caption=(
            "Egypt's recorded imports per year (CIF: including freight and insurance). Egypt's "
            "weights are UNSD estimates made from value, so read the weight panel as a rough guide."
            + (f" The line marks the {label.lower()} in 2022." if label else "")
        ),
        source=f"market_by_year.parquet · series_level = line, series = {name}",
        table=TableView(
            ["Year", "Import value", "Weight", "Weight source", "Suppliers' reported exports"],
            rows,
            [False, True, True, False, True],
        ),
    )


def _shares(t: ReportTables, name: str, base_year: int, n: int) -> Chart:
    shares = _line(t.origin_shares, name)
    changes = _line(t.share_changes, name).filter(pl.col("top")).sort("rank_t")
    windows = _windows(t.share_changes)
    headers = [
        "Origin",
        *[f"Share {base_year - w}" for w in reversed(windows)],
        f"Share {base_year}",
        *[f"Change since {base_year - w}" for w in windows],
    ]
    rows = [
        [
            str(r["origin_name"]),
            *[pct(r[f"share_t{w}"], 1) for w in reversed(windows)],
            pct(r["share_t"], 1),
            *[pp(r[f"change_pp_{w}y"]) for w in windows],
        ]
        for r in changes.iter_rows(named=True)
    ]
    return Chart(
        key=f"{slug(name)}-shares",
        title="Who supplies it",
        figure=charts.share_chart(shares, base_year, n),
        caption=(
            f"Each origin's share of Egypt's recorded import value. The {n} largest origins in "
            f'{base_year} are named; the rest are grouped as "{charts.OTHER_ORIGINS}". '
            'Areas such as "Other Asia, nes" are Comtrade\'s own groupings, kept as published.'
        ),
        source=(
            f"origin_shares.parquet (chart) and share_changes.parquet (table) · "
            f"series_level = line, series = {name}"
        ),
        table=TableView(headers, rows, [False] + [True] * (len(headers) - 1)),
    )


def _prices(t: ReportTables, name: str, max_origins: int) -> tuple[Chart | None, str]:
    in_line = (
        (pl.col("product_line") == name)
        & (pl.col("series_level") == "code")
        & (pl.col("hs_level") == 6)
    )
    summary = t.unit_value_summary.filter(in_line)
    panels = charts.price_panels(t.unit_values.filter(in_line), summary, max_origins)
    all_codes = sorted({str(c) for c in summary.get_column("series")})
    priced = {p["code"] for p in panels}
    unpriced = [c for c in all_codes if c not in priced]
    no_prices = (
        "No reliable price comparison for HS "
        + ", ".join(unpriced)
        + ": too few origins report real weights."
        if unpriced
        else ""
    )
    if not panels:
        return None, no_prices
    descriptions = {
        str(r["series"]): str(r["description"] or "")
        for r in t.series.filter(pl.col("series_level") == "code").iter_rows(named=True)
    }
    names = {
        str(iso3): str(name)
        for iso3, name in t.unit_values.filter(in_line)
        .select("origin_iso3", "origin_name")
        .unique()
        .iter_rows()
        if iso3 is not None and name is not None
    }
    rows = []
    for p in panels:
        s = p["summary"]
        rows.append(
            [
                f"HS {p['code']}",
                str(s["year"]) + (" (provisional)" if s["provisional"] else ""),
                str(s["n_counted"]),
                price(s["median_uv"]),
                f"{price(s['p25_uv'])} to {price(s['p75_uv'])}",
                f"{price(s['min_uv'])} ({names.get(s['min_origin'], s['min_origin'])})",
                f"{price(s['max_uv'])} ({names.get(s['max_origin'], s['max_origin'])})",
                "-" if s["price_spread"] is None else f"{s['price_spread']:.2f}x",
            ]
        )
    chart = Chart(
        key=f"{slug(name)}-prices",
        title="At what price",
        figure=charts.price_chart(panels, descriptions),
        caption=(
            "Each dot is one country's average export price to Egypt, from that country's own "
            "export records (FOB: before freight, insurance and duty). The shaded band holds "
            "the middle half of origins, and the line marks the median. Only origins with real "
            "(not estimated) weights and at least 1% of the code's value are shown. Egypt's "
            "own weights cannot price origins: they are estimates made from value."
        ),
        source=(
            f"unit_values.parquet (dots) and unit_value_summary.parquet (band, median, table) · "
            f"product_line = {name}, 6-digit codes"
        ),
        table=TableView(
            ["Code", "Year", "Origins", "Median", "Middle half", "Cheapest", "Dearest", "Spread"],
            rows,
            [False, False, True, True, True, True, True, True],
        ),
    )
    return chart, no_prices


def _mirror(
    t: ReportTables, name: str, year: int, n: int, threshold: float
) -> tuple[TableView, str]:
    gaps = (
        _line(t.mirror_gaps, name)
        .filter(pl.col("year") == year)
        .with_columns(
            pl.max_horizontal(
                pl.col("reported_usd").fill_null(0), pl.col("mirror_usd").fill_null(0)
            ).alias("_size")
        )
        .sort(["_size", "origin_name"], descending=[True, False])
        .head(n)
    )
    rows, flagged = [], []
    for r in gaps.iter_rows(named=True):
        gap = "-" if r["gap"] is None else f"{r['gap']:+.0%}"
        note = _MIRROR_STATUS.get(r["status"], r["status"])
        if r["flagged"]:
            note = (note + "; " if note else "") + f"differs by more than {threshold:.0%}"
        rows.append(
            [str(r["origin_name"]), money(r["reported_usd"]), money(r["mirror_usd"]), gap, note]
        )
        flagged.append(bool(r["flagged"]))
    total = _one(_line(t.market_by_year, name).filter(pl.col("year") == year))
    if total is not None:
        rows.append(
            [
                "All origins",
                money(total["value_usd"]),
                money(total["mirror_value_usd"]),
                "",
                "totals; suppliers that do not report to Comtrade are missing from the second",
            ]
        )
        flagged.append(False)
    table = TableView(
        ["Origin", "Egypt recorded (CIF)", "Supplier reported (FOB)", "Gap", "Note"],
        rows,
        [False, True, True, True, False],
        flagged,
    )
    source = (
        f"mirror_gaps.parquet (origins) and market_by_year.parquet (totals) · "
        f"series_level = line, series = {name}, year = {year}"
    )
    return table, source


def _quality(t: ReportTables, name: str) -> tuple[list[tuple[str, str]], list[str], TableView]:
    row = _one(_line(t.data_quality, name))
    codes = t.data_quality.filter(
        (pl.col("series_level") == "code") & (pl.col("product_line") == name)
    ).sort("series")
    code_view = TableView(
        ["Code", "Grade", "Score", "Notes"],
        [
            [
                f"HS {r['series']}",
                str(r["grade"] or "unknown"),
                "-" if r["score"] is None else f"{r['score']:.0f}",
                "; ".join(r["flags"] or []),
            ]
            for r in codes.iter_rows(named=True)
        ],
        [False, False, True, False],
    )
    if row is None:
        return [], ["no data-quality row for this line"], code_view
    span = f"{row['window_start']}-{row['window_end']}"
    parts = [
        (f"Years with Egypt data, {span}", pct(row["years"])),
        ("Supplier-reported value with real weights", pct(row["quantity"])),
        ("Checked trade where Egypt and suppliers agree within 25%", pct(row["mirror"])),
        ("Egypt-recorded value that could be checked", pct(row["mirror_checked_share"])),
    ]
    return parts, list(row["flags"] or []), code_view


def _facts(
    t: ReportTables, op: Mapping[str, Any], base_year: int, windows: Sequence[int]
) -> list[Fact]:
    name = op["product_line"]
    g = _one(_line(t.growth, name)) or {}
    c = _one(_line(t.concentration, name).filter(pl.col("year") == base_year)) or {}
    facts = [
        Fact(
            f"Imports in {base_year}",
            money(g.get("value_t")),
            tonnes(g.get("kg_t")) + " (UNSD estimate)" if g.get("kg_t") is not None else "",
            "growth.parquet · value_t, kg_t",
        )
    ]
    for w in sorted(windows, reverse=True):
        status = g.get(f"growth_status_{w}y") or "missing"
        value = g.get(f"cagr_{w}y")
        volume = g.get(f"kg_cagr_{w}y")
        detail = _GROWTH_STATUS.get(status, status)
        if value is not None and volume is not None:
            detail = f"volume {signed_pct(volume)}/yr" + (f"; {detail}" if detail else "")
        facts.append(
            Fact(
                f"Growth per year, {base_year - w}-{base_year}",
                "not comparable" if value is None else signed_pct(value),
                detail,
                f"growth.parquet · cagr_{w}y, kg_cagr_{w}y",
            )
        )
    if c.get("top_origin_name"):
        facts.append(
            Fact(
                f"Largest supplier, {base_year}",
                str(c["top_origin_name"]),
                f"{pct(c['top_origin_share'], 1)} of country-attributed imports",
                "concentration.parquet · top_origin_name, top_origin_share",
            )
        )
    if c.get("hhi") is not None:
        hhi = c["hhi"]
        reading = (
            "unconcentrated"
            if hhi < 1000
            else "moderately concentrated"
            if hhi <= 1800
            else "highly concentrated"
        )
        facts.append(
            Fact(
                "Supplier concentration (HHI)",
                f"{hhi:,.0f}",
                f"{reading}; like {c['effective_suppliers']:.1f} equal suppliers",
                "concentration.parquet · hhi, effective_suppliers",
            )
        )
    if op["top_gainer"] is not None:
        gain_window = min(windows)
        facts.append(
            Fact(
                "Fastest-rising small supplier",
                str(op["top_gainer"]),
                f"{pct(op['top_gainer_share_before'], 1)} in {base_year - gain_window} to "
                f"{pct(op['top_gainer_share_now'], 1)} in {base_year}",
                "opportunity.parquet · top_gainer, top_gainer_share_before/now",
            )
        )
    facts.append(
        Fact(
            "Price spread across origins",
            "no data" if op["price_spread"] is None else f"{op['price_spread']:.2f}x",
            "dearer quarter of origins vs cheaper quarter, per kg"
            + (
                f"; covers {pct(op['price_coverage'])} of the line's value"
                if op["price_coverage"] is not None
                else ""
            ),
            "opportunity.parquet · price_spread, price_coverage",
        )
    )
    return facts


def plain_sentence(
    op: Mapping[str, Any], t: ReportTables, base_year: int, windows: Sequence[int]
) -> str:
    """A few plain sentences for the one-page summary, from the same tables as the report."""
    name = op["product_line"]
    g = _one(_line(t.growth, name)) or {}
    c = _one(_line(t.concentration, name).filter(pl.col("year") == base_year)) or {}
    w = max(windows)
    parts = [f"Egypt imported {money(g.get('value_t'))} in {base_year}."]
    value, volume = g.get(f"cagr_{w}y"), g.get(f"kg_cagr_{w}y")
    since = f"since {base_year - w}"
    if value is None:
        status = g.get(f"growth_status_{w}y") or "missing"
        parts.append(f"There is no {w}-year growth figure: {_GROWTH_STATUS.get(status, status)}.")
    elif volume is None:
        parts.append(f"Value changed {signed_pct(value)} a year {since}.")
    elif value > 0 > volume:
        parts.append(
            f"Value grew {value:.1%} a year {since} while volume fell {abs(volume):.1%} a year, "
            "so the growth is mostly higher prices."
        )
    elif value > 0:
        trend = f"grew {volume:.1%}" if volume > 0 else "was flat" if volume == 0 else ""
        parts.append(f"Value grew {value:.1%} a year {since}, and volume {trend} a year.")
    else:
        parts.append(
            f"Value fell {abs(value):.1%} a year {since} (volume {signed_pct(volume)} a year)."
        )
    if c.get("hhi") is not None and c.get("top_origin_name"):
        spread = (
            "supply is spread across many countries"
            if c["hhi"] < 1000
            else "supply is moderately concentrated"
            if c["hhi"] <= 1800
            else "supply is concentrated in few countries"
        )
        parts.append(
            f"The largest supplier is {c['top_origin_name']} with "
            f"{pct(c['top_origin_share'])}, and {spread}."
        )
    if op["diversification_driver"] == "share shift" and op["top_gainer"] is not None:
        parts.append(
            f"{op['top_gainer']} rose from {pct(op['top_gainer_share_before'], 1)} to "
            f"{pct(op['top_gainer_share_now'], 1)} of imports since {base_year - min(windows)}."
        )
    if op["price_spread"] is not None:
        parts.append(
            f"The dearer origins charge about {op['price_spread']:.1f} times as much per kg as "
            "the cheaper ones."
        )
    if op["data_quality"] != "good" and op["data_quality_flags"]:
        reason = plain_flag(op["data_quality_flags"][0])
        parts.append(f"Data quality is {op['data_quality']}: {reason}.")
    return " ".join(parts)


_PLAIN_FLAGS = (
    ("partner data differs", "Egypt's and the suppliers' figures disagree for much of the trade"),
    ("reliable kg for only", "few suppliers report real weights, so price comparisons are thin"),
    ("no partner-reported weights", "no supplier reports weights, so there are no prices per kg"),
    ("no mirror check possible", "the suppliers do not report to the UN: nothing to check against"),
    ("HS2022 split", "the product codes changed in 2022, so older years do not compare"),
    ("HS2022 minor change", "the product codes changed slightly in 2022"),
)


def plain_flag(flag: str) -> str:
    """A data-quality flag in words for the one-page summary (the report keeps the exact flag)."""
    for prefix, text in _PLAIN_FLAGS:
        if flag.startswith(prefix):
            return text
    return flag


def _section(
    t: ReportTables, op: Mapping[str, Any], options: ReportOptions, base_year: int
) -> Section:
    name = str(op["product_line"])
    windows = _windows(t.share_changes)
    series = t.series
    line_row = _one(series.filter((pl.col("series_level") == "line") & (pl.col("series") == name)))
    continuity = str(line_row["continuity"]) if line_row else "continuous"
    codes = [
        (str(r["series"]), str(r["description"] or ""), _CONTINUITY.get(r["continuity"], ""))
        for r in series.filter(
            (pl.col("series_level") == "code")
            & (pl.col("product_line") == name)
            & pl.col("headline")
        )
        .sort("series")
        .iter_rows(named=True)
    ]
    breaks = t.reporting.filter(pl.col("hs_break")).get_column("year").to_list()
    break_year = int(breaks[0]) if breaks else None
    chart_list = [
        _trend(t, name, continuity, break_year),
        _shares(t, name, base_year, options.chart_origins),
    ]
    price_chart, no_prices = _prices(t, name, options.price_origins)
    if price_chart is not None:
        chart_list.append(price_chart)
    year = mirror_year(t.reporting, base_year)
    mirror, mirror_source = _mirror(t, name, year, options.mirror_rows, options.mirror_gap_flag)
    note = (
        f"{year} is the latest year that Egypt and nearly all partner countries have reported."
        if year != base_year
        else f"Partner data for {year} may still be incomplete."
    )
    quality, flags, quality_codes = _quality(t, name)
    score = op["score"]
    return Section(
        anchor=slug(name),
        name=name,
        rank=int(op["rank"]),
        score="-" if score is None else f"{score:.0f}",
        demoted=bool(op["demoted"]),
        grade=str(op["data_quality"] or "unknown"),
        why=str(op["why"]),
        plain=plain_sentence(op, t, base_year, windows),
        codes=codes,
        note=options.notes.get(name, ""),
        facts=_facts(t, op, base_year, windows),
        charts=chart_list,
        no_prices=no_prices,
        mirror_year=year,
        mirror_note=note,
        mirror=mirror,
        mirror_source=mirror_source,
        quality=quality,
        quality_flags=flags,
        quality_codes=quality_codes,
    )


# --- whole report ------------------------------------------------------------------------------


def _overview(t: ReportTables, weights: Mapping[str, float]) -> tuple[TableView, Chart]:
    rows = []
    for r in t.opportunity.sort("rank").iter_rows(named=True):
        cells = [
            str(r["rank"]),
            str(r["product_line"]),
            "-" if r["score"] is None else f"{r['score']:.0f}",
        ]
        for name in COMPONENTS:
            points = r[f"{name}_points"]
            head = "-" if points is None else f"{points:.0f} pts"
            cells.append(f"{head} · {component_text(r, name)}")
        grade = str(r["data_quality"] or "unknown")
        if r["data_quality_score"] is not None:
            grade += f" ({r['data_quality_score']:.0f})"
        cells.append(grade)
        rows.append(cells)
    headers = [
        "#",
        "Product line",
        "Score",
        *[f"{COMPONENT_LABELS[n].capitalize()} ({weights[n]:.0%})" for n in COMPONENTS],
        "Data quality",
    ]
    table = TableView(headers, rows, [True, False, True, True, True, True, True, False])
    chart = Chart(
        key="overview-scores",
        title="Opportunity score by product line",
        figure=charts.score_chart(t.opportunity),
        caption=(
            "Each bar is a product line's score out of 100, split into the points each "
            "component adds. A component scores 0-1 by where the line ranks among the watchlist "
            "lines; its weight sets how many of the 100 points it can add."
        ),
        source="opportunity.parquet · *_points, score",
        table=table,
    )
    return table, chart


def _provenance(t: ReportTables) -> TableView:
    rows = []
    for r in t.reporting.sort("year").iter_rows(named=True):
        rows.append(
            [
                str(r["year"]),
                "yes" if r["egypt_reported"] else "no",
                str(r["egypt_hs_version"] or "-"),
                day(r["egypt_released"]),
                str(r["reporters"]),
                "provisional" if r["provisional"] else "complete",
                day(r["fetched_at"]),
            ]
        )
    return TableView(
        [
            "Year",
            "Egypt reported",
            "Egypt's HS version",
            "Egypt's data released",
            "Countries reported",
            "Partner data",
            "Fetched",
        ],
        rows,
        [False, False, False, False, True, False, False],
    )


def _environment() -> Environment:
    return Environment(
        loader=PackageLoader("trade_radar.report", "templates"),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )


def _chart_html(chart: Chart) -> Chart:
    html = pio.to_html(
        chart.figure,
        include_plotlyjs=False,
        full_html=False,
        div_id=chart.key,
        default_width="100%",
        config={"displaylogo": False, "responsive": True},
    )
    return replace(chart, html=Markup(html))  # plotly's own output


def build_report(t: ReportTables, options: ReportOptions) -> Report:
    """The HTML report, the Markdown summary, and every chart (for PNG export)."""
    if t.opportunity.is_empty():
        raise ReportError("The opportunity table is empty. Run `radar rank`.")
    base_year = int(t.opportunity.get_column("base_year")[0])
    windows = _windows(t.share_changes)
    first_year = int(t.reporting.get_column("year").min())  # type: ignore[arg-type]
    overview_table, overview_chart = _overview(t, options.weights)
    overview_chart = _chart_html(overview_chart)
    sections = []
    for op in t.opportunity.sort("rank").iter_rows(named=True):
        section = _section(t, op, options, base_year)
        sections.append(replace(section, charts=[_chart_html(c) for c in section.charts]))
    provisional = t.reporting.filter(pl.col("provisional")).get_column("year").to_list()
    released = _one(t.reporting.filter(pl.col("year") == base_year)) or {}
    fetched = t.reporting.get_column("fetched_at").max()
    lines_quality = _lines_only(t.data_quality)
    flagged = lines_quality.filter(
        pl.col("flags").list.eval(pl.element().str.starts_with("partner data differs")).list.any()
    )
    flagged_mirror = {
        "count": flagged.height,
        "lines": lines_quality.height,
        "largest": [
            (str(r["series"]), abs(r["mirror_total_gap"]))
            for r in flagged.filter(pl.col("mirror_total_gap").is_not_null())
            .sort(pl.col("mirror_total_gap").abs(), "series", descending=[True, False])
            .head(4)
            .iter_rows(named=True)
        ],
    }
    context = {
        "title": options.title,
        "generated": options.generated_at.strftime("%Y-%m-%d %H:%M UTC"),
        "base_year": base_year,
        "first_year": first_year,
        "windows": windows,
        "growth_window": max(windows),
        "disclaimer": DISCLAIMER,
        "egypt_released": day(released.get("egypt_released")),
        "fetched": day(fetched if isinstance(fetched, datetime) else None),
        "provisional": provisional,
        "overview": overview_table,
        "overview_chart": overview_chart,
        "sections": sections,
        "provenance": _provenance(t),
        "tables": TABLE_DESCRIPTIONS,
        "weights": options.weights,
        "component_labels": COMPONENT_LABELS,
        "components": COMPONENTS,
        "mirror_flag": options.mirror_gap_flag,
        "flagged_mirror": flagged_mirror,
        "summary_lines": options.summary_lines,
        "money": money,
        "growth_rows": {str(r["series"]): r for r in _lines_only(t.growth).iter_rows(named=True)},
        "plotly_js": Markup(get_plotlyjs()),  # the bundled plotly.js library, inlined
    }
    env = _environment()
    html = env.get_template("report.html.j2").render(**context)
    md_env = _environment()
    md_env.autoescape = False
    summary = md_env.get_template("summary.md.j2").render(**context)
    all_charts = [overview_chart, *[c for s in sections for c in s.charts]]
    return Report(html=html, summary=summary, charts=all_charts)


def _lines_only(frame: pl.DataFrame) -> pl.DataFrame:
    return frame.filter(pl.col("series_level") == "line")


def write_report(report: Report, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / "report.html"
    summary_path = out_dir / "summary.md"
    html_path.write_text(report.html, encoding="utf-8")
    summary_path.write_text(report.summary, encoding="utf-8")
    return html_path, summary_path


def export_pngs(charts_list: Sequence[Chart], out_dir: Path, width: int, height: int) -> list[Path]:
    """PNG copies of every chart, through kaleido (needs Chrome or Chromium installed)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = [out_dir / f"{c.key}.png" for c in charts_list]
    try:
        pio.write_images(
            [c.figure for c in charts_list],
            paths,
            width=width,
            height=[max(height, int(c.figure.layout.height or height)) for c in charts_list],
        )
    except Exception as exc:  # kaleido raises several unrelated types when Chrome is missing
        raise ReportError(f"PNG export failed ({type(exc).__name__}: {exc})") from exc
    return paths
