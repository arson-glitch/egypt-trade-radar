"""Command-line interface: ``radar``."""

from __future__ import annotations

import logging
import os
from datetime import date
from pathlib import Path
from typing import Annotated

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from trade_radar.cache import QuotaTracker, RawCache
from trade_radar.checks import CheckResult, Status, check_capmas, check_comtrade, check_eurostat
from trade_radar.config import ConfigError, Settings, Watchlist, load_settings, load_watchlist
from trade_radar.fetch import (
    build_trade_flows,
    check_quota,
    coverage_summary,
    plan_calls,
    run_plan,
    stale_keys,
    view_specs,
)
from trade_radar.hs import build_code_index, load_correlation
from trade_radar.normalize import View
from trade_radar.sources import comtrade, eurostat
from trade_radar.sources.base import HttpSource, SourceError, build_http_client
from trade_radar.sources.comtrade import ComtradeClient, Endpoint, summarise_availability
from trade_radar.sources.eurostat import EurostatClient

app = typer.Typer(
    help="Egypt Trade Radar: Egypt's import markets from free official trade statistics.",
    no_args_is_help=True,
    add_completion=False,
)
sources_app = typer.Typer(help="Inspect and verify the data sources.", no_args_is_help=True)
app.add_typer(sources_app, name="sources")

console = Console()
log = logging.getLogger("trade_radar")

ConfigDir = Annotated[
    Path,
    typer.Option(
        "--config-dir",
        help="Folder holding settings.yaml and watchlist.yaml.",
        file_okay=False,
        dir_okay=True,
    ),
]

_STATUS_STYLE = {
    Status.OK: "[green]ok[/]",
    Status.WARN: "[yellow]warn[/]",
    Status.FAIL: "[bold red]FAIL[/]",
    Status.SKIP: "[dim]skip[/]",
}


@app.callback()
def main(
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Show debug logs.")] = False,
) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(message)s",
        handlers=[RichHandler(console=console, show_path=False, show_time=False)],
        force=True,
    )
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.DEBUG if verbose else logging.WARNING)
    load_dotenv(Path.cwd() / ".env", override=False)


def _load_config(config_dir: Path) -> tuple[Settings, Watchlist]:
    try:
        return (
            load_settings(config_dir / "settings.yaml"),
            load_watchlist(config_dir / "watchlist.yaml"),
        )
    except ConfigError as exc:
        console.print(f"[bold red]Config error[/]\n{exc}")
        raise typer.Exit(code=2) from exc


def _quota(settings: Settings) -> QuotaTracker:
    return QuotaTracker(
        settings.paths.data_dir / "raw" / comtrade.SOURCE / "_quota.json",
        settings.comtrade.daily_call_limit,
    )


def _api_key() -> str | None:
    return os.environ.get("COMTRADE_API_KEY", "").strip() or None


def _render(results: list[CheckResult]) -> None:
    table = Table(title="Data sources", show_lines=False)
    table.add_column("Source")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Detail", overflow="fold")
    for result in results:
        table.add_row(result.source, result.check, _STATUS_STYLE[result.status], result.detail)
    console.print(table)


@sources_app.command("check")
def sources_check(config_dir: ConfigDir = Path("config")) -> None:
    """Verify API keys, endpoints and the latest available periods for every source."""
    settings, watchlist = _load_config(config_dir)
    console.print(
        f"Config OK: {len(watchlist.products)} product lines, "
        f"{len(watchlist.all_codes())} HS codes, reporter {settings.reporter.iso3}."
    )
    quota = _quota(settings)

    results: list[CheckResult] = []
    with build_http_client(settings.http) as client:
        comtrade_http = HttpSource.from_settings(
            comtrade.SOURCE, client, settings.http, settings.comtrade.min_seconds_between_calls
        )
        eurostat_http = HttpSource.from_settings(
            eurostat.SOURCE, client, settings.http, settings.eurostat.min_seconds_between_calls
        )
        comtrade_client = ComtradeClient(
            comtrade_http, settings.comtrade.base_url, _api_key(), quota.record
        )
        eurostat_client = EurostatClient(
            eurostat_http, settings.eurostat.base_url, settings.eurostat.dataset
        )
        results += check_comtrade(comtrade_client, settings)
        results += check_eurostat(eurostat_client, settings, date.today())
        results += check_capmas()

    _render(results)
    _log_comtrade_usage(comtrade_http, comtrade_client, quota)
    log.info(
        "eurostat: %d HTTP requests (%d retries), no key or published quota",
        eurostat_http.stats.requests,
        eurostat_http.stats.retries,
    )
    if any(result.status is Status.FAIL for result in results):
        raise typer.Exit(code=1)


def _log_comtrade_usage(http: HttpSource, client: ComtradeClient, quota: QuotaTracker) -> None:
    log.info(
        "comtrade: %d HTTP requests (%d retries); %d keyed calls this run, %d of %d used today "
        "(UTC), %d remaining",
        http.stats.requests,
        http.stats.retries,
        client.keyed_requests,
        quota.used_today(),
        quota.daily_limit,
        quota.remaining(),
    )


