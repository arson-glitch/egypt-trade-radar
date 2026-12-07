"""Raw-response cache and API quota tracking.

One cache entry per (source, reporter, partner, hs, period, flow), stored as
``<root>/<source>/reporter=<r>/partner=<p>/flow=<f>/period=<y>/hs=<code>.parquet`` with a
``.meta.json`` sidecar. The sidecar is written last, so an entry without one is incomplete and is
fetched again. An entry with zero rows is a valid answer ("no trade reported") and is cached too.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl

ALL = "all"


@dataclass(frozen=True, order=True)
class CacheKey:
    source: str
    reporter: str
    partner: str
    hs: str
    period: str
    flow: str

    def stem(self) -> Path:
        return (
            Path(self.source)
            / f"reporter={self.reporter}"
            / f"partner={self.partner}"
            / f"flow={self.flow}"
            / f"period={self.period}"
            / f"hs={self.hs}"
        )


@dataclass(frozen=True)
class CacheMeta:
    key: CacheKey
    fetched_at: datetime
    records: int
    endpoint: str
    request: dict[str, str]
    dataset_last_released: datetime | None

    def to_json(self) -> str:
        payload = asdict(self)
        payload["fetched_at"] = self.fetched_at.isoformat()
        payload["dataset_last_released"] = (
            self.dataset_last_released.isoformat() if self.dataset_last_released else None
        )
        return json.dumps(payload, indent=1, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> CacheMeta:
        payload = json.loads(text)
        released = payload["dataset_last_released"]
        return cls(
            key=CacheKey(**payload["key"]),
            fetched_at=datetime.fromisoformat(payload["fetched_at"]),
            records=int(payload["records"]),
            endpoint=str(payload["endpoint"]),
            request={str(k): str(v) for k, v in payload["request"].items()},
            dataset_last_released=datetime.fromisoformat(released) if released else None,
        )


class RawCache:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _paths(self, key: CacheKey) -> tuple[Path, Path]:
        stem = self.root / key.stem()
        return stem.with_suffix(".parquet"), stem.with_suffix(".meta.json")

    def has(self, key: CacheKey) -> bool:
        data, meta = self._paths(key)
        return data.exists() and meta.exists()

    def write(self, frame: pl.DataFrame, meta: CacheMeta) -> None:
        data_path, meta_path = self._paths(meta.key)
        data_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.unlink(missing_ok=True)  # entry is incomplete until the sidecar is back
        tmp = data_path.with_suffix(".parquet.tmp")
        frame.write_parquet(tmp)
        tmp.replace(data_path)
        meta_path.write_text(meta.to_json() + "\n", encoding="utf-8")

    def read(self, key: CacheKey) -> pl.DataFrame:
        return pl.read_parquet(self._paths(key)[0])

    def read_meta(self, key: CacheKey) -> CacheMeta:
        return CacheMeta.from_json(self._paths(key)[1].read_text(encoding="utf-8"))

    def iter_keys(self, source: str) -> Iterator[CacheKey]:
        base = self.root / source
        if not base.exists():
            return
        for meta_path in sorted(base.rglob("hs=*.meta.json")):
            yield CacheMeta.from_json(meta_path.read_text(encoding="utf-8")).key


def utc_today() -> date:
    return datetime.now(UTC).date()


class QuotaTracker:
    """Counts keyed API calls per UTC day in a small JSON file, so limits hold across runs."""

    def __init__(self, path: Path, daily_limit: int, today: Callable[[], date] = utc_today) -> None:
        self._path = path
        self.daily_limit = daily_limit
        self._today = today

    def used_today(self) -> int:
        if not self._path.exists():
            return 0
        payload = json.loads(self._path.read_text(encoding="utf-8"))
        return int(payload["calls"]) if payload.get("date") == self._today().isoformat() else 0

    def remaining(self) -> int:
        return max(0, self.daily_limit - self.used_today())

    def record(self, calls: int = 1) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"date": self._today().isoformat(), "calls": self.used_today() + calls}
        self._path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
