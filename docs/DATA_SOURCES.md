# Data sources

Everything here was checked against the live APIs and official documentation on **2026-12-07**.
Re-check before relying on it: limits and endpoints change. Run `uv run radar sources check` for
the current latest periods.

## Summary

| Source | Status | Latest for Egypt (as of 2026-12-07) | Typical lag | Units | Key needed |
|---|---|---|---|---|---|
| UN Comtrade, annual HS | **Primary** | 2025 (HS2022), released 2026-04-15 | ~4 months after year end | USD; net weight kg; supplementary quantity varies | Yes, for the data API (free) |
| UN Comtrade, monthly HS | Available, not used in v1 | 2026-08, released 2026-12-04 | ~3-4 months | as above | Yes (free) |
| Eurostat Comext DS-045409 | Phase 4 | 2026-09 (EU27 exports to Egypt), dataset updated 2026-11-13 | ~6-8 weeks | EUR; quantity in **100 kg** | No |
| CAPMAS | **Not used** | n/a | n/a | n/a | n/a |
| Panjiva, ImportGenius, Volza, ITC Trade Map | Out of scope | n/a | n/a | n/a | n/a |

---

## 1. UN Comtrade

- Portal: <https://comtradeplus.un.org>. API: <https://comtradeapi.un.org>. Key portal:
  <https://comtradedeveloper.un.org>.
- Subscription and limits:
  <https://comtradewiki.azurewebsites.net/?p=78> ("Which subscriptions can I choose from?").
- Licence: <https://uncomtrade.org/docs/policy-on-comtrade-data-use/>, and
  <https://comtradewiki.azurewebsites.net/docs/re-dissemination-of-data/> on what may be shared and
  what counts as transformed data (both re-checked 2026-12-13).

### Endpoints used

| Purpose | Endpoint | Auth |
|---|---|---|
| Data availability (periods, HS version, release dates) | `GET /public/v1/getDA/C/{A\|M}/HS?reporterCode=818` | none |
| Every reporter's annual datasets (`radar fetch`, for mirror gaps and provisional years) | `GET /public/v1/getDA/C/A/HS` (no filter: one call, about 5,500 records, 2.9 MB) | none |
| Key check (`radar sources check`) | `GET /data/v1/getDA/C/A/HS?reporterCode=818` | key |
| Trade data (`radar fetch`) | `GET /data/v1/get/C/A/HS?period=Y&flowCode=…&cmdCode=c1,c2,…&includeDesc=true&breakdownMode=classic&maxRecords=100000` plus `reporterCode` and/or `partnerCode` | key |
| Preview (no key; exploration only) | `GET /public/v1/preview/C/A/HS?...` | none |
| Reference lists | `GET /files/v1/app/reference/{Reporters,partnerAreas,H4,H5,H6,QuantityUnits}.json` | none |

The key goes in the `Ocp-Apim-Subscription-Key` **header**, never in the URL. A missing key
returns HTTP 401 "missing subscription key", and a bad key returns HTTP 401 "invalid subscription
key" (both observed).

### Limits (free "basic individual" account)

| Limit | Value | Source |
|---|---|---|
| Data API calls | **500 per day** | Comtrade wiki, subscriptions page |
| Records per data call | **100,000** | Comtrade wiki |
| Rate | **1 call per second** | Comtrade wiki ("API Rate Limit"). Observed: a 2nd call within ~1 s returns HTTP 429 "Rate limit is exceeded. Try again in N seconds.", even on public endpoints. |
| Preview (anonymous) | 500 records per call; the wiki says 1 period and 1 product per call | Comtrade wiki. Observed: a 2-period call fails with "Maximum number of periods for preview is 1"; a 5-code call works. **2 s gaps still drew HTTP 429; 3 s gaps did not** (2026-12-07), so `--preview` waits 3 s. |

The licence page warns that quotas and rate limits "may be temporarily adjusted". The client
therefore honours `Retry-After` and the "try again in N seconds" message, and fails cleanly if
asked to wait longer than `http.backoff_max_seconds`.

