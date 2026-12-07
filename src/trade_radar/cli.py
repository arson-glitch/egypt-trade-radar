"""Command-line interface: ``radar``."""

from __future__ import annotations

import logging
import os
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any

import polars as pl
import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from trade_radar.cache import QuotaTracker, RawCache
from trade_radar.checks import CheckResult, Status, check_capmas, check_comtrade, check_eurostat
from trade_radar.config import ConfigError, Settings, Watchlist, load_settings, load_watchlist
from trade_radar.fetch import (
    availability_frame,
    availability_path,
    build_trade_flows,
    check_quota,
    coverage_summary,
    load_availability,
    plan_calls,
    run_plan,
    stale_keys,
    view_specs,
)
from trade_radar.hs import CodeInfo, build_code_index, load_correlation
from trade_radar.metrics import (
    MetricParams,
    MetricTables,
    QualityRules,
    compute_metrics,
    latest_reported_year,
)
from trade_radar.normalize import View
from trade_radar.rank import (
    COMPONENT_LABELS,
    COMPONENTS,
    DISCLAIMER,
    RankInputs,
    component_text,
)
from trade_radar.rank import opportunity_table as build_opportunity_table
from trade_radar.report.build import (
    ReportError,
    ReportOptions,
    ReportTables,
    build_report,
    export_pngs,
    write_report,
)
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
    for noisy in ("httpx", "httpcore", "kaleido", "choreographer", "logistro"):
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


def _fetch(
    settings: Settings,
    watchlist: Watchlist,
    hs: list[str] | None = None,
    force: bool = False,
    mirror: bool = True,
    preview: bool = False,
) -> None:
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
            everyone = client.availability(None, "A")  # all reporters: needed for mirror gaps
            availability = [
                r for r in everyone if r.reporter_code == settings.reporter.comtrade_code
            ]
            annual = summarise_availability(availability, "A")
            reporters_file = availability_path(settings.paths.data_dir)
            reporters_file.parent.mkdir(parents=True, exist_ok=True)
            availability_frame(everyone, datetime.now(UTC)).write_parquet(reporters_file)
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
    _fetch(settings, watchlist, hs=hs, force=force, mirror=mirror, preview=preview)


# --- metrics and ranking ----------------------------------------------------------------------

_RANK_INPUTS = ("growth", "concentration", "share_changes", "unit_value_summary", "data_quality")


def _tables_dir(settings: Settings) -> Path:
    return settings.paths.outputs_dir / "tables"


def _metric_params(settings: Settings, flows: pl.DataFrame) -> MetricParams:
    end = settings.years.end
    return MetricParams(
        base_year=latest_reported_year(flows) if end == "latest" else end,
        first_year=settings.years.start,
        reporter_code=settings.reporter.comtrade_code,
        windows=settings.analysis.growth_windows,
        top_origins=settings.analysis.top_origins,
        min_origins_for_prices=settings.analysis.min_origins_for_prices,
        min_origin_share_for_prices=settings.analysis.min_origin_share_for_prices,
        provisional_reporter_share=settings.analysis.provisional_reporter_share,
        quality=QualityRules(
            weights=settings.data_quality.weights.model_dump(),
            good_from=settings.data_quality.good_from,
            fair_from=settings.data_quality.fair_from,
            mirror_gap_flag=settings.thresholds.mirror_gap_flag,
            min_quantity_coverage=settings.thresholds.min_quantity_coverage,
        ),
    )


def _check_flows_match(flows: pl.DataFrame, code_index: dict[str, CodeInfo]) -> list[str]:
    """Problems that mean the normalized table was built from a different watchlist."""
    expected = {(i.hs_code, i.watchlist_code, i.product_line) for i in code_index.values()}
    found = set(flows.select("hs_code", "watchlist_code", "product_line").unique().iter_rows())
    problems = []
    if found - expected:
        problems.append(f"{len(found - expected)} codes or labels are no longer on the watchlist")
    absent = {code for code, _, _ in expected} - {code for code, _, _ in found}
    if absent:
        problems.append(f"no data yet for {len(absent)} codes (e.g. {sorted(absent)[0]})")
    return problems


