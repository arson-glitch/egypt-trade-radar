# Method

> Phase 3. Data handling rules and every metric are defined here, each with a formula, a worked
> example and its caveats. The worked examples are also unit tests (`tests/test_metrics.py`,
> `tests/test_rank.py`). The last sections say how the report presents them (`tests/test_report.py`).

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
- **Egypt's own weights cannot price anything** (found at the start of Phase 2). UNSD estimated
  every Egypt-reported weight from its value with one standard unit value per HS code and year.
  In all 385 Egypt-reported 6-digit code-years, $/kg differs by less than 1% between origins (brakes
  870830 in 2023: all 48 origins at $9.30/kg). Partners' own export data for the same code and year
  ranges from $2.19/kg (Turkey) to $20.78/kg (Czechia). **Prices per origin therefore come from
  the mirror view only**, and are FOB export prices, not landed (CIF) prices. Egypt-reported kg
  are still shown as volumes, labelled "UNSD estimate".

## Metrics (`src/trade_radar/metrics.py`)

All metric functions are pure: data in, tables out. `radar metrics` writes every table to
`outputs/tables/*.parquet`.

### Series, base year and windows

- A **series** is either one HS code (`series_level = "code"`: every watchlist code and every
  6-digit code under a 4-digit watchlist heading) or one product line (`series_level = "line"`).
  A line adds up its watchlist codes' own rows, never their children (see the rules above).
- The **base year T** is the latest year Egypt has reported (`years.end: latest`), or the fixed
  `years.end`. **Windows** are `analysis.growth_windows` (3 and 5 years): T is compared with T-3
  and T-5.
- A window **crosses the HS revision** when it starts before and ends on or after the first
  HS2022 year (2022, read from Comtrade's availability list). A series labelled `break` gets no
  value over such a window (`hs_break`). One labelled `minor_break` gets a value with the flag
  `minor_break`. A line takes the worst label of its watchlist codes.
- **Countries vs unallocated areas.** Comtrade partner codes that are not countries are kept in
  totals but never ranked as suppliers: World (0), Bunkers (837), Free Zones (838), Special
  Categories (839), Neutral Zone (536) and every "..., nes" area (129, 221, 290, 471, 472, 473,
  490, 492, 527, 568, 577, 636, 637, 697, 879, 899). List checked against Comtrade's
  `partnerAreas.json` on 2026-12-07. "Other Asia, nes" (490) is generally understood to carry
  Taiwan's trade, which Comtrade does not show separately. It is not relabelled here.
- **Provisional partner years.** Comtrade's availability list (all reporters, one public call per
  `radar fetch`) gives the number of countries that have reported each year. A year is
  provisional when that number is below `analysis.provisional_reporter_share` (0.95) of the median
  over the analysis years. On 2026-12-07: about 170-183 countries a year for 2015-2023, 150 for
  2024 and 131 for 2025, so 2024 and 2025 are provisional.

### Market size and growth (`market_by_year`, `growth`)

- **Value** = Egypt-reported import value from World, USD. For a line it is the sum over its
  watchlist codes, and it is missing if any code has no World row that year.
- **Volume** = Egypt-reported World kg (a UNSD estimate, labelled). Missing if any code lacks kg.
  The partner-reported total (`mirror_value_usd`) is shown next to it for comparison.
- **CAGR over n years** = (V_T / V_{T-n})^(1/n) - 1. Missing if either value is missing or
  V_{T-n} <= 0. Worked example: V_2020 = 100, V_2025 = 161.05 gives 1.6105^(1/5) - 1 = **10.0%**
  a year. The same formula on Egypt's kg gives **volume growth** (`kg_cagr_*`), labelled as a UNSD
  estimate.
- Caveat: values are in current USD. Growth includes price changes and the dollar's moves against
  the exporters' currencies. Volume growth separates the two: cocoa's +25% a year in value over
  2020-2025 is -2.5% a year in volume, so it is a price story.

### Supplier shares (`origin_shares`, `share_changes`)

- **Share** of an origin in a year = its Egypt-reported value / the sum of all partner rows for the
  series that year (unallocated areas included in the denominator).
