from __future__ import annotations

import pytest

from trade_radar.hs import (
    Continuity,
    CorrelationRow,
    assess_continuity,
    build_code_index,
    expand_code,
    load_correlation,
)


def _rows(*pairs: tuple[str, str]) -> list[CorrelationRow]:
    return [CorrelationRow(new, old, "x") for new, old in pairs]


def test_one_to_one_is_continuous() -> None:
    rows = _rows(("240311", "240311"), ("240319", "240319"))
    result = assess_continuity("240311", rows)
    assert result.status is Continuity.CONTINUOUS
    assert result.hs2012_codes == result.hs2022_codes == ("240311",)


def test_split_inside_a_heading_is_continuous_at_heading_level() -> None:
    rows = _rows(("150920", "150910"), ("150930", "150910"), ("150990", "150990"))
    assert assess_continuity("1509", rows).status is Continuity.CONTINUOUS
    # ...but the 6-digit codes themselves cannot be joined.
    old = assess_continuity("150910", rows)
    assert old.status is Continuity.BREAK
    assert old.outside_codes == ("150920", "150930")
    assert assess_continuity("150920", rows).status is Continuity.BREAK


def test_links_only_to_display_and_ewaste_headings_are_a_minor_break() -> None:
    rows = _rows(("870830", "870830"), ("852411", "870830"), ("852990", "870830"))
    result = assess_continuity("870830", rows)
    assert result.status is Continuity.MINOR_BREAK
    assert result.outside_codes == ("852411", "852990")


def test_other_cross_heading_links_are_a_break() -> None:
    rows = _rows(("240311", "240311"), ("240411", "240399"), ("240399", "240399"))
    assert assess_continuity("2403", rows).status is Continuity.BREAK
    rows = _rows(("870830", "870830"), ("870899", "870830"))
    assert assess_continuity("870830", rows).status is Continuity.BREAK


def test_unknown_code_is_an_error() -> None:
    with pytest.raises(ValueError, match="not in the HS2022-HS2012"):
        assess_continuity("9999", _rows(("010121", "010121")))


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("2401", Continuity.CONTINUOUS),
        ("240311", Continuity.CONTINUOUS),
        ("1509", Continuity.CONTINUOUS),
        ("150910", Continuity.BREAK),
        ("150990", Continuity.CONTINUOUS),
        ("4010", Continuity.CONTINUOUS),
        ("870830", Continuity.MINOR_BREAK),
        ("841330", Continuity.MINOR_BREAK),
    ],
)
def test_shipped_unsd_table(code: str, expected: Continuity) -> None:
    assert assess_continuity(code, load_correlation()).status is expected


def test_expand_heading_uses_both_versions() -> None:
    assert expand_code("1509", load_correlation()) == (
        "1509",
        "150910",
        "150920",
        "150930",
        "150940",
        "150990",
    )
    assert expand_code("240311", load_correlation()) == ("240311",)


def test_code_index_maps_children_to_their_watchlist_code() -> None:
    index = build_code_index([("Olive oil", ["1509"]), ("Brakes", ["870830"])], load_correlation())
    assert index["150910"].watchlist_code == "1509"
    assert index["150910"].code_continuity is Continuity.BREAK
    assert index["150910"].watchlist_code_continuity is Continuity.CONTINUOUS
    assert index["870830"].watchlist_code_continuity is Continuity.MINOR_BREAK


def test_code_index_refuses_double_membership() -> None:
    with pytest.raises(ValueError, match="more than one"):
        build_code_index([("A", ["1509"]), ("B", ["150990"])], load_correlation())
