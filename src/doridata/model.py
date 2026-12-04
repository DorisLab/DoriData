"""Instrument queries, numeric values and daily price bars."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

Asset = Literal["stock", "etf", "index", "rate", "directory", "future"]
Basis = Literal["unadjusted", "yahoo_native"]
State = Literal["trading", "suspended", "unknown"]
ASIAN_INDEX_MARKETS = ("HK", "JP", "KR", "TW")


class SourceError(Exception):
    def __init__(self, status: str, message: str, *, retry_after: float | None = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def day(value: str | date) -> date:
    if isinstance(value, str):
        return date.fromisoformat(value)
    if type(value) is not date:
        raise ValueError("Expected a market session date")
    return value


@dataclass(frozen=True)
class Query:
    symbol: str
    asset: Asset
    start: date
    end: date
    basis: Basis = "unadjusted"
    expected_sessions: tuple[date, ...] | None = None

    def __post_init__(self) -> None:
        if self.asset == "directory":
            if not re.fullmatch(r"[A-Z]{2}", self.symbol) or self.basis != "unadjusted":
                raise ValueError("Use a two-letter directory region and source-reported values")
        elif self.asset == "rate":
            if not re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,31}\.[A-Z]{2}", self.symbol):
                raise ValueError("Use a series identifier and two-letter market such as CURVE.GB")
            if self.basis != "unadjusted":
                raise ValueError("Rates use source-reported values")
        elif self.asset == "future":
            if not re.fullmatch(r"[A-Z0-9][A-Z0-9=._-]{0,24}\.[A-Z]{2}", self.symbol):
                raise ValueError("Use a futures identifier with the registered market suffix")
        elif self.market == "US":
            if self.asset not in ("etf", "index") or not re.fullmatch(
                r"[A-Z][A-Z0-9.-]{0,14}\.US", self.symbol
            ):
                raise ValueError("Use a US ETF or index symbol such as KWEB.US or NDX.US")
        elif self.asset == "index" and self.market in ASIAN_INDEX_MARKETS:
            if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,14}\.(?:HK|JP|KR|TW)", self.symbol):
                raise ValueError("Use a provider index identifier with an Asian market suffix")
        elif self.asset == "index":
            if not re.fullmatch(
                r"(?:000[0-9]{3}\.SH|(?:399|970|980)[0-9]{3}\.SZ|899[0-9]{3}\.BJ|(?:[0-9]{6}|H[0-9]{5})\.CSI|[0-9]{6}\.SI)",
                self.symbol,
            ):
                raise ValueError("Use a supported domestic index identifier and its registered suffix")
        elif not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", self.symbol):
            raise ValueError("Use an explicit symbol such as 600519.SH or 510300.SH")
        if self.basis not in ("unadjusted", "yahoo_native"):
            raise ValueError("Unknown asset or price basis")
        prefixes = {
            ("SH", "stock"): ("60", "68"),
            ("SZ", "stock"): ("00", "30"),
            ("BJ", "stock"): ("4", "8", "92"),
            ("SH", "etf"): ("5",),
            ("SZ", "etf"): ("15",),
        }
        if (
            self.asset not in ("rate", "index", "directory", "future")
            and self.market != "US"
            and not self.code.startswith(prefixes.get((self.market, self.asset), ()))
        ):
            raise ValueError("Symbol is outside the supported stock/ETF code families for this market")
        if type(self.start) is not date or type(self.end) is not date or self.end < self.start:
            raise ValueError("Expected an inclusive, ordered date range")
        if self.expected_sessions is not None:
            sessions = tuple(self.expected_sessions)
            if len(set(sessions)) != len(sessions) or any(
                type(d) is not date or not self.start <= d <= self.end for d in sessions
            ):
                raise ValueError("Expected sessions must be unique dates inside the query")
            object.__setattr__(self, "expected_sessions", tuple(sorted(sessions)))

    @classmethod
    def daily(
        cls,
        symbol: str,
        start: str | date,
        end: str | date,
        *,
        asset: Asset,
        basis: Basis = "unadjusted",
        expected_sessions: tuple[str | date, ...] | None = None,
    ) -> Query:
        sessions = None if expected_sessions is None else tuple(day(d) for d in expected_sessions)
        return cls(symbol.upper(), asset, day(start), day(end), basis, sessions)

    @classmethod
    def rate(
        cls,
        symbol: str,
        start: str | date,
        end: str | date,
        *,
        expected_sessions: tuple[str | date, ...] | None = None,
    ) -> Query:
        """Query a source-defined rate series by its inclusive observation dates."""
        return cls.daily(symbol, start, end, asset="rate", expected_sessions=expected_sessions)

    @classmethod
    def directory(cls, region: str, start: str | date, end: str | date | None = None) -> Query:
        """Query a whole region's reference observations, optionally over a date range."""
        return cls(region.upper(), "directory", day(start), day(start if end is None else end))

    @property
    def region(self) -> str:
        if self.asset in ("rate", "directory", "future") or self.market in ("US", *ASIAN_INDEX_MARKETS):
            return self.market.lower()
        return "cn"

    @property
    def code(self) -> str:
        return self.symbol.rsplit(".", 1)[0]

    @property
    def market(self) -> str:
        return self.symbol.rsplit(".", 1)[-1]

    @property
    def prefixed(self) -> str:
        return self.market.lower() + self.code


def number(value: object) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (ValueError, InvalidOperation) as exc:
        raise SourceError("invalid", "Source returned a non-numeric value") from exc
    if not result.is_finite():
        raise SourceError("invalid", "Source returned a non-finite value")
    return result


def whole_volume(value: object) -> int:
    size = number(value)
    if size < 0 or size != size.to_integral_value():
        raise SourceError("invalid", "Volume must be a whole number of shares or ETF units")
    return int(size)


@dataclass(frozen=True)
class Bar:
    session: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int | None
    amount: Decimal | None = None
    state: State = "unknown"

    def __post_init__(self) -> None:
        if type(self.session) is not date or self.state not in ("trading", "suspended", "unknown"):
            raise SourceError("invalid", "Invalid session or trading state")
        for field in ("open", "high", "low", "close"):
            object.__setattr__(self, field, number(getattr(self, field)))
        if not 0 < self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high:
            raise SourceError("invalid", f"{self.session}: invalid OHLC bounds")
        if self.volume is not None:
            object.__setattr__(self, "volume", whole_volume(self.volume))
        if self.amount is not None:
            amount = number(self.amount)
            if amount < 0:
                raise SourceError("invalid", f"{self.session}: negative turnover")
            object.__setattr__(self, "amount", amount)

    @classmethod
    def parse(
        cls,
        session: str | date,
        opening: object,
        high: object,
        low: object,
        close: object,
        volume: object | None,
        *,
        volume_scale: int = 1,
        amount: object | None = None,
        amount_scale: int = 1,
        state: State = "unknown",
    ) -> Bar:
        size = None if volume is None else whole_volume(number(volume) * volume_scale)
        turnover = None if amount is None else number(amount) * amount_scale
        return cls(
            day(session), number(opening), number(high), number(low), number(close), size, turnover, state
        )
