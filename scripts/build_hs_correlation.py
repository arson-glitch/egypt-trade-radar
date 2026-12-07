# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.28", "openpyxl>=3.1"]
# ///
"""Rebuild src/trade_radar/reference/hs2022_hs2012_correlation.csv from the official UNSD table.

    uv run scripts/build_hs_correlation.py

Source: UN Statistics Division, "HS2022 to HS2012 Correlation and Conversion tables",
https://unstats.un.org/unsd/classifications/Econ. Only the correlation sheet is kept (HS2022 code,
HS2012 code, relationship), unchanged apart from the CSV format.
"""

from __future__ import annotations

import csv
import io
from datetime import date
from pathlib import Path

import httpx
import openpyxl

URL = (
    "https://unstats.un.org/unsd/classifications/Econ/tables/"
    "HS2022toHS2012ConversionAndCorrelationTables.xlsx"
)
SHEET = "HS2022-HS2012 Correlations"
OUT = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "trade_radar"
    / "reference"
    / "hs2022_hs2012_correlation.csv"
)


def main() -> None:
    response = httpx.get(URL, timeout=120, follow_redirects=True)
    response.raise_for_status()
    workbook = openpyxl.load_workbook(io.BytesIO(response.content), read_only=True)
    rows = workbook[SHEET].iter_rows(values_only=True)

    header_seen = False
    records: list[tuple[str, str, str]] = []
    for row in rows:
        if not header_seen:
            header_seen = row[:3] == ("HS 2022", "HS 2012", "Relationship")
            continue
        hs2022, hs2012, relationship = (str(cell).strip() for cell in row[:3])
        if not (hs2022.isdigit() and hs2012.isdigit() and len(hs2022) == len(hs2012) == 6):
            raise SystemExit(f"unexpected row: {row}")
        if relationship not in {"1:1", "1:n", "n:1", "n:n"}:
            raise SystemExit(f"unexpected relationship: {row}")
        records.append((hs2022, hs2012, relationship))
    if not header_seen or not records:
        raise SystemExit("header row not found: has the UNSD file changed?")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="") as handle:
        handle.write(f"# Source: UNSD, {URL}\n")
        handle.write(f"# Sheet: {SHEET}. Retrieved {date.today().isoformat()}.\n")
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["hs2022", "hs2012", "relationship"])
        writer.writerows(sorted(set(records)))
    print(f"wrote {len(set(records))} rows to {OUT}")


if __name__ == "__main__":
    main()