No limit on periods or codes per data call is published. `radar fetch` asks for **one year per call** with up to 50 HS codes (`max_codes_per_call`), always passes `maxRecords`, and **treats a response that reaches `maxRecords` as possibly truncated** (error, nothing cached). The full watchlist (49 codes including the 6-digit children of 4-digit headings) over 2015-2025 takes **22 keyed calls** (11 years x 2 views), well inside 500/day.

**Verified live on 2026-12-07:** the first full keyed run took 22 calls and returned 23,792 records for 2015-2025, both views. It took 56 s with no retries, no page near the cap (largest: 1,379 records), and every record passed schema validation. The keyed endpoint returns the same record format as the preview.

### Egypt (reporter 818): availability and HS versions

From `getDA` on 2026-12-07:

| Years | HS version reported by Egypt |
|---|---|
| 2012-2013 | H3 (HS2007) |
| **2014-2021** | **H4 (HS2012)** |
| **2022-2025** | **H6 (HS2022)** |

**Surprise: Egypt never reported in HS2017 (H5).** It jumped from HS2012 straight to HS2022, so
every watchlist series for 2015-2025 crosses one revision boundary, between 2021 and 2022. See
[WATCHLIST_REVIEW.md](WATCHLIST_REVIEW.md) for how each code is affected.

Other observations from the preview endpoint (Egypt, imports from World):

- **Revisions happen.** Annual datasets for 2015-2017 were last re-released in Nov 2022, and
  2018-2022 in Apr 2024. The cache must store `lastReleased` and treat a newer release as a
  reason to re-download (implemented: `radar fetch` warns, and `--force` refreshes).
- **Weights are often estimates.** In the 2015 and 2023 previews, most world-level records
  (2401, 240311, 290545, 190230, among others) carry `isQtyEstimated=true` and/or
  `isNetWgtEstimated=true`, and world totals are `isReported=false, isAggregate=true`.
  Partner-level rows carry the same flags (see Phase 1 observations below). Unit values built on
  estimated weights must be labelled as such.
- **Quantities can be missing outright.** In 2015, code 4010 has `netWgt = 0` and
  `qtyUnitCode = -1`, so no $/kg is possible for that year. 841330 has no supplementary unit
  (`qtyUnitCode = -1`) but does have a net weight.
- Egypt reports imports CIF (`cifvalue`). Partners report exports FOB. Some of the mirror gap is
  therefore expected (freight and insurance), and METHOD.md must say so.

### Query shapes (verified on the preview endpoint, 2026-12-07)

- **Egypt-reported imports**: `reporterCode=818&flowCode=M` with no `partnerCode` returns every
  partner **plus a World total** (`partnerCode=0`, `partnerISO="W00"`).
- **Mirror (partner-reported exports to Egypt)**: `partnerCode=818&flowCode=X` with no
  `reporterCode` returns every reporting country.
- `breakdownMode=classic` returns totals only (`customsCode=C00`, `motCode=0`,
  `partner2Code=0`). The client refuses any other row rather than risk double counting.
- `includeDesc=true` fills in ISO codes and names. Without it they are null.

### Phase 1 observations

- **Egypt's weights are UNSD estimates.** In the moassel sample, every Egypt-reported row with a
  weight (2015-2025, partner level and World) has `isNetWgtEstimated=true`. The coffee, brakes,
  milk-powder and belts World rows for 2024 and 2025 are flagged the same way. Mirror weights from
  reporters such as Turkey and Poland are not flagged. Egypt-side $/kg therefore rests on
  estimates, and the mirror side is the better cross-check.
- **Weight gaps by code and year.** Egypt's 2024 rows for moassel (240311) and olive oil (1509)
  have **no weight at all** (`netWgt=0`, no quantity unit). Belts (4010) have none in 2015.
  Coffee, brakes and milk powder are complete in 2024.
- **Mirror reporters use mixed HS versions.** For moassel, mirror rows are H4 for 2015-2019, H5
  for 2017-2021 and H6 from 2022. The 4-digit watchlist headings are the same in all three.
- **Not every origin reports.** In 2023 the UAE is Egypt's largest reported moassel origin
  ($4.4M of $5.3M), but it does not appear in the mirror data at all. The Phase 2 mirror check
  will flag gaps like this, not explain them away.

### Full-watchlist checks (first keyed run, 2026-12-07)