- **Change in share** over n years = 100 x (share_T - share_{T-n}), in percentage points.
  Comtrade publishes no zero rows, so an origin with no row in a year in which the series has
  imports had **no recorded imports**: its share that year is 0 and it is marked `new_since_Ny`.
  If the series itself has no imports that year, the share is missing, not 0. Worked example:
  20% in 2022 and 35% in 2025 is **+15.0 pp** over 3 years.
- `share_changes` lists every country origin present in T, T-3 or T-5 (so origins that dropped
  out are shown too), ranked by share in T. The top `analysis.top_origins` (10) are marked.

### Concentration (`concentration`)

- **HHI** = sum of squared shares in percent, over **country** origins only, with shares
  recomputed on the allocated (country) value: 0 to 10,000. The unallocated share is reported
  next to it. **Effective number of suppliers** = 10,000 / HHI.
- Worked example: shares 50%, 30%, 20% give 2,500 + 900 + 400 = **3,800**, about 2.6 equal-sized
  suppliers. A single origin gives 10,000 and 1 supplier.
- Reading aid (US merger guidelines, 2023): below 1,000 is unconcentrated, 1,000-1,800 moderately
  concentrated, above 1,800 highly concentrated. Not used in any score.

### Unit values (`unit_values`, `unit_value_summary`)

- From the **mirror view only** (see "Egypt's own weights cannot price anything" above), per HS
  code, year and origin: **unit value** = partner-reported export value / kg, in USD per kg. Most
  partners value exports FOB, so this is a price at the origin's border, before freight and
  insurance to Egypt. `value_basis` records CIF where a partner uses it.
