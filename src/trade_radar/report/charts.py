"""Plotly figures for the report. Pure functions: metric tables in, one figure out.

Design rules (see docs/METHOD.md, "Report"):
- One y-axis per plot. Value and weight are two panels side by side, never a dual axis.
- Colours come from a validated categorical palette, assigned in a fixed order to the origins
  of one chart (by their share in the base year), so an origin keeps its colour across years.
  Origins past the palette fold into a grey "Other origins".
- Missing years are gaps with a "no data" label, never zeros or interpolated values.
- Every figure has a table twin in the report ("Show the numbers"), because four of the palette
  colours are below 3:1 contrast on white.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import plotly.graph_objects as go
import polars as pl
from plotly.subplots import make_subplots

from trade_radar.rank import COMPONENT_LABELS, COMPONENTS

FONT = 'system-ui, -apple-system, "Segoe UI", sans-serif'
SURFACE = "#ffffff"
INK = "#191919"
INK_2 = "#666666"
GRID = "#e7e7e7"
AXIS = "#c2c2c2"
# Reference categorical palette, light mode, slots 1-6 in order. Checked with the dataviz
# validator on 2026-12-07: CVD and normal-vision separation pass for adjacent pairs.
PALETTE = ("#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17")
OTHER = "#c2c2c2"
BAND = "rgba(37,125,224,0.12)"
OTHER_ORIGINS = "Other origins"


def _base_layout(fig: Any, height: int) -> None:
    fig.update_layout(
        height=height,
        font={"family": FONT, "size": 13, "color": INK},
        paper_bgcolor=SURFACE,
        plot_bgcolor=SURFACE,
        margin={"l": 70, "r": 30, "t": 60, "b": 50},
        hoverlabel={"bgcolor": SURFACE, "font": {"family": FONT, "color": INK}},
        barcornerradius=4,
        legend={
            "orientation": "h",
            "yanchor": "bottom",
            "y": 1.02,
            "x": 0,
            "font": {"color": INK_2},
        },
    )
    axis = {
        "gridcolor": GRID,
        "linecolor": AXIS,
        "zerolinecolor": AXIS,
        "tickfont": {"color": INK_2},
        "title": {"font": {"color": INK_2}},
    }
    fig.update_xaxes(**axis)
    fig.update_yaxes(**axis)


def _rows(frame: pl.DataFrame) -> list[dict[str, Any]]:
    return frame.to_dicts()


def money_short(value: float) -> str:
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(value) >= limit:
            return f"${value / limit:,.1f}{suffix}"
    return f"${value:,.0f}"


# --- value and weight over time ----------------------------------------------------------------


def trend_chart(
    market: pl.DataFrame, break_year: int | None = None, break_label: str | None = None
) -> Any:
    """Two panels for one series: import value (US$) and weight (tonnes) per year.

    ``market`` holds one series' rows of market_by_year. ``break_label`` names an HS change to
    mark just before ``break_year`` (only when the series is affected by it).
    """
    rows = sorted(_rows(market), key=lambda r: r["year"])
    years = [r["year"] for r in rows]
    estimated = [r["kg_estimated"] for r in rows if r["kg"] is not None]
    weight_note = ""
    if estimated and all(estimated):
        weight_note = " (UNSD estimate)"
    elif any(estimated):
        weight_note = " (partly UNSD estimate)"
    fig = make_subplots(
        rows=1,
        cols=2,
        horizontal_spacing=0.1,
        subplot_titles=("Import value, US$", f"Weight, tonnes{weight_note}"),
    )
    value = [r["value_usd"] for r in rows]
    tonnes = [None if r["kg"] is None else r["kg"] / 1000 for r in rows]
    fig.add_trace(
        go.Bar(
            x=years,
            y=value,
            marker={"color": PALETTE[0]},
            name="Import value",
            hovertemplate="%{x}: $%{y:,.0f}<extra></extra>",
        ),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Bar(
            x=years,
            y=tonnes,
            marker={"color": PALETTE[0]},
            name="Weight",
            hovertemplate="%{x}: %{y:,.0f} t<extra></extra>",
        ),
        row=1,
        col=2,
    )
    for col, series in ((1, value), (2, tonnes)):
        for year, amount in zip(years, series, strict=True):
            if amount is None:
                fig.add_annotation(
                    x=year,
                    y=0,
                    text="no data",
                    showarrow=False,
                    yshift=12,
                    textangle=-90,
                    font={"size": 11, "color": INK_2},
                    row=1,
                    col=col,
                )
    if break_label and break_year is not None:
        for col in (1, 2):
            fig.add_vline(
                x=break_year - 0.5,
                line_width=1,
                line_color=INK_2,
                annotation_text=break_label,
                annotation_position="top left",
                annotation_font={"size": 11, "color": INK_2},
                row=1,
                col=col,
            )
    _base_layout(fig, 360)
    fig.update_layout(showlegend=False, bargap=0.45)
    fig.update_xaxes(dtick=1, tickformat="d")
    fig.update_yaxes(rangemode="tozero")
    fig.update_yaxes(tickprefix="$", tickformat="~s", row=1, col=1)
    fig.update_yaxes(tickformat="~s", row=1, col=2)
    return fig


# --- who supplies it ---------------------------------------------------------------------------


def pick_origins(shares: pl.DataFrame, base_year: int, n: int) -> list[str]:
    """The ``n`` largest origins by value in the latest year up to ``base_year`` with data."""
    years = shares.filter(pl.col("year") <= base_year).get_column("year")
    if years.is_empty():
        return []
    latest = years.max()
    top = (
        shares.filter(pl.col("year") == latest)
        .sort(["value_usd", "origin_name"], descending=[True, False])
        .head(n)
    )
    return [str(name) for name in top.get_column("origin_name")]


def share_chart(shares: pl.DataFrame, base_year: int, n: int) -> Any:
    """Stacked 100% columns: each named origin's share of Egypt's imports per year.

    ``shares`` holds one series' rows of origin_shares. Years without any import data have no
    column. Origins not named are summed into "Other origins".
    """
    named = pick_origins(shares, base_year, n)
    colours = dict(zip(named, PALETTE, strict=False))
    years = sorted({int(y) for y in shares.get_column("year")})
    by_year: dict[int, dict[str, tuple[float, float]]] = {y: {} for y in years}
    for row in _rows(shares):
        name = row["origin_name"] if row["origin_name"] in colours else OTHER_ORIGINS
        share, value = by_year[row["year"]].get(name, (0.0, 0.0))
        by_year[row["year"]][name] = (share + row["share"], value + row["value_usd"])
    fig = go.Figure()
    for name in [*named, OTHER_ORIGINS]:
        points = [by_year[y].get(name, (0.0, 0.0)) for y in years]
        if name == OTHER_ORIGINS and not any(share for share, _ in points):
            continue
        fig.add_trace(
            go.Bar(
                x=years,
                y=[share * 100 for share, _ in points],
                customdata=[value for _, value in points],
                name=name,
                marker={"color": colours.get(name, OTHER), "line": {"color": SURFACE, "width": 2}},
                hovertemplate=f"{name} %{{x}}: %{{y:.1f}}% ($%{{customdata:,.0f}})<extra></extra>",
            )
        )
    _base_layout(fig, 420)
    fig.update_layout(
        barmode="stack", bargap=0.4, barcornerradius=0, legend={"traceorder": "normal"}
    )
    fig.update_xaxes(dtick=1, tickformat="d")
    fig.update_yaxes(range=[0, 100], ticksuffix="%", title={"text": "Share of import value"})
    return fig


# --- at what price -----------------------------------------------------------------------------


def price_panels(
    unit_values: pl.DataFrame, summary: pl.DataFrame, max_origins: int
) -> list[dict[str, Any]]:
    """One panel per 6-digit code: the latest year with a reliable price comparison, and the
    origins counted in it (largest ``max_origins`` by value), cheapest first.

    ``unit_values`` and ``summary`` hold one product line's 6-digit code rows.
    """
    panels = []
    reliable = summary.filter(pl.col("reliable") & (pl.col("hs_level") == 6))
    for code in sorted({str(c) for c in reliable.get_column("series")}):
        row = (
            reliable.filter(pl.col("series") == code)
            .sort("year", descending=True)
            .head(1)
            .to_dicts()[0]
        )
        points = (
            unit_values.filter(
                (pl.col("series") == code)
                & (pl.col("year") == row["year"])
                & pl.col("in_price_summary")
            )
            .sort("value_usd", descending=True)
            .head(max_origins)
            .sort("unit_value")
        )
        panels.append({"code": code, "summary": row, "points": _rows(points)})
    return panels


def price_chart(panels: Sequence[Mapping[str, Any]], descriptions: Mapping[str, str]) -> Any:
    """Dots: each origin's export price ($/kg) to Egypt, one panel per HS code. The shaded band
    is the middle half of origins (25th to 75th percentile); the line is the median."""
    heights = [max(len(p["points"]), 3) for p in panels]
    fig = make_subplots(
        rows=len(panels),
        cols=1,
        row_heights=heights,
        vertical_spacing=min(0.12, 0.5 / max(len(panels), 1)),
        subplot_titles=[
            f"HS {p['code']} · {_short(descriptions.get(p['code'], ''), 48)} · "
            f"{p['summary']['year']}"
            + (" (provisional)" if p["summary"]["provisional"] else "")
            + (
                f" · median ${p['summary']['median_uv']:,.2f}/kg"
                if p["summary"]["median_uv"] is not None
                else ""
            )
            for p in panels
        ],
    )
    for index, panel in enumerate(panels, start=1):
        points = panel["points"]
        s = panel["summary"]
        prices = [p["unit_value"] for p in points]
        log_scale = bool(prices) and max(prices) / max(min(prices), 1e-9) > 10
        fig.add_trace(
            go.Scatter(
                x=prices,
                y=[p["origin_name"] for p in points],
                mode="markers",
                marker={"size": 10, "color": PALETTE[0], "line": {"color": SURFACE, "width": 2}},
                customdata=[[p["value_usd"], p["kg"] / 1000, p["value_share"]] for p in points],
                hovertemplate=(
                    "%{y}: $%{x:,.2f}/kg<br>$%{customdata[0]:,.0f} for %{customdata[1]:,.0f} t"
                    " (%{customdata[2]:.1%} of the code's value)<extra></extra>"
                ),
                showlegend=False,
            ),
            row=index,
            col=1,
        )
        if s["p25_uv"] is not None and s["p75_uv"] is not None:
            fig.add_vrect(
                x0=s["p25_uv"],
                x1=s["p75_uv"],
                fillcolor=BAND,
                line_width=0,
                layer="below",
                row=index,
                col=1,
            )
        if s["median_uv"] is not None:
            fig.add_vline(
                x=s["median_uv"],
                line_width=1,
                line_color=INK_2,
                row=index,
                col=1,
            )
        fig.update_xaxes(
            type="log" if log_scale else "linear",
            dtick=1 if log_scale else None,  # log axis: one tick per power of ten
            tickprefix="$",
            title={"text": "US$ per kg" + (" (log scale)" if log_scale else "")},
            row=index,
            col=1,
        )
    _base_layout(fig, 140 + 26 * sum(heights) + 60 * len(panels))
    fig.update_layout(margin={"l": 150})
    fig.update_annotations(font={"size": 12, "color": INK})
    return fig


def _short(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip(" ,;") + "…"


# --- the ranking -------------------------------------------------------------------------------


def score_chart(opportunity: pl.DataFrame) -> Any:
    """Horizontal stacked bars: each line's score split into the points from each component,
    rank 1 at the top. The points add up to the score."""
    rows = sorted(_rows(opportunity), key=lambda r: r["rank"])
    labels = [f"{r['rank']}. {r['product_line']}" for r in rows]
    fig = go.Figure()
    for colour, name in zip(PALETTE, COMPONENTS, strict=False):
        fig.add_trace(
            go.Bar(
                y=labels,
                x=[r[f"{name}_points"] or 0 for r in rows],
                orientation="h",
                name=COMPONENT_LABELS[name].capitalize(),
                marker={"color": colour, "line": {"color": SURFACE, "width": 2}},
                hovertemplate=f"%{{y}}: {COMPONENT_LABELS[name]} %{{x:.1f}} points<extra></extra>",
            )
        )
    totals = [r["score"] for r in rows]
    fig.add_trace(
        go.Scatter(
            y=labels,
            x=[0 if t is None else t for t in totals],
            mode="text",
            text=["-" if t is None else f"{t:.0f}" for t in totals],
            textposition="middle right",
            textfont={"color": INK, "size": 12},
            hoverinfo="skip",
            showlegend=False,
        )
    )
    _base_layout(fig, 120 + 30 * len(rows))
    fig.update_layout(
        barmode="stack",
        bargap=0.35,
        barcornerradius=0,
        margin={"l": 230},
        legend={"traceorder": "normal"},
    )
    fig.update_yaxes(autorange="reversed", showgrid=False)
    fig.update_xaxes(range=[0, 105], title={"text": "Score (0-100): points from each component"})
    return fig
