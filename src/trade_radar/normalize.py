"""Raw cached Comtrade records -> the normalized ``TRADE_FLOWS`` table.

Rules (also in docs/METHOD.md):

* **Origin.** In the ``reported`` view (Egypt's imports) the supplier is the partner. In the
  ``mirror`` view (partners' exports to Egypt) the supplier is the reporter.
* **Weights.** A net weight of 0 or less is "not reported", so it becomes null, never zero. Usable
  kilograms come from the net weight, or else from the reported quantity when its unit is kg
  (Comtrade unit code 8). Otherwise kg is null. ``kg_estimated`` carries Comtrade's own flag.
* **Quantities** in other units are kept as reported (with their unit) and never converted.
* **Value basis.** ``CIF`` or ``FOB`` when the primary value equals that field, else ``unknown``.
* Nothing is filled in: missing stays null.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum

import polars as pl

from trade_radar.cache import CacheKey, RawCache
from trade_radar.hs import CodeInfo
from trade_radar.schemas import (
    RAW_COMTRADE_DTYPES,
    TRADE_FLOWS,
    TRADE_FLOWS_DTYPES,
    empty_frame,
    validate,
)
from trade_radar.sources import comtrade
from trade_radar.sources.base import SourceSchemaError

KG_UNIT_CODE = 8
NO_UNIT_CODE = -1


class View(StrEnum):
    REPORTED = "reported"
    MIRROR = "mirror"


def load_cached(cache: RawCache, keys: Iterable[CacheKey]) -> pl.DataFrame:
    """Concatenate cache entries, tagging each row with when and how it was fetched."""
    frames = []
    for key in keys:
        meta = cache.read_meta(key)
        frames.append(
            cache.read(key).with_columns(
                pl.lit(meta.fetched_at, dtype=pl.Datetime("us", "UTC")).alias("fetched_at"),
                pl.lit(meta.endpoint).alias("endpoint"),
            )
        )
    if not frames:
        return empty_frame(
            {**RAW_COMTRADE_DTYPES, "fetched_at": pl.Datetime("us", "UTC"), "endpoint": pl.String()}
        )
    return pl.concat(frames, how="vertical")


def _code_frame(code_index: Mapping[str, CodeInfo]) -> pl.DataFrame:
    return pl.DataFrame(
        [
            {
                "cmd_code": info.hs_code,
                "watchlist_code": info.watchlist_code,
                "product_line": info.product_line,
                "code_continuity": str(info.code_continuity),
                "watchlist_code_continuity": str(info.watchlist_code_continuity),
            }
            for info in code_index.values()
        ],
        schema={
            "cmd_code": pl.String(),
            "watchlist_code": pl.String(),
            "product_line": pl.String(),
            "code_continuity": pl.String(),
            "watchlist_code_continuity": pl.String(),
        },
    )


def _matches(value: pl.Expr) -> pl.Expr:
    primary = pl.col("primary_value")
    tolerance = pl.max_horizontal(pl.lit(1.0), primary.abs() * 1e-6)
    return value.is_not_null() & ((value - primary).abs() <= tolerance)


def normalize_comtrade(
    raw: pl.DataFrame, view: View, code_index: Mapping[str, CodeInfo]
) -> pl.DataFrame:
    """Normalize one view's raw rows (from :func:`load_cached`) into ``TRADE_FLOWS``."""
    unknown = set(raw.get_column("cmd_code").unique().to_list()) - set(code_index)
    if unknown:
        raise SourceSchemaError(
            comtrade.SOURCE, "cmd_code", f"codes not on the watchlist: {sorted(unknown)}"
        )
    joined = raw.join(_code_frame(code_index), on="cmd_code", how="left", validate="m:1")

    reported = view is View.REPORTED
    origin_code = pl.col("partner_code") if reported else pl.col("reporter_code")
    origin_iso = pl.col("partner_iso") if reported else pl.col("reporter_iso")
    origin_name = pl.col("partner_desc") if reported else pl.col("reporter_desc")
    net_weight = pl.when(pl.col("net_wgt") > 0).then(pl.col("net_wgt"))
    qty_in_kg = (pl.col("qty_unit_code") == KG_UNIT_CODE) & (pl.col("qty") > 0)
    has_weight = pl.col("net_wgt") > 0
    has_unit = (pl.col("qty_unit_code") != NO_UNIT_CODE) & (pl.col("qty") > 0)

    flows = joined.select(
        pl.lit("comtrade").alias("source"),
        pl.lit(str(view)).alias("view"),
        pl.col("ref_year").alias("year"),
        "reporter_code",
        pl.col("reporter_iso").alias("reporter_iso3"),
        "partner_code",
        pl.col("partner_iso").alias("partner_iso3"),
        pl.col("flow_code").alias("flow"),
        origin_code.alias("origin_code"),
        origin_iso.alias("origin_iso3"),
        origin_name.alias("origin_name"),
        ((pl.col("partner_code") == 0) if reported else pl.lit(False)).alias("is_world"),
        pl.col("cmd_code").alias("hs_code"),
        pl.col("cmd_code").str.len_chars().cast(pl.Int64).alias("hs_level"),
        pl.col("classification_code").alias("hs_version"),
        pl.col("cmd_desc").alias("hs_description"),
        "watchlist_code",
        "product_line",
        "code_continuity",
        "watchlist_code_continuity",
        pl.col("primary_value").alias("value_usd"),
        pl.when(_matches(pl.col("cifvalue")))
        .then(pl.lit("CIF"))
        .when(_matches(pl.col("fobvalue")))
        .then(pl.lit("FOB"))
        .otherwise(pl.lit("unknown"))
        .alias("value_basis"),
        net_weight.alias("net_weight_kg"),
        pl.when(has_weight).then(pl.col("net_wgt")).when(qty_in_kg).then(pl.col("qty")).alias("kg"),
        pl.when(has_weight)
        .then(pl.lit("net_weight"))
        .when(qty_in_kg)
        .then(pl.lit("quantity_kg"))
        .alias("kg_source"),
        pl.when(has_weight)
        .then(pl.col("is_net_wgt_estimated"))
        .when(qty_in_kg)
        .then(pl.col("is_qty_estimated"))
        .alias("kg_estimated"),
        pl.when(has_unit).then(pl.col("qty")).alias("qty"),
        pl.when(has_unit).then(pl.col("qty_unit_abbr")).alias("qty_unit"),
        pl.col("is_qty_estimated").alias("qty_estimated"),
        "is_reported",
        "is_aggregate",
        "fetched_at",
        "endpoint",
    )
    flows = flows.cast(pl.Schema(TRADE_FLOWS_DTYPES))
    return validate(flows, TRADE_FLOWS, comtrade.SOURCE)
