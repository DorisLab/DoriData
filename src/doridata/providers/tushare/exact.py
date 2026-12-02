"""Fetch exact stock/session keys using the native Tushare daily product."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Protocol

from ...model import Bar, Query, SourceError, day
from ...source import Artifact, Capture, Sink
from ...transport.http import HttpTransport
from .daily import Tushare, parse_tushare_daily

DAILY_ROW_LIMIT = 6000
MAX_PAGE_SPAN = timedelta(days=365)
StockDay = tuple[str, date]
NativeRow = Mapping[str, object]


@dataclass(frozen=True)
class DailyPage:
    symbol: str
    start: date
    end: date
    rows: Sequence[NativeRow]
    requests: tuple[dict, ...] = ()
    artifacts: tuple[Artifact, ...] = ()
    status: str = "ok"
    message: str = ""
    retry_after: float | None = None


class DailyPageReader(Protocol):
    def __call__(self, symbol: str, start: date, end: date) -> DailyPage: ...


class DailyFeed:
    """Use the configured credential, rate limiter, HTTP transport and optional evidence sink."""

    def __init__(
        self, provider: Tushare, *, http: HttpTransport | None = None, evidence: Sink | None = None
    ):
        self.provider = provider
        self.http = http or HttpTransport()
        self.evidence = evidence

    def __call__(self, symbol: str, start: date, end: date) -> DailyPage:
        capture = Capture("tushare", symbol, self.evidence, http=self.http)
        params = {
            "ts_code": symbol,
            "start_date": start.strftime("%Y%m%d"),
            "end_date": end.strftime("%Y%m%d"),
        }
        rows = ()
        status, message, retry_after = "ok", "", None
        try:
            with self.http.session():
                rows = self.provider.query("daily", (), params, capture)
        except SourceError as exc:
            status, message, retry_after = exc.status, str(exc), exc.retry_after
        except (KeyError, TypeError, ValueError) as exc:
            status, message = "invalid", f"Unexpected native daily table ({type(exc).__name__})"
        return DailyPage(
            symbol,
            start,
            end,
            rows,
            tuple(capture.requests),
            tuple(capture.artifacts),
            status,
            message,
            retry_after,
        )


@dataclass(frozen=True)
class StockDayResult:
    symbol: str
    session: date
    status: str
    message: str = ""
    native: NativeRow | None = field(default=None, repr=False)
    bar: Bar | None = None
    retry_after: float | None = None


def _page_keys(keys: Iterable[StockDay]):
    grouped: dict[str, set[date]] = defaultdict(set)
    for symbol, session in keys:
        if type(session) is not date:
            raise ValueError("Supply stock keys with a market date")
        if session in grouped[symbol]:
            raise ValueError("Duplicate requested stock/session key")
        grouped[symbol].add(session)
    for symbol, dates in sorted(grouped.items()):
        ordered = sorted(dates)
        Query.daily(symbol, ordered[0], ordered[-1], asset="stock")
        first = 0
        for idx, session in enumerate(ordered):
            if session - ordered[first] > MAX_PAGE_SPAN:
                yield symbol, ordered[first:idx]
                first = idx
        yield symbol, ordered[first:]


def _resolve(page: DailyPage, symbol: str, dates: Sequence[date]) -> Iterable[StockDayResult]:
    status, message = page.status, page.message
    selected: dict[date, list[NativeRow]] = defaultdict(list)
    if (page.symbol, page.start, page.end) != (symbol, dates[0], dates[-1]):
        status, message = "invalid", "Page scope differs from the requested stock or range"
    if status == "ok":
        try:
            if len(page.rows) >= DAILY_ROW_LIMIT:
                raise SourceError("truncated", "Daily response reached the provider row limit")
            wanted = set(dates)
            for row in page.rows:
                if row["ts_code"] != symbol:
                    raise SourceError("invalid", "Daily response contains another instrument")
                session = day(row["trade_date"])
                if session in wanted:
                    selected[session].append(row)
        except SourceError as exc:
            status, message = exc.status, str(exc)
        except (KeyError, TypeError, ValueError):
            status, message = "invalid", "Invalid native daily identity or date"
    for session in dates:
        if status != "ok":
            yield StockDayResult(symbol, session, status, message, retry_after=page.retry_after)
            continue
        rows = selected.get(session, ())
        if not rows:
            yield StockDayResult(
                symbol, session, "missing", "Source returned no row for the requested session"
            )
        elif len(rows) != 1:
            yield StockDayResult(
                symbol, session, "invalid", "Duplicate source rows for the requested session"
            )
        else:
            raw = rows[0]
            try:
                bar = parse_tushare_daily(symbol, raw)
            except (SourceError, KeyError, TypeError, ValueError):
                yield StockDayResult(symbol, session, "invalid", "Invalid native OHLC or volume", raw)
            else:
                yield StockDayResult(symbol, session, "ok", native=raw, bar=bar)


def collect_daily_keys(
    keys: Iterable[StockDay],
    reader: DailyPageReader,
    *,
    on_page: Callable[[DailyPage], None] | None = None,
    on_result: Callable[[StockDayResult], None] | None = None,
) -> tuple[StockDayResult, ...]:
    """Return one outcome per requested key. Hosts may checkpoint outcomes and resubmit unresolved keys."""
    results = []
    for symbol, dates in _page_keys(keys):
        page = reader(symbol, dates[0], dates[-1])
        if on_page is not None:
            on_page(page)
        for result in _resolve(page, symbol, dates):
            if on_result is not None:
                on_result(result)
            results.append(result)
    return tuple(results)
