# Egypt Trade Radar

> **Status: Phase 0, scaffold and source verification.** `radar sources check` works. Data
> download, metrics and the report come in later phases.

Egypt Trade Radar answers one question for an import/export company in Cairo: *for the products we
trade or are considering, how big is Egypt's import market, is it growing, who supplies it, and at
what price?* It pulls free official trade statistics (UN Comtrade, plus Eurostat Comext for
EU-origin detail). For each product line on a watchlist it computes market size and growth,
supplier shares and how they shift, landed unit values ($/kg) by origin, market concentration, and
a mirror check against partner-reported exports. It then ranks the lines by a transparent
opportunity score and writes a self-contained HTML report. Missing or unreliable data is shown as
missing. It is never filled in.

<!-- Screenshot of the report goes here in Phase 3. -->

## Quickstart

Requires [uv](https://docs.astral.sh/uv/) and a free UN Comtrade API key (see `.env.example`).

```bash
uv sync
cp .env.example .env   # then paste your COMTRADE_API_KEY
uv run radar sources check
```

Commands still to come: `radar fetch`, `radar metrics`, `radar rank`, `radar report` and
`radar run`.

## Configuration

- `config/watchlist.yaml`: product lines and their HS codes. Quote every code.
- `config/settings.yaml`: reporter, years, API limits and flag thresholds.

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

To be completed as phases land. Known so far:

- Trade statistics are customs declarations. They miss informal trade, and values can be
  under-invoiced. The mirror check flags large gaps but cannot say which side is right.
- Egypt reported in HS2012 up to 2021 and in HS2022 from 2022. Series that cross 2021/2022 rely on
  official correlation tables, and breaks are flagged.
- Several watchlist codes are broader than the product they stand for (for example, 4010 includes
  conveyor belts). See the watchlist review.
- The opportunity score ranks what to look into. It does not say what to import.

## Licence

Code: MIT (see `LICENSE`). Data belongs to its publishers and is not committed to this repository.
