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
- Licence: <https://uncomtrade.org/docs/policy-on-use-and-re-dissemination/>, and
  <https://comtradewiki.azurewebsites.net/?p=893> on what counts as transformed data.

### Endpoints used

| Purpose | Endpoint | Auth |
|---|---|---|
| Data availability (periods, HS version, release dates) | `GET /public/v1/getDA/C/{A\|M}/HS?reporterCode=818` | none |
| Key check (`radar sources check`) | `GET /data/v1/getDA/C/A/HS?reporterCode=818` | key |
| Trade data (Phase 1) | `GET /data/v1/get/C/A/HS?reporterCode=…&partnerCode=…&cmdCode=…&flowCode=…&period=…` | key |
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
| Preview (anonymous) | 500 records per call; the wiki says 1 period and 1 product per call | Comtrade wiki. Observed: one preview call with 5 commodity codes worked. |

The licence page warns that quotas and rate limits "may be temporarily adjusted". The client
therefore honours `Retry-After` and the "try again in N seconds" message, and fails cleanly if
asked to wait longer than `http.backoff_max_seconds`.

Phase 1 will verify how many periods and commodity codes one data call accepts.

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
  reason to re-download.
- **Weights are often estimates.** In the 2015 and 2023 previews, most world-level records
  (2401, 240311, 290545, 190230, among others) carry `isQtyEstimated=true` and/or
  `isNetWgtEstimated=true`, and world totals are `isReported=false, isAggregate=true`. Phase 1
  checks whether partner-level records carry the same flags. Unit values built on estimated
  weights must be labelled as such.
- **Quantities can be missing outright.** In 2015, code 4010 has `netWgt = 0` and
  `qtyUnitCode = -1`, so no $/kg is possible for that year. 841330 has no supplementary unit
  (`qtyUnitCode = -1`) but does have a net weight.
- Egypt reports imports CIF (`cifvalue`). Partners report exports FOB. Some of the mirror gap is
  therefore expected (freight and insurance), and METHOD.md must say so.

### Mirror data

Partner-reported exports to Egypt use the same data endpoint with `partnerCode=818`,
`flowCode=X`, and all reporters. To be sized and verified in Phase 1.

### Licence and attribution

- Attribution: **"Source: UN Comtrade"**.
- Data may not be re-disseminated **as-is** without UNSD permission. Re-dissemination means reuse
  without transformation, and a change of format alone does not count as transformation.
  Transformed outputs (aggregates, ratios, shares, charts) are not subject to that restriction.
- Implications here: raw downloads stay in `data/raw/` (gitignored). Test fixtures are tiny API
  samples (availability metadata, plus, from Phase 1, a few trade records). The Phase 5 example
  report will show derived metrics, not raw tables. **Seif should confirm he is comfortable with
  this reading before the repo is made public.**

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
  unaffected. Do **not** use the non-EU reporters in DS-059341 for Atwa's commercial work.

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
