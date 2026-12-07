"""Shared HTTP plumbing for every source: polite rate limiting, retries with backoff, clear errors.

Each source gets its own :class:`HttpSource` so rate limits and call counts are tracked per source.
API keys travel in headers only, never in URLs, so they cannot leak into logs or error messages.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

import httpx
from pydantic import ValidationError

from trade_radar.config import HttpSettings

log = logging.getLogger(__name__)

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
_TRY_AGAIN_IN = re.compile(r"try again in (\d+(?:\.\d+)?) seconds?", re.IGNORECASE)

Sleep = Callable[[float], None]
Clock = Callable[[], float]
QueryParams = Mapping[str, str | int | Sequence[str]]


class SourceError(Exception):
    """A data source failed in a way the caller should report to the user."""

    def __init__(self, source: str, message: str) -> None:
        super().__init__(f"[{source}] {message}")
        self.source = source


class SourceHTTPError(SourceError):
    """The source answered with an HTTP error that retrying did not fix."""

    def __init__(self, source: str, status_code: int, url: str, body: str) -> None:
        snippet = " ".join(body.split())[:300]
        super().__init__(source, f"HTTP {status_code} from {url}: {snippet}")
        self.status_code = status_code


class SourceSchemaError(SourceError):
    """A response did not match the schema we expect: the API may have changed."""

    def __init__(self, source: str, field: str, detail: str) -> None:
        super().__init__(
            source, f"response does not match the expected schema at field '{field}': {detail}"
        )
        self.field = field


def schema_error(source: str, exc: ValidationError) -> SourceSchemaError:
    """Turn a pydantic error into a :class:`SourceSchemaError` naming the first bad field."""
    first = exc.errors()[0]
    field = ".".join(str(part) for part in first["loc"]) or "<root>"
    return SourceSchemaError(source, field, first["msg"])


def json_body(source: str, response: httpx.Response) -> object:
    try:
        return response.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise SourceSchemaError(source, "<body>", f"not valid JSON ({exc})") from exc


class RateLimiter:
    """Enforces a minimum interval between consecutive calls to one source."""

    def __init__(
        self, min_interval: float, clock: Clock = time.monotonic, sleep: Sleep = time.sleep
    ) -> None:
        if min_interval < 0:
            raise ValueError("min_interval must be >= 0")
        self._min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None

    def wait(self) -> None:
        now = self._clock()
        if self._last is not None:
            remaining = self._min_interval - (now - self._last)
            if remaining > 0:
                self._sleep(remaining)
                now = self._clock()
        self._last = now


@dataclass
class CallStats:
    requests: int = 0
    retries: int = 0


def parse_retry_after(response: httpx.Response) -> float | None:
    """Seconds the server asks us to wait (``Retry-After`` header or "try again in N seconds")."""
    header = response.headers.get("Retry-After")
    if header is not None:
        try:
            return max(0.0, float(header))
        except ValueError:
            pass  # HTTP-date form: fall back to the body or to backoff
    match = _TRY_AGAIN_IN.search(response.text)
    return float(match.group(1)) if match else None


def backoff_delay(attempt: int, base: float, cap: float) -> float:
    """Exponential backoff ``base * 2**attempt``, capped. No jitter, so tests stay deterministic."""
    return float(min(cap, base * (2**attempt)))


class HttpSource:
    """GET requests to one source, with rate limiting, retries and call accounting."""

    def __init__(
        self,
        name: str,
        client: httpx.Client,
        limiter: RateLimiter,
        *,
        max_retries: int,
        backoff_base: float,
        backoff_max: float,
        sleep: Sleep = time.sleep,
    ) -> None:
        self.name = name
        self._client = client
        self._limiter = limiter
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._backoff_max = backoff_max
        self._sleep = sleep
        self.stats = CallStats()

    @classmethod
    def from_settings(
        cls, name: str, client: httpx.Client, settings: HttpSettings, min_interval: float
    ) -> HttpSource:
        return cls(
            name,
            client,
            RateLimiter(min_interval),
            max_retries=settings.max_retries,
            backoff_base=settings.backoff_base_seconds,
            backoff_max=settings.backoff_max_seconds,
        )

    def get(
        self,
        url: str,
        *,
        params: QueryParams | None = None,
        headers: Mapping[str, str] | None = None,
        accept_status: frozenset[int] = frozenset(),
    ) -> httpx.Response:
        """GET ``url``. Statuses in ``accept_status`` are returned instead of raised."""
        attempt = 0
        while True:
            self._limiter.wait()
            self.stats.requests += 1
            try:
                response = self._client.get(url, params=params, headers=headers)
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise SourceError(self.name, f"network error calling {url}: {exc}") from exc
                delay = backoff_delay(attempt, self._backoff_base, self._backoff_max)
                log.warning("%s: network error (%s); retrying in %.1fs", self.name, exc, delay)
            else:
                if response.is_success or response.status_code in accept_status:
                    return response
                if response.status_code not in RETRYABLE_STATUS or attempt >= self._max_retries:
                    raise SourceHTTPError(self.name, response.status_code, url, response.text)
                asked = parse_retry_after(response)
                if asked is not None and asked > self._backoff_max:
                    raise SourceHTTPError(self.name, response.status_code, url, response.text)
                delay = (
                    asked
                    if asked is not None
                    else backoff_delay(attempt, self._backoff_base, self._backoff_max)
                )
                log.warning(
                    "%s: HTTP %d; retrying in %.1fs (attempt %d of %d)",
                    self.name,
                    response.status_code,
                    delay,
                    attempt + 1,
                    self._max_retries,
                )
            self.stats.retries += 1
            attempt += 1
            self._sleep(delay)


def build_http_client(settings: HttpSettings) -> httpx.Client:
    return httpx.Client(
        timeout=settings.timeout_seconds,
        headers={"User-Agent": settings.user_agent},
        follow_redirects=True,
    )