def _metrics(settings: Settings, watchlist: Watchlist) -> None:
    flows_path = settings.paths.data_dir / "processed" / "comtrade_flows.parquet"
    if not flows_path.exists():
        console.print(f"[bold red]{flows_path} is missing.[/] Run `radar fetch` first.")
        raise typer.Exit(code=2)
    try:
        availability = load_availability(settings.paths.data_dir)
    except SourceError as exc:
        console.print(f"[bold red]{exc}[/]")
        raise typer.Exit(code=2) from exc
    flows = pl.read_parquet(flows_path)
    code_index = build_code_index(((p.line, p.hs) for p in watchlist.products), load_correlation())
    problems = _check_flows_match(flows, code_index)
    if problems:
        console.print(
            "[bold red]The fetched data does not match the watchlist:[/] "
            + "; ".join(problems)
            + ". Run `radar fetch` (cached codes are not downloaded again)."
        )
        raise typer.Exit(code=2)
    params = _metric_params(settings, flows)
    tables = compute_metrics(flows, availability, code_index, params)
    out = _tables_dir(settings)
    out.mkdir(parents=True, exist_ok=True)
    for name, frame in tables.items():
        frame.write_parquet(out / f"{name}.parquet")
        log.debug("wrote %s (%d rows)", name, frame.height)
    provisional = tables.reporting.filter(pl.col("provisional")).get_column("year").to_list()
    console.print(
        f"Metrics for {params.first_year}-{params.base_year} (base year {params.base_year}, "
        f"windows {', '.join(f'{n} years' for n in params.windows)}): "
        f"{len(MetricTables.names())} tables -> {out}/"
    )
    if provisional:
        console.print(
            "Partner-reported data is provisional for "
            + ", ".join(str(y) for y in provisional)
            + " (fewer countries have reported those years)."
        )


@app.command()
def metrics(config_dir: ConfigDir = Path("config")) -> None:
    """Compute every metric table from the fetched data into outputs/tables/*.parquet."""
    _metrics(*_load_config(config_dir))


def _component_cell(row: dict[str, Any], name: str) -> str:
    score = row[f"{name}_score"]
    head = "[dim]-[/]" if score is None else f"{score:.2f}"
    return f"{head}\n[dim]{component_text(row, name)}[/]"


_GRADE_STYLE = {"good": "green", "fair": "yellow", "poor": "bold red"}


def _rank(settings: Settings) -> pl.DataFrame:
    """Build the opportunity table from the metric tables and write opportunity.parquet."""
    tables_dir = _tables_dir(settings)
    missing = [n for n in _RANK_INPUTS if not (tables_dir / f"{n}.parquet").exists()]
    if missing:
        console.print(f"[bold red]Missing tables: {', '.join(missing)}.[/] Run `radar metrics`.")
        raise typer.Exit(code=2)
    frames = {name: pl.read_parquet(tables_dir / f"{name}.parquet") for name in _RANK_INPUTS}
    growth_window = settings.ranking.growth_window
    gain_window = min(settings.analysis.growth_windows)
    needed = {f"cagr_{growth_window}y"} - set(frames["growth"].columns)
    needed |= {f"change_pp_{gain_window}y"} - set(frames["share_changes"].columns)
    if needed:
        console.print("[bold red]The metric tables predate the settings.[/] Run `radar metrics`.")
        raise typer.Exit(code=2)
    base_year = int(frames["growth"].get_column("base_year")[0])
    table = build_opportunity_table(
        RankInputs(**frames),
        settings.ranking.weights.model_dump(),
        base_year,
        growth_window,
        gain_window,
        settings.ranking.rising_origin_max_start_share,
        settings.ranking.demote_poor_data_quality,
    )
    table.write_parquet(tables_dir / "opportunity.parquet")
    log.info("wrote %s", tables_dir / "opportunity.parquet")
    return table


