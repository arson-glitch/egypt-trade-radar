"""Shared test fixtures. Tests never touch the network: every HTTP call goes to a MockTransport."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from trade_radar.sources.base import HttpSource, RateLimiter

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = REPO_ROOT / "tests" / "fixtures"
CONFIG_DIR = REPO_ROOT / "config"

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def _block_live_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _refuse(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        raise RuntimeError(f"live network call blocked in tests: {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _refuse)


def fixture_bytes(relative: str) -> bytes:
    return (FIXTURES / relative).read_bytes()


class SleepRecorder:
    """Stands in for time.sleep and remembers every requested delay."""

    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
def make_source() -> Callable[..., tuple[HttpSource, SleepRecorder]]:
    def _make(
        handler: Handler, *, name: str = "test", max_retries: int = 3, backoff_max: float = 30.0
    ) -> tuple[HttpSource, SleepRecorder]:
        sleeps = SleepRecorder()
        client = httpx.Client(transport=httpx.MockTransport(handler))
        source = HttpSource(
            name,
            client,
            RateLimiter(0, sleep=sleeps),
            max_retries=max_retries,
            backoff_base=1.0,
            backoff_max=backoff_max,
            sleep=sleeps,
        )
        return source, sleeps

    return _make
