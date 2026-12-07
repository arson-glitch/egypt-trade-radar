from __future__ import annotations

from pathlib import Path

import pytest

from conftest import CONFIG_DIR
from trade_radar.config import ConfigError, load_settings, load_watchlist


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "watchlist.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_repo_config_files_load() -> None:
    settings = load_settings(CONFIG_DIR / "settings.yaml")
    watchlist = load_watchlist(CONFIG_DIR / "watchlist.yaml")
    assert settings.reporter.comtrade_code == 818
    assert settings.years.start == 2015
    assert settings.years.end == "latest"
    assert "040210" in watchlist.all_codes()
    assert len(watchlist.all_codes()) == len(set(watchlist.all_codes()))


def test_unquoted_octal_looking_code_is_rejected(tmp_path: Path) -> None:
    # YAML 1.1 reads unquoted 040210 as octal 16520: the loader must refuse it.
    path = _write(tmp_path, "products:\n  - line: Milk powder\n    hs: [040210]\n")
    with pytest.raises(ConfigError, match="not a quoted string"):
        load_watchlist(path)


def test_unquoted_plain_number_code_is_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path, "products:\n  - line: Raw tobacco\n    hs: [2401]\n")
    with pytest.raises(ConfigError, match="not a quoted string"):
        load_watchlist(path)


@pytest.mark.parametrize("code", ["24", "24011", "2401100", "24O1", ""])
def test_malformed_codes_are_rejected(tmp_path: Path, code: str) -> None:
    path = _write(tmp_path, f'products:\n  - line: X\n    hs: ["{code}"]\n')
    with pytest.raises(ConfigError, match="4 or 6 digits"):
        load_watchlist(path)


def test_nested_codes_across_lines_are_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        'products:\n  - line: Olive oil\n    hs: ["1509"]\n'
        '  - line: Extra virgin\n    hs: ["150920"]\n',
    )
    with pytest.raises(ConfigError, match="double counted"):
        load_watchlist(path)


def test_duplicate_line_names_are_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        'products:\n  - line: Coffee\n    hs: ["0901"]\n  - line: Coffee\n    hs: ["2101"]\n',
    )
    with pytest.raises(ConfigError, match="unique"):
        load_watchlist(path)


def test_unknown_keys_are_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path, 'products:\n  - line: Coffee\n    hs: ["0901"]\n    hscode: x\n')
    with pytest.raises(ConfigError, match="hscode"):
        load_watchlist(path)


def test_end_year_before_start_is_rejected(tmp_path: Path) -> None:
    text = (CONFIG_DIR / "settings.yaml").read_text(encoding="utf-8")
    text = text.replace("end: latest", "end: 2010")
    path = tmp_path / "settings.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=r"before years\.start"):
        load_settings(path)


def test_missing_file_gives_clear_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Cannot read config file"):
        load_settings(tmp_path / "nope.yaml")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("growth_window: 5 ", "growth_window: 4 ", r"must be one of analysis\.growth_windows"),
        (
            "weights: {market_size: 0.30, growth: 0.30, diversification: 0.20, price_spread: 0.20}",
            "weights: {market_size: 0, growth: 0, diversification: 0, price_spread: 0}",
            "at least one ranking weight",
        ),
        ("fair_from: 50", "fair_from: 90", "fair_from must not be above good_from"),
        ("growth_windows: [3, 5]", "growth_windows: [3, 3]", "distinct whole years"),
        ("chart_origins: 6 ", "chart_origins: 7 ", r"report\.chart_origins"),
    ],
)
def test_bad_metric_settings_are_rejected(tmp_path: Path, old: str, new: str, message: str) -> None:
    text = (CONFIG_DIR / "settings.yaml").read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / "settings.yaml"
    path.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_settings(path)
