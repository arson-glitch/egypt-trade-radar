"""Opportunity score: a transparent ranking of product lines, with weights from config.

Defined in ``docs/METHOD.md``, section "Opportunity score". Pure functions: metric tables in, one
table out. The score ranks what to look into. It does not say what to import.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import polars as pl

COMPONENTS = ("market_size", "growth", "diversification", "price_spread")
COMPONENT_LABELS = {
    "market_size": "market size",
    "growth": "growth",
    "diversification": "supplier diversification",
    "price_spread": "price spread",
}
DISCLAIMER = "The score ranks what to look into. It does not say what to import."


def percentile_ranks(values: Sequence[float | None]) -> list[float | None]:
    """(rank - 1) / (n - 1) among the values present, ties sharing the average rank.

    The smallest value gets 0 and the largest 1. Missing values stay missing. A single value
    gets 0.5: there is nothing to compare it with.
    """
    present = sorted((v, i) for i, v in enumerate(values) if v is not None and not math.isnan(v))
    result: list[float | None] = [None] * len(values)
    n = len(present)
    if n == 1:
        result[present[0][1]] = 0.5
        return result
    position = 0
    while position < n:
        end = position
        while end + 1 < n and present[end + 1][0] == present[position][0]:
            end += 1
        average_rank = (position + end) / 2 + 1  # 1-based
        for _, index in present[position : end + 1]:
            result[index] = (average_rank - 1) / (n - 1)
        position = end + 1
    return result


def weighted_total(
    components: Mapping[str, float | None], weights: Mapping[str, float]
) -> float | None:
    """100 x weighted mean of the components present; missing ones are left out, not zeroed."""
    present = {k: v for k, v in components.items() if v is not None and weights[k] > 0}
    total_weight = sum(weights[k] for k in present)
    if total_weight <= 0:
        return None
    return 100 * sum(weights[k] * v for k, v in present.items()) / total_weight


def line_price_spread(summary: pl.DataFrame, base_year: int) -> pl.DataFrame:
    """Per product line: value-weighted mean price spread of its reliable 6-digit codes in T,
    and the share of the line's 6-digit partner-reported value those codes cover."""
    codes = summary.filter(
        (pl.col("series_level") == "code")
        & (pl.col("hs_level") == 6)
        & (pl.col("year") == base_year)
    )
    ok = pl.col("reliable") & pl.col("price_spread").is_not_null()
    weight = pl.col("partner_value_usd")
    return (
        codes.group_by("product_line")
        .agg(
            (weight * pl.col("price_spread")).filter(ok).sum().alias("_weighted"),
            weight.filter(ok).sum().alias("_covered"),
            weight.sum().alias("_all"),
            ok.sum().alias("price_codes_reliable"),
            pl.len().alias("price_codes"),
        )
        .with_columns(
            pl.when(pl.col("_covered") > 0)
            .then(pl.col("_weighted") / pl.col("_covered"))
            .alias("price_spread"),
            pl.when(pl.col("_all") > 0)
            .then(pl.col("_covered") / pl.col("_all"))
            .alias("price_coverage"),
        )
        .drop("_weighted", "_covered", "_all")
    )


@dataclass(frozen=True)
class RankInputs:
    """The metric tables the ranking reads (see trade_radar.metrics.MetricTables)."""

    growth: pl.DataFrame
    concentration: pl.DataFrame
    share_changes: pl.DataFrame
    unit_value_summary: pl.DataFrame
    data_quality: pl.DataFrame


