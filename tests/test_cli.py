"""End-to-end test of ``radar sources check`` against recorded fixtures."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from conftest import CONFIG_DIR, fixture_bytes
from trade_radar import cli

runner = CliRunner()
RunCheck = Callable[..., tuple[int, str]]


def _fast_config(tmp_path: Path) -> Path:
    """Repo config with rate-limit pauses set to zero so the test runs instantly."""
    settings = yaml.safe_load((CONFIG_DIR / "settings.yaml").read_text(encoding="utf-8"))
    settings["comtrade"]["min_seconds_between_calls"] = 0
    settings["eurostat"]["min_seconds_between_calls"] = 0
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "settings.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    (config_dir / "watchlist.yaml").write_bytes((CONFIG_DIR / "watchlist.yaml").read_bytes())
    return config_dir


def _router(key_ok: bool) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/public/v1/getDA/C/A/HS":
            return httpx.Response(200, content=fixture_bytes("comtrade/getda_annual_egy.json"))
        if path == "/public/v1/getDA/C/M/HS":
            return httpx.Response(200, content=fixture_bytes("comtrade/getda_monthly_egy.json"))
        if path == "/data/v1/getDA/C/A/HS":
            if key_ok:
                return httpx.Response(200, content=fixture_bytes("comtrade/getda_annual_egy.json"))
            return httpx.Response(401, content=fixture_bytes("comtrade/error_invalid_key.json"))
        if path.endswith("/dataflow/ESTAT/DS-045409"):
            return httpx.Response(200, content=fixture_bytes("eurostat/dataflow_ds045409.xml"))
        if path.endswith("/statistics/1.0/data/DS-045409"):
            return httpx.Response(200, content=fixture_bytes("eurostat/latest_total_eu27_eg.json"))
        return httpx.Response(404, text=f"unexpected path {path}")

    return httpx.MockTransport(handler)


@pytest.fixture
def run_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RunCheck:
    monkeypatch.chdir(tmp_path)  # no stray .env is picked up
    config_dir = _fast_config(tmp_path)

    def _run(*, api_key: str | None, key_ok: bool = True) -> tuple[int, str]:
        if api_key is None:
            monkeypatch.delenv("COMTRADE_API_KEY", raising=False)
        else:
            monkeypatch.setenv("COMTRADE_API_KEY", api_key)
        monkeypatch.setattr(
            cli, "build_http_client", lambda settings: httpx.Client(transport=_router(key_ok))
        )
        result = runner.invoke(
            cli.app, ["sources", "check", "--config-dir", str(config_dir)], env={"COLUMNS": "200"}
        )
        return result.exit_code, result.output

    return _run


def test_check_without_key_warns_but_passes(run_check: RunCheck) -> None:
    code, output = run_check(api_key=None)
    assert code == 0, output
    assert "COMTRADE_API_KEY is not set" in output
    assert "2025 (H6" in output
    assert "2015-2021 H4 (HS2012); 2022-2025 H6 (HS2022)" in output
    assert "2026-08" in output
    assert "2026-09 (EU27_2020 exports to EG)" in output
    assert "capmas" in output


def test_check_with_valid_key(run_check: RunCheck) -> None:
    code, output = run_check(api_key="good-key")
    assert code == 0, output
    assert "Key accepted" in output


def test_check_with_invalid_key_fails(run_check: RunCheck) -> None:
    code, output = run_check(api_key="bad-key", key_ok=False)
    assert code == 1
    assert "Key rejected" in output
    assert "bad-key" not in output  # the key itself is never printed


def test_bad_config_exits_with_code_2(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "settings.yaml").write_text("reporter: {}\n", encoding="utf-8")
    (config_dir / "watchlist.yaml").write_text("products: []\n", encoding="utf-8")
    result = runner.invoke(cli.app, ["sources", "check", "--config-dir", str(config_dir)])
    assert result.exit_code == 2
    assert "Config error" in result.output
