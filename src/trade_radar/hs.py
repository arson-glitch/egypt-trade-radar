"""HS nomenclature helpers: code hierarchy, and series continuity across HS2012 and HS2022.

Egypt reported its imports in HS2012 for 2014-2021 and in HS2022 from 2022. A series for an HS code
can only be joined across that boundary if the code covers the same goods in both versions. That is
decided here from the official UNSD HS2022-HS2012 correlation table, never by assuming.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from importlib import resources

CORRELATION_FILE = "hs2022_hs2012_correlation.csv"

# HS2022 created headings 8524 (flat-panel display modules, parts in 8529.90) and 8549 (electrical
# and electronic waste) from small slices of many headings. The correlation table therefore links
# many machinery and vehicle-part codes to 8524xx, 852990 and 8549xx though little trade moved.
# A series whose only cross-boundary links go there is joined and flagged as a minor break.
_MINOR_PREFIXES = ("8524", "852990", "8549")


class Continuity(StrEnum):
    CONTINUOUS = "continuous"
    MINOR_BREAK = "minor_break"
    BREAK = "break"


@dataclass(frozen=True)
class CorrelationRow:
    hs2022: str
    hs2012: str
    relationship: str


@dataclass(frozen=True)
class ContinuityResult:
    code: str
    status: Continuity
    hs2012_codes: tuple[str, ...]
    hs2022_codes: tuple[str, ...]
    outside_codes: tuple[str, ...]
    note: str


@cache
def load_correlation() -> tuple[CorrelationRow, ...]:
    """The shipped UNSD correlation table (built by scripts/build_hs_correlation.py)."""
    text = resources.files("trade_radar.reference").joinpath(CORRELATION_FILE).read_text("utf-8")
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    rows = tuple(
        CorrelationRow(r["hs2022"], r["hs2012"], r["relationship"]) for r in csv.DictReader(lines)
    )
    if not rows:
        raise RuntimeError(f"{CORRELATION_FILE} is empty")
    return rows


def assess_continuity(code: str, rows: Sequence[CorrelationRow]) -> ContinuityResult:
    """Can the series for ``code`` (4 or 6 digits) be joined across HS2012 and HS2022?

    Collect every 6-digit code under ``code`` in each version, then look for correlation links that
    cross the boundary of ``code`` (goods moving in or out). No crossing links: continuous.
    Only links to the HS2022 display-module and e-waste headings: minor break. Anything else: break.
    """
    hs2012 = tuple(sorted({r.hs2012 for r in rows if r.hs2012.startswith(code)}))
    hs2022 = tuple(sorted({r.hs2022 for r in rows if r.hs2022.startswith(code)}))
    if not hs2012 and not hs2022:
        raise ValueError(f"HS code {code} is not in the HS2022-HS2012 correlation table")
    outside = tuple(
        sorted(
            {
                r.hs2012 if r.hs2022.startswith(code) else r.hs2022
                for r in rows
                if r.hs2022.startswith(code) != r.hs2012.startswith(code)
            }
        )
    )
    if not outside:
        status, note = Continuity.CONTINUOUS, "same goods in HS2012 and HS2022"
    elif all(other.startswith(_MINOR_PREFIXES) for other in outside):
        status = Continuity.MINOR_BREAK
        note = "HS2022 moved small slices to new headings 8524/8549 (display modules, e-waste)"
    else:
        status = Continuity.BREAK
        shown = ", ".join(outside[:6]) + (", ..." if len(outside) > 6 else "")
        note = f"goods move between {code} and {shown} at the HS2012/HS2022 switch"
    return ContinuityResult(code, status, hs2012, hs2022, outside, note)


def expand_code(code: str, rows: Sequence[CorrelationRow]) -> tuple[str, ...]:
    """A 4-digit heading plus its 6-digit codes in HS2012 and HS2022; a 6-digit code alone."""
    if len(code) == 6:
        return (code,)
    result = assess_continuity(code, rows)
    return (code, *sorted(set(result.hs2012_codes) | set(result.hs2022_codes)))


@dataclass(frozen=True)
class CodeInfo:
    """Where one requested HS code sits in the watchlist, and how comparable its series is."""

    hs_code: str
    watchlist_code: str
    product_line: str
    code_continuity: Continuity
    watchlist_code_continuity: Continuity


def build_code_index(
    products: Iterable[tuple[str, Sequence[str]]], rows: Sequence[CorrelationRow]
) -> dict[str, CodeInfo]:
    """Map every code to request (watchlist codes and their children) to its watchlist context."""
    index: dict[str, CodeInfo] = {}
    for line, codes in products:
        for watch_code in codes:
            parent_status = assess_continuity(watch_code, rows).status
            for code in expand_code(watch_code, rows):
                if code in index:
                    raise ValueError(f"HS code {code} belongs to more than one watchlist entry")
                index[code] = CodeInfo(
                    hs_code=code,
                    watchlist_code=watch_code,
                    product_line=line,
                    code_continuity=assess_continuity(code, rows).status,
                    watchlist_code_continuity=parent_status,
                )
    return index