| Check | Result |
|---|---|
| Egypt's partners sum to its World row (every watchlist code and year) | Yes, to within 1e-8 |
| 6-digit children sum to their 4-digit heading (World rows) | Yes, to within 0.1%, **except olive oil 1509 in 2022-2024**: the children are 59%, 3% and 67% short of the heading. Since the HS2022 split of 150910, part of Egypt's olive-oil imports is recorded at heading level only. |
| Egypt-reported kg is an UNSD estimate | **100%** of the value that has a kg figure. Mirror: 8%. |
| Egypt World rows with no kg at all | 16 code-years: milk powder 040221 (2015, 2016, 2020), flavourings 3302 (2021, 2022), olive oil 1509 (2021-2024), moassel (2024), belts 4010 (2015, 2017-2021) |
| ...but do partner rows have kg? | Often yes. Belts 2018: World kg missing, 49 of 52 partners have kg (99.9% of value). Milk powder 2015: no partner has kg. |
| Mirror reporters per year | 94 (2015) falling to 80 (2024) and 76 (2025). The latest years are still filling in. |
| 2024 Egypt-reported value with no mirror row at all | 8.5%. The largest: Vietnam ($53M), "Other Europe, nes" ($18M), Ethiopia ($17M), UAE ($7M) |
| Non-country origins in Egypt's data | "Other Europe, nes" (E19, $121M across all years), "Other Asia, nes" (S19), "Areas, nes" (_X), "Bunkers" (X1), "LAIA, nes" (A79) |
| Mirror rows valued CIF (not FOB) | 14 rows, from Serbia, South Africa and Angola. `value_basis` records it. |
| After the watchlist decisions (same day): do the narrower codes lose value? | No. 330210 + 330290 and 401011-401039 add up to their headings. Transmission belts are 61-76% of 4010 by year, food flavourings 28-42% of 3302. |
| ...and kg at 6 digits? | Every 330210, 330290 and 401031-401039 World row has kg, including the years their heading rows lack it. The new 040229 has no kg in 2023. |

### Phase 2 checks (2026-12-07)

| Check | Result |
|---|---|
| Can Egypt's own weights give a price per origin? | **No.** Every Egypt-reported weight is a UNSD estimate made from the value with one standard unit value per code and year. In all 385 Egypt-reported 6-digit code-years, $/kg differs by less than 1% between origins. Example: brakes 870830 in 2023, all 48 origins at $9.30/kg, while the partners' own data ranges from $2.19/kg (Turkey) to $20.78/kg (Czechia). Prices per origin come from the mirror view (FOB). |
| Mirror weights | 13% of partner-reported rows with a weight are flagged as estimated. They are left out of prices. |
| Countries reporting each year (all-reporter availability) | 169-183 a year for 2015-2023, **150 for 2024 and 131 for 2025**. Partner data for 2024 and 2025 is provisional. |
| Partner codes in both views | Origin codes are the same in Egypt's partner list and in the reporters' list. Every mirror reporter-year appears in the availability list. |
| Non-country partner codes | 21 codes, from `partnerAreas.json`: World, Bunkers, Free Zones, Special Categories, Neutral Zone and every "..., nes" area. ISO letters do not identify them: Kosovo is `_KS` and "Europe EU, nes" is `MCO`. |
| Largest Egypt-reported origins that never report to Comtrade (2015-2025, watchlist codes) | Viet Nam ($125M), Ethiopia ($37M), Syria ($14M), UAE in 2024-2025 ($13M), Bangladesh ($13M), Ghana ($11M) |
| Largest mirror gaps (2023, by line) | Food flavourings: Ireland reports $143M of exports to Egypt, while Egypt records $4M from Ireland. Raw tobacco: partners report $198M in total, Egypt $61M (Brazil alone: $68M against $0.02M). Car parts: the totals agree within 5-33%, but the split by origin often does not. |
| Website | `comtradeplus.un.org/TradeFlow` links now redirect to `comtrade.un.org/en/trade-statistics`. One code and one year per query without an account. See METHOD.md, "Checking a number by hand". |

### Licence and attribution

- Attribution: **"Source: UN Comtrade"**.
- Data may not be re-disseminated **as-is** without UNSD permission. Re-dissemination means reuse
  without transformation, and a change of format alone does not count as transformation.
  Substantially different analytical outputs are not subject to the distribution licence.
