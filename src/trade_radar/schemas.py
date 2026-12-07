"""Dataframe schemas. Every frame that is cached or handed to the next stage is validated here.

* ``RAW_COMTRADE``: Comtrade records exactly as received (after field-level checks), one row per
  reporter x partner x flow x year x HS code. Stored in the raw cache.
* ``TRADE_FLOWS``: the single normalized trade-flow table every source maps into.
"""

from __future__ import annotations

from collections.abc import Mapping

import pandera.polars as pa
import polars as pl
from pandera.errors import SchemaError, SchemaErrors

from trade_radar.sources.base import SourceSchemaError

RAW_COMTRADE_DTYPES: Mapping[str, pl.DataType] = {
    "ref_year": pl.Int64(),
    "reporter_code": pl.Int64(),
    "reporter_iso": pl.String(),
    "reporter_desc": pl.String(),
    "flow_code": pl.String(),
    "partner_code": pl.Int64(),
    "partner_iso": pl.String(),
    "partner_desc": pl.String(),
    "classification_code": pl.String(),
    "is_original_classification": pl.Boolean(),
    "cmd_code": pl.String(),
    "cmd_desc": pl.String(),
    "qty_unit_code": pl.Int64(),
    "qty_unit_abbr": pl.String(),
    "qty": pl.Float64(),
    "is_qty_estimated": pl.Boolean(),
    "net_wgt": pl.Float64(),
    "is_net_wgt_estimated": pl.Boolean(),
    "cifvalue": pl.Float64(),
    "fobvalue": pl.Float64(),
    "primary_value": pl.Float64(),
    "is_reported": pl.Boolean(),
    "is_aggregate": pl.Boolean(),
}

_NULLABLE_RAW = {
    "reporter_iso",
    "reporter_desc",
    "partner_iso",
    "partner_desc",
    "cmd_desc",
    "qty_unit_abbr",
    "qty",
    "net_wgt",
    "cifvalue",
    "fobvalue",
}

_RAW_CHECKS: Mapping[str, list[pa.Check]] = {
    "cmd_code": [pa.Check.str_matches(r"^\d{4}(\d{2})?$")],
    "flow_code": [pa.Check.isin(["M", "X"])],
    "classification_code": [pa.Check.str_matches(r"^H\d$")],
    "primary_value": [pa.Check.ge(0)],
}

RAW_COMTRADE = pa.DataFrameSchema(
    {
        name: pa.Column(dtype, nullable=name in _NULLABLE_RAW, checks=_RAW_CHECKS.get(name, []))
        for name, dtype in RAW_COMTRADE_DTYPES.items()
    },
    unique=["reporter_code", "partner_code", "flow_code", "ref_year", "cmd_code"],
    strict=True,
    name="raw_comtrade",
)

TRADE_FLOWS_DTYPES: Mapping[str, pl.DataType] = {
    "source": pl.String(),
    "view": pl.String(),
    "year": pl.Int64(),
    "reporter_code": pl.Int64(),
    "reporter_iso3": pl.String(),
    "partner_code": pl.Int64(),
    "partner_iso3": pl.String(),
    "flow": pl.String(),
    "origin_code": pl.Int64(),
    "origin_iso3": pl.String(),
    "origin_name": pl.String(),
    "is_world": pl.Boolean(),
    "hs_code": pl.String(),
    "hs_level": pl.Int64(),
    "hs_version": pl.String(),
    "hs_description": pl.String(),
    "watchlist_code": pl.String(),
    "product_line": pl.String(),
    "code_continuity": pl.String(),
    "watchlist_code_continuity": pl.String(),
    "value_usd": pl.Float64(),
    "value_basis": pl.String(),
    "net_weight_kg": pl.Float64(),
    "kg": pl.Float64(),
    "kg_source": pl.String(),
    "kg_estimated": pl.Boolean(),
    "qty": pl.Float64(),
    "qty_unit": pl.String(),
    "qty_estimated": pl.Boolean(),
    "is_reported": pl.Boolean(),
    "is_aggregate": pl.Boolean(),
    "fetched_at": pl.Datetime("us", "UTC"),
    "endpoint": pl.String(),
}

_NULLABLE_FLOWS = {
    "reporter_iso3",
    "partner_iso3",
    "origin_iso3",
    "origin_name",
    "hs_description",
    "net_weight_kg",
    "kg",
    "kg_source",
    "kg_estimated",
    "qty",
    "qty_unit",
}

_FLOW_CHECKS: Mapping[str, list[pa.Check]] = {
    "source": [pa.Check.isin(["comtrade"])],
    "view": [pa.Check.isin(["reported", "mirror"])],
    "flow": [pa.Check.isin(["M", "X"])],
    "hs_level": [pa.Check.isin([4, 6])],
    "hs_version": [pa.Check.str_matches(r"^H\d$")],
    "code_continuity": [pa.Check.isin(["continuous", "minor_break", "break"])],
    "watchlist_code_continuity": [pa.Check.isin(["continuous", "minor_break", "break"])],
    "value_usd": [pa.Check.ge(0)],
    "value_basis": [pa.Check.isin(["CIF", "FOB", "unknown"])],
    "net_weight_kg": [pa.Check.gt(0)],
    "kg": [pa.Check.gt(0)],
    "kg_source": [pa.Check.isin(["net_weight", "quantity_kg"])],
    "endpoint": [pa.Check.isin(["data", "preview"])],
}

TRADE_FLOWS = pa.DataFrameSchema(
    {
        name: pa.Column(dtype, nullable=name in _NULLABLE_FLOWS, checks=_FLOW_CHECKS.get(name, []))
        for name, dtype in TRADE_FLOWS_DTYPES.items()
    },
    unique=["view", "reporter_code", "partner_code", "flow", "year", "hs_code"],
    strict=True,
    name="trade_flows",
)


def empty_frame(dtypes: Mapping[str, pl.DataType]) -> pl.DataFrame:
    return pl.DataFrame(schema=dict(dtypes))


def validate(frame: pl.DataFrame, schema: pa.DataFrameSchema, source: str) -> pl.DataFrame:
    """Validate ``frame``; on failure raise :class:`SourceSchemaError` naming source and field."""
    try:
        validated: pl.DataFrame = schema.validate(frame)
    except (SchemaError, SchemaErrors) as exc:
        column = getattr(exc, "column_name", None) or f"<{schema.name}>"
        message = " ".join(str(exc).split())[:300]
        raise SourceSchemaError(source, str(column), message) from exc
    return validated
