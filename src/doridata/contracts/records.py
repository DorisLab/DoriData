"""Typed dataset requests, observations and field provenance."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import TypeAlias

from ..model import Query
from ..source import Artifact

Scalar: TypeAlias = str | int | Decimal | date | datetime | None


def is_price_bar_dataset(dataset: str) -> bool:
    """Only daily security prices use OHLC routing and bar validation."""
    return dataset.endswith((".stock.daily", ".etf.daily", ".index.daily"))


@dataclass(frozen=True)
class DataQuery:
    instrument: Query
    dataset: str
    fields: tuple[str, ...] = ()
    as_of: datetime | None = None

    def __post_init__(self):
        if not self.dataset.startswith(f"{self.instrument.region}.{self.instrument.asset}."):
            raise ValueError("Dataset does not apply to this asset")
        if self.as_of is not None and self.as_of.utcoffset() is None:
            raise ValueError("as_of must include a UTC offset")
        if len(self.fields) != len(set(self.fields)):
            raise ValueError("Duplicate requested field")


@dataclass(frozen=True)
class FieldOrigin:
    source: str
    upstream: str
    endpoint: str
    native: str
    native_unit: str
    unit: str
    schema_version: str
    observed_at: datetime
    evidence: tuple[str, ...]
    comparison: str = "single_source"
    parser_version: str = "1"


@dataclass(frozen=True)
class Fact:
    key: tuple[str, ...]
    session: date
    values: dict[str, Scalar]
    announced_on: date | None = None
    origins: dict[str, FieldOrigin] = field(default_factory=dict)
    missing: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class DataAttempt:
    source: str
    origin: str
    endpoint: str
    status: str
    message: str
    rows: int
    observed_at: datetime
    artifacts: tuple[Artifact, ...]
    retry_after: float | None = None
    requests: tuple[dict, ...] = ()
    role: str = "candidate"
    parser_version: str = "1"
    missing_sessions: tuple[date, ...] = ()
    last_session: date | None = None


@dataclass(frozen=True)
class DataResult:
    query: DataQuery
    rows: tuple[Fact, ...]
    attempts: tuple[DataAttempt, ...]
    status: str
    revision: str
    run_id: str
    source: str | None = None
    observed_at: datetime | None = None
    differences: tuple = ()
    missing_sessions: tuple[date, ...] = ()
