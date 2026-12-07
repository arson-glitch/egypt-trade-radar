from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from conftest import SleepRecorder
from trade_radar.sources.base import (
    HttpSource,
    RateLimiter,
    SourceError,
    SourceHTTPError,
    backoff_delay,
    parse_retry_after,
)

MakeSource = Callable[..., tuple[HttpSource, SleepRecorder]]


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_rate_limiter_spaces_calls() -> None:
    clock = FakeClock()
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        clock.sleep(seconds)

    limiter = RateLimiter(1.2, clock=clock, sleep=sleep)
    limiter.wait()  # first call: no wait
    clock.now += 0.2
    limiter.wait()  # 0.2 s since last call: waits the remaining 1.0 s
    clock.now += 5.0
    limiter.wait()  # long gap: no wait
    assert slept == [pytest.approx(1.0)]


def test_backoff_is_exponential_and_capped() -> None:
    assert [backoff_delay(a, 2.0, 10.0) for a in range(4)] == [2.0, 4.0, 8.0, 10.0]


def test_retry_after_header_and_comtrade_body() -> None:
    with_header = httpx.Response(429, headers={"Retry-After": "7"})
    assert parse_retry_after(with_header) == 7.0
    comtrade_style = httpx.Response(
        429, json={"statusCode": 429, "message": "Rate limit is exceeded. Try again in 3 seconds."}
    )
    assert parse_retry_after(comtrade_style) == 3.0
    assert parse_retry_after(httpx.Response(503, text="busy")) is None


def test_retries_on_429_then_succeeds(make_source: MakeSource) -> None:
    replies = iter(
        [
            httpx.Response(
                429, json={"message": "Rate limit is exceeded. Try again in 3 seconds."}
            ),
            httpx.Response(503),
            httpx.Response(200, json={"ok": True}),
        ]
    )
    source, sleeps = make_source(lambda request: next(replies))
    response = source.get("https://example.test/data")
    assert response.json() == {"ok": True}
    assert sleeps.calls == [3.0, 2.0]  # server-requested wait, then backoff for attempt 1
    assert source.stats.requests == 3
    assert source.stats.retries == 2


def test_gives_up_after_max_retries(make_source: MakeSource) -> None:
    source, _ = make_source(lambda request: httpx.Response(503, text="down"), max_retries=2)
    with pytest.raises(SourceHTTPError) as excinfo:
        source.get("https://example.test/data")
    assert excinfo.value.status_code == 503
    assert "[test]" in str(excinfo.value)
    assert source.stats.requests == 3


def test_does_not_retry_client_errors(make_source: MakeSource) -> None:
    source, sleeps = make_source(lambda request: httpx.Response(404, text="no such thing"))
    with pytest.raises(SourceHTTPError, match="HTTP 404"):
        source.get("https://example.test/missing")
    assert source.stats.requests == 1
    assert sleeps.calls == []


def test_long_server_wait_is_a_hard_failure(make_source: MakeSource) -> None:
    # e.g. a daily quota reset hours away: fail now rather than hang.
    source, sleeps = make_source(
        lambda request: httpx.Response(429, headers={"Retry-After": "3600"}), backoff_max=60
    )
    with pytest.raises(SourceHTTPError, match="HTTP 429"):
        source.get("https://example.test/data")
    assert sleeps.calls == []


def test_accepted_status_is_returned(make_source: MakeSource) -> None:
    source, _ = make_source(lambda request: httpx.Response(401, json={"statusCode": 401}))
    response = source.get("https://example.test/keyed", accept_status=frozenset({401}))
    assert response.status_code == 401


def test_network_errors_are_retried_then_reported(make_source: MakeSource) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    source, sleeps = make_source(handler, max_retries=1)
    with pytest.raises(SourceError, match="network error"):
        source.get("https://example.test/data")
    assert len(sleeps.calls) == 1
