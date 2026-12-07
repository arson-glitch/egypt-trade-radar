"""Eurostat Comext client (https://ec.europa.eu/eurostat/api/comext/dissemination).

Phase 0 covers what ``radar sources check`` needs: the dataset's last update and the latest month
with EU exports to the reporter. CN8 downloads arrive in Phase 4.

Comext gotchas found on 2026-12-07 (see docs/DATA_SOURCES.md):

* The time dimension includes future months with no values, so "latest month" means the latest
  month that actually has an observation.
* Use ``sinceTimePeriod=YYYY-MM``; ``startPeriod`` is rejected with an unrelated error message.
* Quantities come in units of 100 kg and values in EUR.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from xml.etree.ElementTree import Element

import defusedxml.ElementTree as SafeET
from defusedxml import DefusedXmlException
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from trade_radar.sources.base import (
    HttpSource,
    SourceSchemaError,
    json_body,
    schema_error,
)

SOURCE = "eurostat"
EXPORT_FLOW = "2"

_NS = {
    "s": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure",
    "c": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common",
}
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"


@dataclass(frozen=True)
class DataflowInfo:
    dataset: str
    name: str
    data_updated: datetime | None


def _parse_timestamp(text: str) -> datetime:
    # Eurostat writes offsets as +0100, which fromisoformat on Python 3.11 rejects.
    return datetime.strptime(text.strip(), "%Y-%m-%dT%H:%M:%S%z")


def parse_dataflow(xml_text: str, dataset: str) -> DataflowInfo:
    try:
        root: Element = SafeET.fromstring(xml_text)
    except (SafeET.ParseError, DefusedXmlException) as exc:
        raise SourceSchemaError(SOURCE, "<body>", f"not valid SDMX XML ({exc})") from exc
    flow = next(
        (el for el in root.iterfind(".//s:Dataflow", _NS) if el.get("id") == dataset),
        None,
    )
    if flow is None:
        raise SourceSchemaError(SOURCE, f"Dataflow[{dataset}]", "dataset is not listed")
    name = next(
        (el.text for el in flow.iterfind("c:Name", _NS) if el.get(_XML_LANG) == "en" and el.text),
        None,
    )
    if name is None:
        raise SourceSchemaError(SOURCE, f"Dataflow[{dataset}].Name", "no English name")
    updated: datetime | None = None
    for annotation in flow.iterfind("c:Annotations/c:Annotation", _NS):
        if annotation.findtext("c:AnnotationType", namespaces=_NS) == "UPDATE_DATA":
            title = annotation.findtext("c:AnnotationTitle", namespaces=_NS)
            if title:
                try:
                    updated = _parse_timestamp(title)
                except ValueError as exc:
                    raise SourceSchemaError(
                        SOURCE, "Annotation[UPDATE_DATA].AnnotationTitle", str(exc)
                    ) from exc
    return DataflowInfo(dataset=dataset, name=name.strip(), data_updated=updated)


class _Category(BaseModel):
    model_config = ConfigDict(extra="ignore")

    index: dict[str, int] | list[str]

    def ordered_codes(self) -> list[str]:
        if isinstance(self.index, list):
            return list(self.index)
        return [code for code, _ in sorted(self.index.items(), key=lambda item: item[1])]


class _Dimension(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: _Category


class JsonStatDataset(BaseModel):
    """The subset of a JSON-stat 2.0 dataset that we rely on."""

    model_config = ConfigDict(extra="ignore")

    id: list[str]
    size: list[int]
    dimension: dict[str, _Dimension]
    value: dict[str, float] | list[float | None]
    updated: str | None = None

    @model_validator(mode="after")
    def _consistent_shape(self) -> JsonStatDataset:
        if len(self.id) != len(self.size):
            raise ValueError("'id' and 'size' have different lengths")
        for dim, size in zip(self.id, self.size, strict=True):
            if dim not in self.dimension:
                raise ValueError(f"dimension '{dim}' is listed in 'id' but not described")
            if len(self.dimension[dim].category.ordered_codes()) != size:
                raise ValueError(f"dimension '{dim}' does not have {size} categories")
        return self


@dataclass(frozen=True)
class Observation:
    coords: Mapping[str, str]
    value: float


def parse_jsonstat(payload: object) -> JsonStatDataset:
    try:
        return JsonStatDataset.model_validate(payload)
    except ValidationError as exc:
        raise schema_error(SOURCE, exc) from exc


def iter_observations(dataset: JsonStatDataset) -> Iterator[Observation]:
    """Yield every non-missing cell with its category code per dimension (row-major layout)."""
    codes = [dataset.dimension[dim].category.ordered_codes() for dim in dataset.id]
    strides = [1] * len(dataset.size)
    for i in range(len(dataset.size) - 2, -1, -1):
        strides[i] = strides[i + 1] * dataset.size[i + 1]
    total = strides[0] * dataset.size[0] if dataset.size else 0

    cells: Iterator[tuple[int, float | None]]
    if isinstance(dataset.value, dict):
        cells = ((int(key), val) for key, val in dataset.value.items())
    else:
        cells = iter(enumerate(dataset.value))

    for flat, val in cells:
        if val is None:
            continue
        if not 0 <= flat < total:
            raise SourceSchemaError(SOURCE, "value", f"cell index {flat} outside the cube")
        coords: dict[str, str] = {}
        remainder = flat
        for dim, stride, dim_codes in zip(dataset.id, strides, codes, strict=True):
            position, remainder = divmod(remainder, stride)
            coords[dim] = dim_codes[position]
        yield Observation(coords=coords, value=float(val))


def latest_period(dataset: JsonStatDataset, time_dimension: str = "time") -> str | None:
    """Latest period that has at least one observation (empty future periods are ignored)."""
    periods = [obs.coords[time_dimension] for obs in iter_observations(dataset)]
    return max(periods) if periods else None


class EurostatClient:
    def __init__(self, http: HttpSource, base_url: str, dataset: str) -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self.dataset = dataset

    def dataflow(self) -> DataflowInfo:
        response = self._http.get(f"{self._base}/sdmx/2.1/dataflow/ESTAT/{self.dataset}")
        return parse_dataflow(response.text, self.dataset)

    def latest_export_month(self, reporter: str, partner: str, since: str) -> str | None:
        """Latest month (``YYYY-MM``) with total exports from ``reporter`` to ``partner``."""
        response = self._http.get(
            f"{self._base}/statistics/1.0/data/{self.dataset}",
            params={
                "format": "JSON",
                "lang": "EN",
                "freq": "M",
                "reporter": reporter,
                "partner": partner,
                "product": "TOTAL",
                "flow": EXPORT_FLOW,
                "indicators": "VALUE_IN_EUROS",
                "sinceTimePeriod": since,
            },
        )
        return latest_period(parse_jsonstat(json_body(SOURCE, response)))