def _print_rank(settings: Settings, table: pl.DataFrame) -> None:
    base_year = int(table.get_column("base_year")[0])
    reporting = pl.read_parquet(_tables_dir(settings) / "reporting.parquet")
    weights = settings.ranking.weights.model_dump()
    view = Table(title=f"Opportunity ranking, {base_year} (component score 0-1, raw value below)")
    view.add_column("#", justify="right")
    view.add_column("Product line")
    view.add_column("Score", justify="right")
    for name in COMPONENTS:
        view.add_column(
            f"{COMPONENT_LABELS[name].capitalize()}\n{weights[name]:.0%}", justify="right"
        )
    view.add_column("Data quality")
    for row in table.iter_rows(named=True):
        grade = row["data_quality"] or "unknown"
        style = _GRADE_STYLE.get(grade, "dim")
        score = row["score"]
        view.add_row(
            str(row["rank"]),
            str(row["product_line"])
            + ("\n[bold red]listed last: poor data[/]" if row["demoted"] else ""),
            "-" if score is None else f"{score:.0f}",
            *[_component_cell(row, name) for name in COMPONENTS],
            f"[{style}]{grade}[/]"
            + ("" if row["data_quality_score"] is None else f" {row['data_quality_score']:.0f}"),
        )
    console.print(view)
    for row in table.iter_rows(named=True):
        console.print(f"[bold]{row['product_line']}[/]. {row['why']}", highlight=False)
    provisional = reporting.filter(pl.col("provisional")).get_column("year").to_list()
    notes = [
        DISCLAIMER,
        "Prices are partners' export (FOB) prices: Egypt's own weights are UNSD estimates "
        "and cannot price individual origins.",
    ]
    if provisional:
        notes.append(
            "Partner data for " + ", ".join(str(y) for y in provisional) + " is provisional."
        )
    console.print("\n" + " ".join(notes), style="italic")


@app.command()
def rank(config_dir: ConfigDir = Path("config")) -> None:
    """Rank the product lines by opportunity score (run `radar metrics` first)."""
    settings, _ = _load_config(config_dir)
    _print_rank(settings, _rank(settings))


# --- report ------------------------------------------------------------------------------------

Png = Annotated[
    bool,
    typer.Option(
        "--png/--no-png",
        help="Also save PNG copies of the charts in outputs/charts/ (needs Chrome or Chromium).",
    ),
]


def _report(settings: Settings, watchlist: Watchlist, png: bool) -> None:
    tables_dir = _tables_dir(settings)
    try:
        tables = ReportTables.load(tables_dir)
    except ReportError as exc:
        console.print(f"[bold red]{exc}[/]")
        raise typer.Exit(code=2) from exc
    options = ReportOptions(
        title=settings.report.title,
        chart_origins=settings.report.chart_origins,
        price_origins=settings.report.price_origins,
        mirror_rows=settings.report.mirror_rows,
        summary_lines=settings.report.summary_lines,
        weights=settings.ranking.weights.model_dump(),
        mirror_gap_flag=settings.thresholds.mirror_gap_flag,
        notes={p.line: p.note for p in watchlist.products if p.note},
        generated_at=datetime.now(UTC),
    )
    built = build_report(tables, options)
    html_path, summary_path = write_report(built, settings.paths.outputs_dir)
    console.print(f"Report: {html_path}\nSummary: {summary_path}")
    if not png:
        return
    try:
        paths = export_pngs(
            built.charts,
            settings.paths.outputs_dir / "charts",
            settings.report.png_width,
            settings.report.png_height,
        )
    except ReportError as exc:
        console.print(
            f"[yellow]PNG charts were not saved:[/] {exc}. The HTML report and summary are "
            "complete. Install Google Chrome or Chromium, or use --no-png."
        )
        return
    console.print(f"Charts: {len(paths)} PNG files in {paths[0].parent}/")


@app.command()
def report(config_dir: ConfigDir = Path("config"), png: Png = True) -> None:
    """Build outputs/report.html and outputs/summary.md from the tables (re-ranks first)."""
    settings, watchlist = _load_config(config_dir)
    _rank(settings)  # the opportunity table always matches the current settings
    _report(settings, watchlist, png)


@app.command()
def run(
    config_dir: ConfigDir = Path("config"),
    force: Annotated[
        bool, typer.Option("--force", help="Re-download even what is already cached.")
    ] = False,
    png: Png = True,
) -> None:
    """Everything in order: fetch (cached) -> metrics -> rank -> report."""
    settings, watchlist = _load_config(config_dir)
    _fetch(settings, watchlist, force=force)
    _metrics(settings, watchlist)
    table = _rank(settings)
    _print_rank(settings, table)
    _report(settings, watchlist, png)
