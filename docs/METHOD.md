# Method

> Phase 1 draft. Data handling rules are settled. Metric definitions (growth, shares, unit
> values, HHI, mirror gap, data quality, opportunity score) are completed in Phase 2, each with a
> formula, a worked example and its caveats.

## Ground rules

1. **No number is invented.** Missing data stays `null` and is shown as "missing" in tables and
   reports. Nothing is interpolated, carried forward or filled with zero.
2. **Every number traces back** to a cached official response (source, query, release date) and a
   metric defined in this document.
3. **Unreliable is labelled.** Estimated weights, missing quantities, revised data and HS breaks
   are flagged next to the number they affect.

## HS revisions

Egypt reported its imports in **HS2012 for 2014-2021** and **HS2022 from 2022**. It never used
HS2017. Every series for 2015 onward therefore crosses one revision, between 2021 and 2022.

Rules, using the UNSD HS2022→HS2012 correlation table:

| Relationship of a watchlist code | Treatment |
|---|---|
| 1:1 (same content in both versions) | Join the series. No flag. |
| n:1 where the other HS2022 targets are only the new headings 8524 (display modules) or 8549 (e-waste) | Join the series and mark it "minor technical break 2021/2022". |
| Code split in HS2022 (e.g. 150910 → 150920/30/40) | Never join at 6 digits. Use the 4-digit heading, which is continuous, or show two separate series with a break. |
| Anything else | Not joined. The series is shown with a break, and the code is flagged in the report. |

The relationship for each watchlist code is listed in [WATCHLIST_REVIEW.md](WATCHLIST_REVIEW.md).

## Two views of the same trade

| View | Query | Supplier ("origin") | Value basis |
|---|---|---|---|
| `reported` | Egypt (818) reports its imports (flow M) from every partner | the partner | usually CIF |
| `mirror` | every other country reports its exports (flow X) to Egypt | the reporter | usually FOB |

The `reported` view includes a **World** row (`is_world = true`). It is Egypt's own total, used
as a check on the sum of partners and never added to them. Some of the gap between the two views
is expected, because CIF includes freight and insurance.

## Normalization rules (`src/trade_radar/normalize.py`)

- **Weights.** A net weight of 0 or less is "not reported" and becomes null, never 0 kg.
- **Usable kg** (`kg`) is the net weight if present. Otherwise it is the reported quantity when
  its unit is kg (Comtrade unit 8). Otherwise it is null. `kg_source` says which one was used, and
  `kg_estimated` carries Comtrade's own estimation flag for it.
- **Other quantities** (items, litres, ...) are kept with their unit and never converted to kg.
- **Value basis** is `CIF` or `FOB` when the primary value equals that field (within $1 or
  1 ppm), and `unknown` otherwise.
- **Watchlist mapping.** Every row is tagged with its watchlist code and product line. A 6-digit
  row under a 4-digit heading keeps both: its own `hs_code` and the `watchlist_code`.
  Heading-level rows and 6-digit rows are never added together.
- Codes that are not on the watchlist, rows that break the schema, and responses that might be
  truncated are errors. They are never silently dropped.

## Continuity labels

Each row carries `code_continuity` (for its own HS code) and `watchlist_code_continuity`, which
take the values `continuous`, `minor_break` or `break`, following the table above. They are
computed in `src/trade_radar/hs.py` from the UNSD table shipped in
`src/trade_radar/reference/` (rebuilt by `scripts/build_hs_correlation.py`).

## Cache and revisions

Each (source, reporter, partner, HS code, year, flow) is cached once, including empty answers.
Comtrade re-releases past years, so every Egypt-reported cache entry stores the release date it
was fetched under. `radar fetch` warns when Comtrade has released a newer version and refreshes
only with `--force`. Mirror entries cover many reporters with different release dates, so they
store the fetch time only.

## Rules fixed by the Phase 1 data checks (applied in Phase 2)

- **Totals come from the watchlist code's own rows**, never from summing 6-digit children. Children
  can fall short of their heading (olive oil 2022-2024). Analysis at 6-digit level states the
  share of the heading's value that the children cover.
- **kg coverage is measured on partner rows.** A World row without kg does not mean the partners
  lack it, and partner kg is never summed to fill a World figure. The same holds across levels: a
  4-digit heading row can lack kg while its 6-digit rows have it (4010 and 3302 did), and 6-digit
  kg is never summed into the heading.
- **Non-country origins** ("... nes" areas, "Bunkers", "Areas, nes") stay in totals but are never
  ranked as suppliers. They are shown as "unallocated".
- **The latest mirror years are incomplete** (fewer reporters). Mirror gaps for those years are
  marked provisional.

## Units

- Comtrade values are USD. Egypt's imports are valued CIF and partners' exports FOB.
- Weights are net kg. Supplementary quantities are used only where the unit is stated and
  convertible.
- Eurostat values are EUR and quantities are in 100 kg. Conversion rules are set in Phase 4.
