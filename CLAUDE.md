# CLAUDE.md: working rules for egypt-trade-radar

## What this is

A Python CLI (`radar`) that pulls free official trade statistics (UN Comtrade, Eurostat Comext) and
answers one question for Atwa Export, Import & Agencies (Cairo): *for the products on the watchlist,
how big is Egypt's import market, is it growing, who supplies it, and at what price?* v1 makes
**no AI/LLM calls**.

## How to work

- Work **phase by phase** (Phases 0-5 in the build spec). At the end of each phase run lint, types
  and tests, commit, push, open a PR, write a short summary (what works, what doesn't, data
  surprises), then **stop and wait for Seif's approval**.
- One branch per phase (`phase-N/<slug>`), a PR into `main` for each, and conventional commits
  (`feat:`, `fix:`, `docs:`, `test:`, `chore:`, `ci:`, `refactor:`).
- **Verify before you code.** Check each source's current docs or live API before writing a
  client, and record what you found in `docs/DATA_SOURCES.md` with links and the date. If the
  spec is wrong or impossible, say so and propose an alternative. Never quietly work around it.
- **Never invent or fill in a number.** Missing stays `null` and is labelled missing. No
  interpolation, no forward fill, no zero-fill.
- Never commit API keys, `.env`, raw downloaded data (`data/`) or generated outputs (`outputs/`).

## Stack

| Part | Choice |
|---|---|
| Python | 3.11+ (`requires-python >=3.11`, dev on 3.13, CI on 3.11 and 3.13), managed with `uv` |
| Dataframes | **polars** (keeps null apart from NaN, strict dtypes, typed) + pyarrow, Parquet cache in `data/raw/` |
| Validation | pydantic for config and API payloads; pandera (polars backend) for dataframe schemas |
| HTTP | httpx through `sources/base.py:HttpSource` (rate limit, retries with backoff, call counts) |
| CLI | typer, command `radar` |
| Charts / report | plotly (HTML) + kaleido PNG; Jinja2 static HTML + Markdown summary |
| Quality | ruff (lint + format), mypy `--strict` on `src/`, pytest |
| CI | GitHub Actions: ruff, mypy, pytest on recorded fixtures. **No live API calls in CI.** |

## Layout

```
config/{watchlist,settings}.yaml      # products + HS codes; reporter, years, limits, thresholds
src/trade_radar/
  config.py                           # pydantic loading of the YAML files
  checks.py                           # `radar sources check`
  sources/{base,comtrade,eurostat}.py # HTTP plumbing and source clients
  cache.py                            # raw Parquet cache + daily quota tracker
  schemas.py                          # pandera schemas: RAW_COMTRADE, TRADE_FLOWS
  hs.py reference/                    # HS hierarchy + continuity from the UNSD correlation table
  normalize.py fetch.py               # raw -> TRADE_FLOWS; `radar fetch` planning and running
  metrics.py rank.py                  # Phase 2: pure functions only
  report/{charts,build}.py templates/ # Phase 3: reads outputs/tables/ only, computes nothing new
  cli.py
docs/DATA_SOURCES.md METHOD.md WATCHLIST_REVIEW.md
tests/ + tests/fixtures/              # recorded API responses
scripts/refresh_fixtures.py           # re-record fixtures on demand, never in CI
scripts/build_hs_correlation.py       # rebuild the shipped UNSD HS2022-HS2012 table
outputs/                              # gitignored
```

## Code rules

- Type hints everywhere. `uv run mypy` (strict, `src/`) must pass.
- `metrics.py` and `rank.py` hold **pure functions**, each unit-tested on small hand-computed
  examples, including edge cases: zero quantity, a missing year, a single origin, an HS revision
  break.
- Every source client is tested against recorded fixtures through `httpx.MockTransport`. The test
  suite blocks real network calls (`tests/conftest.py`). Re-record with
  `uv run python scripts/refresh_fixtures.py`.
- Every API response is validated (pydantic now, pandera for frames). A mismatch raises
  `SourceSchemaError`, which names the **source and the field**.
- Cache key: (source, reporter, partner, hs, period, flow). `radar fetch` is idempotent and never
  re-downloads cached data unless `--force`. Store the release date: Comtrade revises published
  years.
- Log what was fetched, the API calls used, and the calls remaining against the free-tier limit
  (Comtrade: 500 calls/day, 100k records/call, 1 call/s).
- API keys go in headers only, never in URLs or logs.
- HS codes in YAML are always quoted (unquoted `040210` is octal). The loader enforces this.
- Prices per origin ($/kg) come from the **mirror view only**. Egypt's own weights are UNSD
  estimates made from value, so its $/kg is the same for every origin (`docs/METHOD.md`).
- The report reads only `outputs/tables/` and names the table behind every number. A number the
  report needs goes into a metric table first, never into the report code. Charts: one y-axis per
  plot, colours from `report/charts.py:PALETTE`, a table view under every chart.
- HS revisions: Egypt is HS2012 up to 2021 and HS2022 from 2022. Join series only per the rules in
  `docs/METHOD.md`, and never silently.

## Commands

```bash
uv sync
uv run radar sources check
uv run radar fetch [--hs CODE] [--force] [--no-mirror] [--preview]
uv run radar metrics                # outputs/tables/*.parquet
uv run radar rank                   # opportunity table in the terminal
uv run radar report [--no-png]      # outputs/report.html, summary.md, charts/*.png
uv run radar run [--force] [--no-png]   # fetch -> metrics -> rank -> report
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest
```
