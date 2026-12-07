"""The checks behind ``radar sources check``: keys, endpoints and latest available periods."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from trade_radar.config import Settings
from trade_radar.sources import comtrade, eurostat
from trade_radar.sources.base import SourceError
from trade_radar.sources.comtrade import (
    ComtradeClient,
    KeyStatus,
    classification_runs,
    format_period,
    missing_years,
    summarise_availability,
)
from trade_radar.sources.eurostat import EurostatClient

CAPMAS_CHECKED_ON = "2026-12-07"


class Status(StrEnum):
    OK = "ok"
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"


@dataclass(frozen=True)
class CheckResult:
    source: str
    check: str
    status: Status
    detail: str


def _months_before(today: date, months: int) -> str:
    index = today.year * 12 + (today.month - 1) - months
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def check_comtrade(client: ComtradeClient, settings: Settings) -> list[CheckResult]:
    src = comtrade.SOURCE
    code = settings.reporter.comtrade_code
    results: list[CheckResult] = []

    try:
        key_status = client.check_key(code)
    except SourceError as exc:
        results.append(CheckResult(src, "API key", Status.FAIL, str(exc)))
    else:
        if key_status is KeyStatus.MISSING:
            results.append(
                CheckResult(
                    src,
                    "API key",
                    Status.WARN,
                    "COMTRADE_API_KEY is not set. Public endpoints work; the free key is "
                    "needed from Phase 1 (see .env.example).",
                )
            )
        elif key_status is KeyStatus.INVALID:
            results.append(
                CheckResult(src, "API key", Status.FAIL, "Key rejected (HTTP 401). Check .env.")
            )
        else:
            results.append(
                CheckResult(
                    src,
                    "API key",
                    Status.OK,
                    f"Key accepted by the data API ({client.keyed_requests} keyed call used; "
                    f"free quota {settings.comtrade.daily_call_limit}/day).",
                )
            )

    try:
        annual = summarise_availability(client.availability(code, "A"), "A")
    except SourceError as exc:
        results.append(CheckResult(src, "annual availability", Status.FAIL, str(exc)))
    else:
        results.append(
            CheckResult(
                src,
                "latest year",
                Status.OK,
                f"{annual.latest_period} ({annual.latest_classification}, "
                f"first released {annual.latest_first_released:%Y-%m-%d})",
            )
        )
        start = settings.years.start
        end = annual.latest_period if settings.years.end == "latest" else settings.years.end
        if end > annual.latest_period:
            results.append(
                CheckResult(
                    src,
                    "configured end year",
                    Status.WARN,
                    f"settings ask for {end} but the latest published year is "
                    f"{annual.latest_period}.",
                )
            )
        gaps = missing_years(annual.classification_by_period, start, end)
        results.append(
            CheckResult(
                src,
                f"years {start}-{end}",
                Status.WARN if gaps else Status.OK,
                f"missing: {', '.join(map(str, gaps))}" if gaps else "no missing years",
            )
        )
        runs = classification_runs(annual.classification_by_period, start, end)
        results.append(
            CheckResult(
                src,
                "HS versions",
                Status.WARN if len({run.code for run in runs}) > 1 else Status.OK,
                "; ".join(run.label for run in runs)
                + (
                    ". Series cross an HS revision: bridge with correlation tables."
                    if len({run.code for run in runs}) > 1
                    else ""
                ),
            )
        )

    try:
        monthly = summarise_availability(client.availability(code, "M"), "M")
    except SourceError as exc:
        results.append(CheckResult(src, "monthly availability", Status.FAIL, str(exc)))
    else:
        results.append(
            CheckResult(
                src,
                "latest month",
                Status.OK,
                f"{format_period(monthly.latest_period)} ({monthly.latest_classification}, "
                f"first released {monthly.latest_first_released:%Y-%m-%d})",
            )
        )
    return results


def check_eurostat(client: EurostatClient, settings: Settings, today: date) -> list[CheckResult]:
    src = eurostat.SOURCE
    results: list[CheckResult] = []
    try:
        info = client.dataflow()
    except SourceError as exc:
        results.append(CheckResult(src, "dataset", Status.FAIL, str(exc)))
    else:
        updated = f"{info.data_updated:%Y-%m-%d}" if info.data_updated else "unknown"
        results.append(
            CheckResult(
                src, "dataset", Status.OK, f"{info.dataset} '{info.name}', data updated {updated}"
            )
        )

    since = _months_before(today, settings.eurostat.probe_months)
    try:
        latest = client.latest_export_month(
            settings.eurostat.reporter, settings.reporter.eurostat_code, since
        )
    except SourceError as exc:
        results.append(CheckResult(src, "latest month", Status.FAIL, str(exc)))
    else:
        label = f"{settings.eurostat.reporter} exports to {settings.reporter.eurostat_code}"
        if latest is None:
            results.append(
                CheckResult(src, "latest month", Status.WARN, f"no {label} since {since}")
            )
        else:
            results.append(CheckResult(src, "latest month", Status.OK, f"{latest} ({label})"))
    return results


def check_capmas() -> list[CheckResult]:
    return [
        CheckResult(
            "capmas",
            "machine-readable feed",
            Status.SKIP,
            f"No public API or stable bulk feed found (checked {CAPMAS_CHECKED_ON}). "
            "Not used; see docs/DATA_SOURCES.md.",
        )
    ]