def _raw_metrics(
    inputs: RankInputs, base_year: int, growth_window: int, gain_window: int, rising_max: float
) -> list[dict[str, Any]]:
    growth = inputs.growth.filter(pl.col("series_level") == "line").select(
        pl.col("series").alias("product_line"),
        pl.col("value_t").alias("market_size_usd"),
        pl.col(f"cagr_{growth_window}y").alias("growth_cagr"),
        pl.col(f"growth_status_{growth_window}y").alias("growth_status"),
        pl.col(f"kg_cagr_{growth_window}y").alias("volume_cagr"),
    )
    hhi = inputs.concentration.filter(
        (pl.col("series_level") == "line") & (pl.col("year") == base_year)
    ).select(pl.col("series").alias("product_line"), "hhi", "effective_suppliers")
    # A rising origin: the largest positive share gain by an origin that was small T-n years ago.
    gainers = (
        inputs.share_changes.filter(
            (pl.col("series_level") == "line")
            & (pl.col(f"change_pp_{gain_window}y") > 0)
            & (pl.col(f"share_t{gain_window}") < rising_max)
        )
        .sort(f"change_pp_{gain_window}y", descending=True)
        .group_by("series", maintain_order=True)
        .first()
        .select(
            pl.col("series").alias("product_line"),
            pl.col("origin_name").alias("top_gainer"),
            pl.col(f"change_pp_{gain_window}y").alias("top_gain_pp"),
            pl.col(f"share_t{gain_window}").alias("top_gainer_share_before"),
            pl.col("share_t").alias("top_gainer_share_now"),
        )
    )
    prices = line_price_spread(inputs.unit_value_summary, base_year)
    quality = inputs.data_quality.filter(pl.col("series_level") == "line").select(
        pl.col("series").alias("product_line"),
        pl.col("score").alias("data_quality_score"),
        pl.col("grade").alias("data_quality"),
        pl.col("flags").alias("data_quality_flags"),
    )
    return (
        growth.join(hhi, on="product_line", how="left")
        .join(gainers, on="product_line", how="left")
        .join(prices, on="product_line", how="left")
        .join(quality, on="product_line", how="left")
        .sort("product_line")
        .to_dicts()
    )


def opportunity_table(
    inputs: RankInputs,
    weights: Mapping[str, float],
    base_year: int,
    growth_window: int,
    gain_window: int,
    rising_max_start_share: float,
    demote_poor: bool,
) -> pl.DataFrame:
    """One row per product line: raw metrics, component scores (0-1), total (0-100), rank and a
    one-sentence explanation."""
    rows = _raw_metrics(inputs, base_year, growth_window, gain_window, rising_max_start_share)
    size = percentile_ranks([r["market_size_usd"] for r in rows])
    grow = percentile_ranks([r["growth_cagr"] for r in rows])
    low_hhi = percentile_ranks([None if r["hhi"] is None else -r["hhi"] for r in rows])
    gain = percentile_ranks([r["top_gain_pp"] for r in rows])
    spread = percentile_ranks([r["price_spread"] for r in rows])
    for i, r in enumerate(rows):
        options = {"low concentration": low_hhi[i], "share shift": gain[i]}
        best = max(
            ((k, v) for k, v in options.items() if v is not None),
            key=lambda kv: kv[1],
            default=(None, None),
        )
        r["diversification_driver"] = best[0]
        scores = {
            "market_size": size[i],
            "growth": grow[i],
            "diversification": best[1],
            "price_spread": spread[i],
        }
        available = sum(weights[k] for k, v in scores.items() if v is not None)
        for name in COMPONENTS:
            value = scores[name]
            r[f"{name}_score"] = value
            # Points add up to the total score: each component's share of the weighted mean.
            r[f"{name}_points"] = (
                None if value is None or available <= 0 else 100 * weights[name] * value / available
            )
        r["score"] = weighted_total(scores, weights)
        r["missing_components"] = [k for k in COMPONENTS if scores[k] is None]
        r["demoted"] = demote_poor and r["data_quality"] == "poor"
    rows.sort(key=lambda r: (r["demoted"], -(r["score"] if r["score"] is not None else -1)))
    for position, r in enumerate(rows, start=1):
        r["rank"] = position
        r["why"] = explain(r, weights, base_year, growth_window, gain_window, len(rows))
    columns = [
        "rank",
        "product_line",
        "score",
        "demoted",
        "data_quality",
        "data_quality_score",
        "data_quality_flags",
        "missing_components",
        *[f"{c}_score" for c in COMPONENTS],
        *[f"{c}_points" for c in COMPONENTS],
        "market_size_usd",
        "growth_cagr",
        "growth_status",
        "volume_cagr",
        "hhi",
        "effective_suppliers",
        "top_gainer",
        "top_gain_pp",
        "top_gainer_share_before",
        "top_gainer_share_now",
        "diversification_driver",
        "price_spread",
        "price_coverage",
        "price_codes_reliable",
        "price_codes",
        "why",
    ]
    return pl.DataFrame([{c: r.get(c) for c in columns} for r in rows]).with_columns(
        pl.lit(base_year).alias("base_year")
    )