def _render_coverage(summary_rows: list[dict[str, object]]) -> None:
    table = Table(title="Cached Comtrade data per product line (sanity check, not analysis)")
    for column in ("Product line", "Years (Egypt)", "Years (mirror)", "Origins", "Value with kg"):
        table.add_column(column, justify="left" if column == "Product line" else "right")
    for row in summary_rows:
        share = row["value_with_kg"]
        table.add_row(
            str(row["product_line"]),
            str(row["years_reported"]),
            str(row["years_mirror"]),
            str(row["origins"]),
            "missing" if share is None else f"{float(str(share)):.0%}",
        )
    console.print(table)


@app.command()
def fetch(
    config_dir: ConfigDir = Path("config"),
    hs: Annotated[
        list[str] | None,
        typer.Option("--hs", help="Only this watchlist code (repeatable). Default: all."),
    ] = None,
    force: Annotated[
        bool, typer.Option("--force", help="Re-download even what is already cached.")
    ] = False,
    mirror: Annotated[
        bool,
        typer.Option("--mirror/--no-mirror", help="Also pull partner-reported exports to Egypt."),
    ] = True,
    preview: Annotated[
        bool,
        typer.Option(
            "--preview",
            help="Use the anonymous preview endpoint (no key; 500 records and 1 code per call). "
            "For small trials with --hs only.",
        ),
    ] = False,
) -> None:
    """Pull the watchlist from UN Comtrade into the cache, then rebuild the normalized table."""
    settings, watchlist = _load_config(config_dir)
    endpoint: Endpoint = "preview" if preview else "data"
    api_key = _api_key()
    if endpoint == "data" and api_key is None:
        console.print(
            "[bold red]COMTRADE_API_KEY is not set.[/] Add your free key to .env "
            "(see .env.example), or try a single code with --preview --hs <code>."
        )
        raise typer.Exit(code=2)
    unknown = sorted(set(hs or []) - set(watchlist.all_codes()))
    if unknown:
        console.print(f"[bold red]Not watchlist codes:[/] {', '.join(unknown)}")
        raise typer.Exit(code=2)

    correlation = load_correlation()
    code_index = build_code_index(((p.line, p.hs) for p in watchlist.products), correlation)
    selected = {c: i for c, i in code_index.items() if not hs or i.watchlist_code in hs}
    cache = RawCache(settings.paths.data_dir / "raw")
    quota = _quota(settings)
    specs = view_specs(settings.reporter.comtrade_code, include_mirror=mirror)

    with build_http_client(settings.http) as http_client:
        interval = (
            settings.comtrade.preview_min_seconds_between_calls
            if preview
            else settings.comtrade.min_seconds_between_calls
        )
        http = HttpSource.from_settings(comtrade.SOURCE, http_client, settings.http, interval)
        client = ComtradeClient(http, settings.comtrade.base_url, api_key, quota.record)
        try:
            availability = client.availability(settings.reporter.comtrade_code, "A")
            annual = summarise_availability(availability, "A")
            end = annual.latest_period if settings.years.end == "latest" else settings.years.end
            years = list(range(settings.years.start, end + 1))
            released = {record.period: record.last_released for record in availability}
            reported_keys = [specs[0].cache_key(code, year) for year in years for code in selected]
            stale = [] if force else stale_keys(cache, reported_keys, released)
            if stale:
                log.warning(
                    "%d cached entries predate Comtrade's latest release of their year "
                    "(e.g. %s %s). Re-run with --force to refresh them.",
                    len(stale),
                    stale[0].hs,
                    stale[0].period,
                )
            plan = plan_calls(
                specs,
                years,
                list(selected),
                cache.has,
                force=force,
                max_codes_per_call=1 if preview else settings.comtrade.max_codes_per_call,
            )
            check_quota(plan, quota.remaining(), endpoint)
            log.info(
                "years %d-%d, %d codes, %s: %d calls needed (%d already cached entries skipped)",
                years[0],
                years[-1],
                len(selected),
                " + ".join(str(s.view) for s in specs),
                len(plan),
                len(selected) * len(years) * len(specs) - sum(len(c.codes) for c in plan),
            )
            report = run_plan(
                plan,
                client,
                cache,
                max_records=(
                    settings.comtrade.preview_max_records
                    if preview
                    else settings.comtrade.max_records_per_call
                ),
                endpoint=endpoint,
                released=released,
            )
            flows, missing = build_trade_flows(cache, specs, years, code_index)
        except SourceError as exc:
            console.print(f"[bold red]Fetch failed:[/] {exc}")
            _log_comtrade_usage(http, client, quota)
            raise typer.Exit(code=1) from exc

    out = settings.paths.data_dir / "processed" / "comtrade_flows.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    flows.write_parquet(out)
    log.info(
        "fetched %d records in %d calls; normalized table: %d rows -> %s",
        report.records,
        report.calls,
        flows.height,
        out,
    )
    if missing:
        log.warning(
            "%d watchlist entries are not cached yet (%s); run `radar fetch` to complete.",
            len(missing),
            ", ".join(
                sorted(
                    {
                        str(View.REPORTED) if k.reporter != "all" else str(View.MIRROR)
                        for k in missing
                    }
                )
            ),
        )
    _render_coverage(coverage_summary(flows).to_dicts())
    _log_comtrade_usage(http, client, quota)
