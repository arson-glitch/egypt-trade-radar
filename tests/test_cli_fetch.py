"""End-to-end ``radar fetch`` against a fake Comtrade serving the recorded fixtures."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import polars as pl
import pytest
import yaml
from typer.testing import CliRunner

from conftest import CONFIG_DIR, FakeComtrade
from trade_radar import cli

runner = CliRunner()


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A temp project: two product lines, years 2021-2024, no rate-limit pauses, a key set."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COMTRADE_API_KEY", "test-key")
    settings: dict[str, Any] = yaml.safe_load(
        (CONFIG_DIR / "settings.yaml").read_text(encoding="utf-8")
    )
    settings["years"] = {"start": 2021, "end": 2024}
    settings["comtrade"]["min_seconds_between_calls"] = 0
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "settings.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    watchlist = {
        "products": [
            {"line": "Water-pipe tobacco (moassel)", "hs": ["240311"]},
            {"line": "Olive oil", "hs": ["1509"]},
        ]
    }
    (config_dir / "watchlist.yaml").write_text(yaml.safe_dump(watchlist), encoding="utf-8")
    return config_dir


def _set_quota_limit(config_dir: Path, limit: int) -> None:
    path = config_dir / "settings.yaml"
    settings = yaml.safe_load(path.read_text(encoding="utf-8"))
    settings["comtrade"]["daily_call_limit"] = limit
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")


def _run(
    monkeypatch: pytest.MonkeyPatch, config_dir: Path, *args: str
) -> tuple[int, str, FakeComtrade]:
    fake = FakeComtrade()
    monkeypatch.setattr(
        cli, "build_http_client", lambda settings: httpx.Client(transport=httpx.MockTransport(fake))
    )
    result = runner.invoke(
        cli.app, ["fetch", "--config-dir", str(config_dir), *args], env={"COLUMNS": "200"}
    )
    return result.exit_code, result.output, fake


def test_fetch_is_complete_then_idempotent(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, output, fake = _run(monkeypatch, workspace)
    assert code == 0, output
    # 4 years x 2 views, all 7 codes (240311, 1509 and its children) in one call each.
    assert len(fake.trade_requests) == 8
    flows = pl.read_parquet(Path("data/processed/comtrade_flows.parquet"))
    assert set(flows.get_column("product_line")) == {"Water-pipe tobacco (moassel)", "Olive oil"}
    assert "Olive oil" in output
    assert json.loads(Path("data/raw/comtrade/_quota.json").read_text())["calls"] == 8

    code, output, fake = _run(monkeypatch, workspace)
    assert code == 0, output
    assert fake.trade_requests == []  # everything cached: no calls


def test_force_one_code(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _run(monkeypatch, workspace)
    code, output, fake = _run(monkeypatch, workspace, "--hs", "240311", "--force")
    assert code == 0, output
    assert len(fake.trade_requests) == 8
    assert {r.url.params["cmdCode"] for r in fake.trade_requests} == {"240311"}


def test_no_mirror(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, output, fake = _run(monkeypatch, workspace, "--no-mirror")
    assert code == 0, output
    assert len(fake.trade_requests) == 4
    assert all(r.url.params["flowCode"] == "M" for r in fake.trade_requests)


def test_quota_is_checked_before_any_call(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_quota_limit(workspace, 3)
    code, output, fake = _run(monkeypatch, workspace)
    assert code == 1
    assert "needs 8 keyed calls but only 3 remain" in output
    assert fake.trade_requests == []


def test_missing_key(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COMTRADE_API_KEY")
    code, output, fake = _run(monkeypatch, workspace)
    assert code == 2
    assert "COMTRADE_API_KEY is not set" in output
    assert fake.trade_requests == []


def test_unknown_hs_code(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, output, _ = _run(monkeypatch, workspace, "--hs", "0901")
    assert code == 2
    assert "Not watchlist codes: 0901" in output


def _invoke(*args: str) -> tuple[int, str]:
    result = runner.invoke(cli.app, list(args), env={"COLUMNS": "200"})
    return result.exit_code, result.output


def test_fetch_stores_every_reporters_availability(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, output, _ = _run(monkeypatch, workspace)
    assert code == 0, output
    reporters = pl.read_parquet(Path("data/raw/comtrade/availability_annual.parquet"))
    assert reporters.get_column("reporter_code").n_unique() > 1  # not only Egypt
    assert 818 in reporters.get_column("reporter_code").to_list()


def test_metrics_then_rank(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _run(monkeypatch, workspace)
    code, output = _invoke("metrics", "--config-dir", str(workspace))
    assert code == 0, output
    assert "base year 2024" in output
    tables = Path("outputs/tables")
    for name in ("market_by_year", "growth", "share_changes", "mirror_gaps", "data_quality"):
        assert (tables / f"{name}.parquet").exists()

    code, output = _invoke("rank", "--config-dir", str(workspace))
    assert code == 0, output
    assert "Water-pipe tobacco (moassel)" in output
    assert "It does not say what to import." in output
    ranking = pl.read_parquet(tables / "opportunity.parquet")
    assert ranking.get_column("rank").to_list() == [1, 2]
    assert ranking.get_column("why").str.starts_with("Rank ").all()


def test_metrics_needs_a_fetch_first(workspace: Path) -> None:
    code, output = _invoke("metrics", "--config-dir", str(workspace))
    assert code == 2
    assert "Run `radar fetch` first" in output


def test_rank_needs_metrics_first(workspace: Path) -> None:
    code, output = _invoke("rank", "--config-dir", str(workspace))
    assert code == 2
    assert "Run `radar metrics`" in output


def test_metrics_refuses_data_from_another_watchlist(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(monkeypatch, workspace)
    watchlist = {"products": [{"line": "Moassel renamed", "hs": ["240311"]}]}
    (workspace / "watchlist.yaml").write_text(yaml.safe_dump(watchlist), encoding="utf-8")
    code, output = _invoke("metrics", "--config-dir", str(workspace))
    assert code == 2
    assert "does not match the watchlist" in output