- No permission is needed to publish limited amounts of data in a few tables or charts, or for a
  free extraction application that offers up to 100,000 records (checked 2026-12-13).
- Implications here: raw downloads stay in `data/raw/` (gitignored). The repository holds only test
  fixtures: about 145 trade records plus availability metadata. The Phase 5 example report will
  show derived metrics, not raw tables. Paid or otherwise commercial redistribution has its own
  rules: read the policy first.

---

## 2. Eurostat Comext

- API guide: <https://ec.europa.eu/eurostat/web/user-guides/data-browser/api-data-access/api-getting-started/comext-database>
- Dataset list: <https://ec.europa.eu/eurostat/api/comext/dissemination/sdmx/2.1/dataflow/ESTAT/all>
- Copyright: <https://ec.europa.eu/eurostat/help/copyright-notice>

### Dataset

**DS-045409, "EU trade since 1988 by HS2-4-6 and CN8"**, still live, data updated 2026-11-13.
Dimensions: `freq, reporter, partner, product, flow, indicators, TIME_PERIOD`. Egypt is partner
`EG`. Flow `1` = import, `2` = export. Reporter `EU27_2020` gives the EU total, and member states
use ISO-2 codes.

### Endpoints used

| Purpose | Endpoint |
|---|---|
| Dataset metadata (last update) | `GET /sdmx/2.1/dataflow/ESTAT/DS-045409` (SDMX-ML) |
| Data (JSON-stat 2.0) | `GET /statistics/1.0/data/DS-045409?format=JSON&freq=M&reporter=EU27_2020&partner=EG&product=870830&flow=2&indicators=VALUE_IN_EUROS&indicators=QUANTITY_IN_100KG&sinceTimePeriod=2025-06` |

Base: `https://ec.europa.eu/eurostat/api/comext/dissemination`. No key.

### Limits and gotchas (observed)

- Whole-dataset downloads are disabled, so every query must be filtered. No numeric rate limit is
  published. The client waits 1 s between calls.
- Use `sinceTimePeriod=YYYY-MM` (or `time=YYYY-MM`). `startPeriod` fails with an unrelated
  "'noEuroLegacy' parameter is no longer supported" error.
- **The time dimension includes future months with no values.** A query for 2026 lists 2026-01 to
  2026-12, but only months up to 2026-09 hold data. "Latest month" must mean the latest month with
  an observation (implemented in `sources/eurostat.py`).
- Quantity is `QUANTITY_IN_100KG`. Multiply by 100 for kg.
- Values are EUR. Comparing them with Comtrade USD needs an official exchange rate (ECB reference
  rates are free). Phase 4 decides and documents this.
- CN8 codes change every year (the EU Combined Nomenclature is revised annually). Phase 4 needs a
  CN8 year-to-year correspondence or must flag breaks.
- Product `TOTAL` and HS2/4/6 aggregates are available alongside CN8.

### Licence and attribution

- Reuse, including commercial reuse, is allowed with acknowledgement and needs no written
  licence. If the data is modified, the end user must be told.
- Citation: "Source: Eurostat (DS-045409), accessed <date>" (or the dataset DOI where one exists).
- **Exception:** data on non-EU/EFTA/candidate reporting countries may not be reused
  commercially. This project uses only EU member-state reporters from DS-045409, so it is
  unaffected. Do **not** use the non-EU reporters in DS-059341 for commercial work.

---

## 3. CAPMAS (Egypt's statistics agency)

- Site: <https://www.capmas.gov.eg> (reachable). Microdata catalogue:
  <https://censusinfo.capmas.gov.eg/metadata-en-v4.2/> (connection failed from here on
  2026-12-07).
- Public search results show monthly and annual foreign-trade bulletins (2017-2019 editions
  indexed) as catalogue entries with descriptions and downloadable files. No documented API was
  found, and no stable machine-readable feed.
- **Decision: not used.** As the spec requires, fragile pages are not scraped. Egypt's own
  customs-based figures already reach Comtrade through Egypt's official reporting.

## 4. Out of scope for v1

Paid shipment-level data (Panjiva, ImportGenius, Volza) and ITC Trade Map, whose terms do not
allow scraping.
