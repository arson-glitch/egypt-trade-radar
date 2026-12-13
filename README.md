# Egypt Trade Radar

> **Status: Phase 3, report.** `radar run` goes from the watchlist to `outputs/report.html` and a
> one-page `outputs/summary.md`. Eurostat Comext detail comes in Phase 4.

Egypt Trade Radar answers one question for anyone importing into Egypt: *for the products on a
watchlist, how big is Egypt's import market, is it growing, who supplies it, and at what price?* It
pulls free official trade statistics (UN Comtrade, plus Eurostat Comext for EU-origin detail). For
each product line on a watchlist it computes market size and growth, supplier shares and how they
shift, unit values ($/kg) by origin, market concentration, and a mirror check against
partner-reported exports. It then ranks the lines by a transparent opportunity score and writes a
self-contained HTML report. Missing or unreliable data is shown as missing. It is never filled in.

<!-- Screenshot of the report goes here in Phase 5. -->

## Quickstart

Requires [uv](https://docs.astral.sh/uv/) and a free UN Comtrade API key (see `.env.example`).

```bash
uv sync
cp .env.example .env   # then paste your COMTRADE_API_KEY
uv run radar sources check
uv run radar fetch          # whole watchlist: ~22 calls of the 500/day free quota, cached
uv run radar metrics        # every metric table -> outputs/tables/*.parquet
uv run radar rank           # the opportunity ranking, with a sentence on each line
uv run radar report         # outputs/report.html + outputs/summary.md + outputs/charts/*.png
```

Or all of it at once: `uv run radar run` (fetch, metrics, rank, report; cached data is not
downloaded again). The PNG copies of the charts need Google Chrome or Chromium installed; use
`--no-png` to skip them. The report itself is one HTML file that opens offline.

`radar fetch --hs 2401 --force` re-downloads one code. `--no-mirror` skips partner-reported data.
`--preview --hs 240311` tries one code without a key, using the anonymous preview endpoint.

Downloads are cached in `data/raw/` (one Parquet file per source, reporter, partner, HS code,
year and flow). The normalized table is written to `data/processed/comtrade_flows.parquet`. Both
are gitignored.

## Configuration

- `config/watchlist.yaml`: product lines and their HS codes. Quote every code.
- `config/settings.yaml`: reporter, years, API limits, flag thresholds, and the metric and ranking
  settings (growth windows, data-quality weights, opportunity-score weights), and what the report
  shows (`report:`). Every metric, and how the report presents it, is defined in
  [docs/METHOD.md](docs/METHOD.md).

## Data sources and attribution

| Source | Used for | Attribution |
|---|---|---|
| [UN Comtrade](https://comtradeplus.un.org) | Egypt's imports by origin (HS6, annual), and partner-reported exports to Egypt (mirror data) | "Source: UN Comtrade" |
| [Eurostat Comext](https://ec.europa.eu/eurostat/web/international-trade-in-goods/database), dataset DS-045409 | EU exports to Egypt at CN8 detail, monthly | "Source: Eurostat (DS-045409), accessed <date>" |

Verified endpoints, limits, lags and licence terms are in [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md).
The review of the watchlist's HS codes is in [docs/WATCHLIST_REVIEW.md](docs/WATCHLIST_REVIEW.md).

## Why polars, not pandas

This project must never invent a number. Polars keeps a true `null` separate from floating-point
`NaN`, and its expressions do not silently align or fill on an index. A missing year stays missing
unless the code asks for something else. Polars also has strict dtypes and good type hints (which
helps `mypy --strict`), and pandera validates polars frames. The data is small, so speed is a bonus
rather than the reason.

## Development

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest
uv run python scripts/refresh_fixtures.py   # re-record API fixtures (live calls; never in CI)
```

## Limitations

- Trade statistics are customs declarations. They miss informal trade, and values can be
  under-invoiced. The mirror check flags large gaps but cannot say which side is right.
- Egypt reported in HS2012 up to 2021 and in HS2022 from 2022. Series that cross 2021/2022 rely on
  official correlation tables, and breaks are flagged.
- Egypt's net weights in Comtrade are UNSD estimates made from the value, so they cannot price one
  origin against another. Unit values ($/kg) by origin therefore come from the partners' own
  export data. They are export (FOB) prices, before freight and insurance to Egypt, not landed
  prices.
- Partner-reported data for the latest years is incomplete: on 2026-12-07, 150 countries had
  reported 2024 and 131 had reported 2025, against about 175 in earlier years. Those years are
  marked provisional.
- Several large suppliers never report to Comtrade (Viet Nam, Ethiopia, Syria, the UAE since
  2024), so their side of the mirror check is missing, not zero.
- Some watchlist codes are broader than the product they stand for, because no finer official
  code exists: 190230 (all prepared pasta, not only instant noodles), 841330 (fuel, oil and coolant
  pumps) and 330290 (tobacco flavours plus perfume and cosmetic fragrances). Read those lines as
  upper bounds. See the watchlist review.
- The opportunity score ranks what to look into. It does not say what to import.

## Licence

Code: MIT (see `LICENSE`). Data belongs to its publishers and is not covered by that licence. Full
downloads are never committed. The repository holds only small samples used by the tests (about 145
trade records and some metadata, Source: UN Comtrade; two small Eurostat responses, Source:
Eurostat) and the UNSD correlation table between HS2022 and HS2012.