- Status of each origin's unit value: `ok`, `no_kg` (weight missing or zero, or the quantity is in
  a unit that is not kg), or `estimated_kg` (the partner's weight is itself an estimate). Only
  `ok` counts as reliable. The other numbers are kept in the table and marked, never used.
- An origin **counts for the summary** (`in_price_summary`) when its unit value is reliable and
  it supplies at least `analysis.min_origin_share_for_prices` (1%) of the code's partner-reported
  value that year. This keeps sample-sized shipments out. In 2025, 16 of 27 origins of belts
  401031 shipped under a tonne. For belts 401036, the small shippers alone move the spread across
  origins from 1.8x to 7.9x.
- **Summary per code and year**, over the origins that count, each counted once: median, min and
  max unit value, and the quartiles P25 and P75 (linear interpolation, as in spreadsheets).
  **Price spread** = P75 / P25: how far apart the cheaper and dearer suppliers' prices are.
- **Where the volume is bought** (`kg_p25_uv`, `kg_p50_uv`, `kg_p75_uv`): kg-weighted quartiles.
  The kg-weighted q-quantile is the unit value of the first origin, in ascending price order, at
  which the cumulative kg reaches the share q of total kg. It is not used for the spread: when one
  origin ships more than half the volume, it collapses to that origin's price.
- The summary is **reliable** when at least `analysis.min_origins_for_prices` (3) origins count
  and the reliable origins cover at least `thresholds.min_quantity_coverage` (80%) of the
  partner-reported value.
- Worked example: A sells 600 kg at $2/kg, B 300 kg at $3/kg, C 100 kg at $8/kg. Across origins,
  P25 = **$2.50** and P75 = **$5.50**, so the spread is **2.2x**. Median $3.00, min $2.00 (A), max
  $8.00 (C). By volume, cumulative kg shares are 0.6, 0.9 and 1.0, so kg-weighted P25 = P50 =
  $2.00 and P75 = $3.00.
- Caveat: a 4-digit heading mixes products with different prices (green and roasted coffee).
  Read prices per 6-digit code; the ranking uses 6-digit codes only.

### Mirror gap (`mirror_gaps`)

- Per series (watchlist codes and lines), year and **country** origin: R = Egypt-reported imports
  from the origin, M = the origin's reported exports to Egypt.
  **Gap = (R - M) / max(R, M)**, from -1 to +1. Flagged when |gap| > `thresholds.mirror_gap_flag`
  (0.25).
- No row on one side, while that side reported the year, means nothing was recorded: R or M is 0
  and the gap is +1 (`egypt_only`) or -1 (`partner_only`). An origin that did not report to
  Comtrade at all that year has M missing and no gap (`partner_not_reporting`), so it is never
  counted as a mismatch.
- Worked example: R = 120 (CIF), M = 100 (FOB) gives +0.17, not flagged. R = 50, M = 100 gives
  -0.50, flagged.
- Caveat: R is CIF and M is FOB, so a small positive gap is normal. Large gaps can mean
  under-invoicing, re-exports through hubs, misclassification or plain errors. The table flags
  them and does not say which.

### Data quality (`data_quality`)

Per watchlist code and per line, over the 5-year window T-5..T. Three components, each 0 to 1:

| Component | Definition |
|---|---|
| `years` | years with an Egypt-reported value / years in the window |
| `quantity` | partner-reported value with reliable kg / all partner-reported value |
| `mirror` | over origins with a mirror check: sum of max(R, M) where the gap is within the threshold / the same sum over all checked origins |

**Score** = 100 x the weighted mean of the available components (weights in
`data_quality.weights`, equal by default). A component that cannot be computed is left out and
named in the flags. **Grade**: good from `data_quality.good_from` (75), fair from
`data_quality.fair_from` (50), poor below. Flags name every problem in words: missing years, low
kg coverage, mirror mismatches, HS breaks and provisional years.

The table also gives `mirror_total_gap`: the gap between the sums of R and M over the checked
origins. Totals can agree while the split by origin does not. For water pumps, 66% of checked
trade differs by origin, yet the totals differ by 0%. In that case the market size is solid, but
the supplier shares are uncertain.

Worked example: years 6/6 = 1.0, quantity 0.9, mirror 0.6 give 100 x 2.5 / 3 = **83.3, good**.

## Opportunity score (`src/trade_radar/rank.py`)

The score ranks **what to look into**. It does not say what to import.

Per product line, with base year T. Four components, each turned into a **percentile rank among
the watchlist lines**: (rank - 1) / (n - 1), where the smallest value gets 0 and the largest
gets 1, and ties share the average rank. A component that only one line has gets 0.5. Scores are
therefore relative to the watchlist.

| Component | Raw metric | Higher is better because |
|---|---|---|
| `market_size` | Egypt-reported import value in T | a bigger market |
| `growth` | CAGR over `ranking.growth_window` (5) years | a growing market |
| `diversification` | the better of: low HHI in T, or the largest 3-year share gain by a **rising origin** (one with less than `ranking.rising_origin_max_start_share`, 5%, of the line three years earlier) | no lock-in by one supplier, or buyers visibly switching to a new one. An incumbent taking over (Jordan in moassel, 27% to 93%) does not count. |
| `price_spread` | value-weighted mean price spread (P75/P25) of the line's reliable 6-digit codes in T | origins sell at very different prices: room to source better |

**Total** = 100 x sum(weight x component) / sum(weights of the available components). Weights are
in `ranking.weights`. A missing component is named in the flags, never treated as 0. Each
component's **points** (`*_points`) are its part of the total, so the points add up to the score.

Worked example: weights 0.3, 0.3, 0.2, 0.2 and components 1.0, 0.5, 0.75 and missing give
100 x (0.3 + 0.15 + 0.15) / 0.8 = **75**.

Lines with **poor data quality** are listed after all other lines (`ranking.demote_poor_data_quality`),
with their score and the reason shown. Each line gets one sentence that states its raw numbers,
its strongest and weakest component, and its data quality.

## Report (`src/trade_radar/report/`)

`radar report` writes `outputs/report.html` (one self-contained file: plotly.js is inlined, nothing
loads from the internet), `outputs/summary.md` (one page in plain English) and PNG copies of every
chart in `outputs/charts/`. `radar run` does fetch (cached), metrics, rank and report in order.

**Traceability.** The report reads only `outputs/tables/*.parquet` and the watchlist notes. It
selects rows and formats them; it computes no metric of its own. Every fact tile, chart and table
names the file and the filter it comes from, and an appendix lists every table. Two columns were
added to the metric tables for this: `series.description` (Comtrade's latest HS description of each
code) and, in `reporting`, Egypt's HS version, the date Comtrade last released Egypt's data for the
year (`egypt_released`), whether the year starts a new HS version (`hs_break`), and when the
project last fetched it (`fetched_at`). The only sums made in the report are the "Other origins"
bar in the share chart (all origins not named) and the score bar (the points, which add up to the
score by construction).

**Structure.** An overview (the disclaimer, how to read the report, the score chart and the ranked
table with each component's points and raw value and the reason sentence), then one section per
product line in rank order:

| Part | Shows | Table |
|---|---|---|
| Fact tiles | imports in T; growth over each window, with volume; largest supplier; HHI with the reading aid; fastest-rising small supplier; price spread | `growth`, `concentration`, `opportunity` |
| How much Egypt imports | value and weight per year, as **two panels** (never a dual axis). Missing years are empty with a "no data" label. A line marks Egypt's 2022 HS change when the line is affected (`continuity` not `continuous`) | `market_by_year` |
| Who supplies it | each origin's share per year, stacked to 100%. The `report.chart_origins` largest origins in T are named (6 at most: the validated palette has six colours); the rest are one grey "Other origins" bar. Colours follow the origin, not its rank in a year | `origin_shares`, `share_changes` |
| At what price | per 6-digit code, the latest year with a reliable price summary: each counted origin's FOB $/kg (the `report.price_origins` largest), the middle half of origins as a band, the median as a line. Log scale when prices differ more than tenfold. Codes with no reliable year are named under the chart | `unit_values`, `unit_value_summary` |
| Mirror check | the `report.mirror_rows` largest origins in the **mirror year**: the latest year that Egypt reported and partner data is not provisional (2023 on 2026-12-07; the base year if there is none). Flagged gaps are highlighted. A last row gives both totals | `mirror_gaps`, `market_by_year` |
| Data quality | the components and flags, and per-code grades for multi-code lines | `data_quality` |

Every chart has a "Show the numbers" table under it: four of the six palette colours are below 3:1
contrast on white, so colour never carries a value alone. The palette (light mode, slots 1-6 of the
reference categorical palette) passed the colour-vision checks for adjacent series on 2026-12-07.

**The summary** names the `report.summary_lines` highest-ranked lines and the two lowest, each in a
few sentences built from the same tables: imports in T, value and volume growth (and "the growth is
mostly higher prices" when value rises while volume falls), the largest supplier and how
concentrated supply is (HHI below 1,000 / up to 1,800 / above), a rising supplier, the price spread
and the first data-quality flag in plain words. Then the caveats (FOB prices, UNSD weights,
provisional years, how many lines have flagged mirror gaps and the four largest gaps in totals) and
the full ranking.

**PNG export** uses kaleido, which drives an installed Chrome or Chromium. Without one, the HTML and
the summary are still written and the command says why the PNGs were skipped (`--no-png` skips
them on purpose). Libraries checked on 2026-12-07: plotly 7.2.0, kaleido 1.5.2 (needs Chrome),
Jinja2 3.1.6.

## Checking a number by hand

Every Comtrade figure can be checked on the UN Comtrade website without an account (one code and
one year per query). The query is in the link. The old `comtradeplus.un.org/TradeFlow` links now
redirect here:

```
https://comtrade.un.org/en/trade-statistics?freq=A&flow=M&cmd=<HS code>&partner=0&reporter=818&period=<year>&aggregate=NONE&breakdown=PLUS
```

- Egypt's imports from the world: `flow=M`, `reporter=818`, `partner=0`.
- Egypt's imports from one country: `partner=<country code>`, e.g. 156 for China.
- That country's own exports to Egypt (the mirror side): `flow=X`, `reporter=<country code>`,
  `partner=818`.

Checked on 2026-12-07 for brakes (870830) in 2024. The website shows Egypt's imports at
$47,965,018 with an estimated net weight of 5,350,016 kg, and China's exports to Egypt at
$32,533,592 and 11,001,608 kg. These are the figures in `market_by_year`, `mirror_gaps` and
`unit_values`.

## Units

- Comtrade values are USD. Egypt's imports are valued CIF and partners' exports FOB.
- Weights are net kg. Supplementary quantities are used only where the unit is stated and
  convertible.
- Eurostat values are EUR and quantities are in 100 kg. Conversion rules are set in Phase 4.