def money(value: float | None) -> str:
    if value is None:
        return "missing"
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(value) >= limit:
            return f"${value / limit:,.1f}{suffix}"
    return f"${value:,.0f}"


def component_text(row: Mapping[str, Any], name: str) -> str:
    """The raw value behind one component, as the terminal and the report show it."""
    if name == "market_size":
        return money(row["market_size_usd"])
    if name == "growth":
        if row["growth_cagr"] is None:
            return f"missing ({row['growth_status']})"
        return f"{row['growth_cagr']:+.1%}/yr"
    if name == "diversification":
        if row["diversification_driver"] == "share shift":
            return f"{row['top_gainer']} {row['top_gain_pp']:+.1f}pp"
        return "missing" if row["hhi"] is None else f"HHI {row['hhi']:,.0f}"
    return "no data" if row["price_spread"] is None else f"{row['price_spread']:.2f}x"


def explain(
    r: Mapping[str, Any],
    weights: Mapping[str, float],
    base_year: int,
    growth_window: int,
    gain_window: int,
    n_lines: int,
) -> str:
    """One plain sentence: the raw numbers, the strongest and weakest component, data quality."""
    facts = [f"{money(r['market_size_usd'])} of imports in {base_year}"]
    if r["growth_cagr"] is not None:
        growth = (
            f"{r['growth_cagr']:+.1%} a year in value over {base_year - growth_window}-{base_year}"
        )
        if r["volume_cagr"] is not None:
            growth += f" (volume {r['volume_cagr']:+.1%}, UNSD estimate)"
        facts.append(growth)
    else:
        facts.append(f"no {growth_window}-year growth ({r['growth_status']})")
    if r["diversification_driver"] == "share shift" and r["top_gain_pp"] is not None:
        facts.append(
            f"{r['top_gainer']} rose from {r['top_gainer_share_before']:.1%} to "
            f"{r['top_gainer_share_now']:.1%} of imports since {base_year - gain_window}"
        )
    elif r["hhi"] is not None:
        facts.append(
            f"supplier concentration HHI {r['hhi']:,.0f} "
            f"(like {r['effective_suppliers']:.1f} equal suppliers)"
        )
    if r["price_spread"] is not None:
        facts.append(
            f"origin prices spread {r['price_spread']:.2f}x "
            "(upper vs lower quartile across origins)"
        )
    else:
        facts.append("no reliable price comparison")
    scored = {k: r[f"{k}_score"] for k in COMPONENTS if r[f"{k}_score"] is not None}
    weighted = {k: v for k, v in scored.items() if weights[k] > 0}
    parts = [f"Rank {r['rank']} of {n_lines}: " + "; ".join(facts) + "."]
    if weighted:
        strongest = max(weighted, key=lambda k: weighted[k])
        weakest = min(weighted, key=lambda k: weighted[k])
        parts.append(
            f"Strongest: {COMPONENT_LABELS[strongest]}. Weakest: {COMPONENT_LABELS[weakest]}."
        )
    if r["missing_components"]:
        missing = ", ".join(COMPONENT_LABELS[k] for k in r["missing_components"])
        parts.append(f"Scored without {missing}.")
    quality = r["data_quality"] or "unknown"
    note = f"Data quality {quality}"
    if r["data_quality_score"] is not None:
        note += f" ({r['data_quality_score']:.0f}/100)"
    if quality != "good" and r["data_quality_flags"]:
        note += ": " + "; ".join(r["data_quality_flags"])
    parts.append(note + ".")
    if r["demoted"]:
        parts.append("Listed after the other lines because its data quality is poor.")
    return " ".join(parts)
