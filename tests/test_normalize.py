from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import polars as pl
import pytest

from conftest import fixture_json, make_record
from trade_radar.hs import build_code_index, load_correlation
from trade_radar.normalize import View, normalize_comtrade
from trade_radar.sources.base import SourceSchemaError
from trade_radar.sources.comtrade import parse_trade, records_to_frame

INDEX = build_code_index(
    [("Moassel", ["240311"]), ("Olive oil", ["1509"]), ("Belts", ["4010"])], load_correlation()
)


def _raw(records: list[dict[str, Any]]) -> pl.DataFrame:
    frame = records_to_frame(parse_trade({"data": records}, max_records=1000))
    return frame.with_columns(
        pl.lit(datetime(2026, 12, 7, tzinfo=UTC), dtype=pl.Datetime("us", "UTC")).alias(
            "fetched_at"
        ),
        pl.lit("data").alias("endpoint"),
    )


def _one(view: View = View.REPORTED, **overrides: Any) -> dict[str, Any]:
    flows = normalize_comtrade(_raw([make_record(**overrides)]), view, INDEX)
    assert flows.height == 1
    row: dict[str, Any] = flows.row(0, named=True)
    return row


def test_reported_view_origin_is_partner() -> None:
    row = _one()
    assert (row["origin_code"], row["origin_iso3"], row["is_world"]) == (400, "JOR", False)
    assert row["watchlist_code"] == "240311"
    assert row["product_line"] == "Moassel"
    assert row["value_basis"] == "CIF"
    assert (row["kg"], row["kg_source"], row["kg_estimated"]) == (100.0, "net_weight", False)


def test_world_partner_is_flagged() -> None:
    assert _one(partnerCode=0, partnerISO="W00", partnerDesc="World")["is_world"] is True


def test_mirror_view_origin_is_reporter() -> None:
    row = _one(
        View.MIRROR,
        reporterCode=792,
        reporterISO="TUR",
        reporterDesc="Türkiye",
        partnerCode=818,
        partnerISO="EGY",
        flowCode="X",
        cifvalue=None,
        fobvalue=1000.0,
    )
    assert (row["origin_code"], row["origin_iso3"], row["is_world"]) == (792, "TUR", False)
    assert row["value_basis"] == "FOB"


def test_zero_weight_is_missing_not_zero() -> None:
    row = _one(netWgt=0.0, qty=0.0, qtyUnitCode=-1, qtyUnitAbbr="N/A")
    assert row["net_weight_kg"] is None
    assert row["kg"] is None
    assert row["kg_source"] is None
    assert row["kg_estimated"] is None
    assert row["qty"] is None
    assert row["qty_unit"] is None
    assert row["value_usd"] == 1000.0  # value is kept


def test_quantity_in_kg_backs_up_a_missing_net_weight() -> None:
    row = _one(netWgt=None, qty=250.0, qtyUnitCode=8, isQtyEstimated=True)
    assert row["net_weight_kg"] is None
    assert (row["kg"], row["kg_source"], row["kg_estimated"]) == (250.0, "quantity_kg", True)


def test_quantity_in_other_units_is_kept_but_never_converted() -> None:
    row = _one(netWgt=None, qty=12.0, qtyUnitCode=5, qtyUnitAbbr="u")
    assert row["kg"] is None
    assert (row["qty"], row["qty_unit"]) == (12.0, "u")


def test_value_basis_unknown_when_neither_matches() -> None:
    assert _one(cifvalue=None, fobvalue=None)["value_basis"] == "unknown"
    assert _one(cifvalue=900.0)["value_basis"] == "unknown"


def test_codes_off_the_watchlist_are_refused() -> None:
    with pytest.raises(SourceSchemaError) as excinfo:
        normalize_comtrade(_raw([make_record(cmdCode="0901")]), View.REPORTED, INDEX)
    assert excinfo.value.field == "cmd_code"


def test_negative_value_fails_raw_validation() -> None:
    with pytest.raises(SourceSchemaError) as excinfo:
        _raw([make_record(primaryValue=-5.0)])
    assert excinfo.value.source == "comtrade"
    assert excinfo.value.field == "primary_value"


def test_recorded_zero_weight_year_for_belts() -> None:
    raw = _raw(fixture_json("comtrade/trade_reported_4010_2015_world.json")["data"])
    row = normalize_comtrade(raw, View.REPORTED, INDEX).row(0, named=True)
    assert row["value_usd"] > 0
    assert row["kg"] is None


def test_recorded_2024_moassel_has_no_weights() -> None:
    raw = _raw(fixture_json("comtrade/trade_reported_240311_2024.json")["data"])
    flows = normalize_comtrade(raw, View.REPORTED, INDEX)
    assert flows.height > 0
    assert flows.get_column("kg").null_count() == flows.height


def test_recorded_olive_oil_split_is_labelled() -> None:
    records = (
        fixture_json("comtrade/trade_reported_1509_2021.json")["data"]
        + fixture_json("comtrade/trade_reported_1509_2022.json")["data"]
    )
    flows = normalize_comtrade(_raw(records), View.REPORTED, INDEX)
    by_code = dict(
        flows.group_by("hs_code")
        .agg(pl.col("code_continuity").first(), pl.col("year").unique().sort())
        .select("hs_code", pl.struct("code_continuity", "year"))
        .iter_rows()
    )
    assert by_code["1509"]["code_continuity"] == "continuous"
    assert by_code["1509"]["year"] == [2021, 2022]
    assert by_code["150910"] == {"code_continuity": "break", "year": [2021]}
    assert by_code["150920"] == {"code_continuity": "break", "year": [2022]}
    assert set(flows.get_column("hs_version")) == {"H4", "H6"}
