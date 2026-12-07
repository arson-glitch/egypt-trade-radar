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

from trade_radar.checks import CheckResult, Status, check_capmas, check_comtrade, check_eurostat
from trade_radar.config import ConfigError, Settings, Watchlist, load_settings, load_watchlist
from trade_radar.sources import comtrade, eurostat
from trade_radar.sources.base import HttpSource, build_http_client
from trade_radar.sources.comtrade import ComtradeClient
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
    api_key = os.environ.get("COMTRADE_API_KEY", "").strip() or None

    results: list[CheckResult] = []
    with build_http_client(settings.http) as client:
        comtrade_http = HttpSource.from_settings(
            comtrade.SOURCE, client, settings.http, settings.comtrade.min_seconds_between_calls
        )
        eurostat_http = HttpSource.from_settings(
            eurostat.SOURCE, client, settings.http, settings.eurostat.min_seconds_between_calls
        )
        comtrade_client = ComtradeClient(comtrade_http, settings.comtrade.base_url, api_key)
        eurostat_client = EurostatClient(
            eurostat_http, settings.eurostat.base_url, settings.eurostat.dataset
        )
        results += check_comtrade(comtrade_client, settings)
        results += check_eurostat(eurostat_client, settings, date.today())
        results += check_capmas()

    _render(results)
    log.info(
        "comtrade: %d HTTP requests (%d retries), %d against the keyed quota of %d/day",
        comtrade_http.stats.requests,
        comtrade_http.stats.retries,
        comtrade_client.keyed_requests,
        settings.comtrade.daily_call_limit,
    )
    log.info(
        "eurostat: %d HTTP requests (%d retries), no key or published quota",
        eurostat_http.stats.requests,
        eurostat_http.stats.retries,
    )
    if any(result.status is Status.FAIL for result in results):
        raise typer.Exit(code=1)
