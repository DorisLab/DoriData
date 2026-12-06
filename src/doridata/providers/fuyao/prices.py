"""Fuyao daily bars. The ETF product is explicitly forward adjusted."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import time

from ...contracts.provider import Capability, FieldSpec, Product, daily_products
from ...contracts.records import Fact
from ...model import Bar, Query, SourceError
from ...source import Capture, windows
from .api import Endpoint, FuyaoAPI, epoch_ms, items, market_date

STOCK_MARKETS = ("SH", "SZ", "BJ")
ETF_MARKETS = ("SH", "SZ")
STOCK_WINDOW_DAYS = 10 * 365
ETF_WINDOW_DAYS = 5 * 365

NATIVE_FIELDS = {
    "session": "date_ms",
    "open": "open_price",
    "high": "high_price",
    "low": "low_price",
    "close": "close_price",
    "volume": "volume",
    "amount": "turnover",
}

STOCK_DAILY = Capability(
    "fuyao", "fuyao", Endpoint.STOCK_HISTORY, "stock", STOCK_MARKETS, "shares", "CNY", access="account"
)
SESSION = FieldSpec("date_ms", "session", "Unix ms", "market date", "date")
ETF_FORWARD_DAILY = Product(
    "cn.etf.forward_adjusted_daily",
    Endpoint.ETF_HISTORY,
    (
        SESSION,
        *(
            FieldSpec(NATIVE_FIELDS[name], name, "CNY", "CNY", description="Vendor forward-adjusted price")
            for name in ("open", "high", "low", "close")
        ),
        FieldSpec("volume", "volume", "ETF units", "ETF units", "integer", True),
        FieldSpec("turnover", "amount", "CNY", "CNY", nullable=True),
    ),
    ("symbol", "session"),
    "1d",
    ("etf",),
    markets=ETF_MARKETS,
)
(_stock_product,) = daily_products((STOCK_DAILY,), NATIVE_FIELDS)
PRODUCTS = (replace(_stock_product, fields=(SESSION, *_stock_product.fields[1:])), ETF_FORWARD_DAILY)


def read_bars(api: FuyaoAPI, endpoint: Endpoint, query: Query, capture: Capture) -> Iterator[Bar]:
    stock = endpoint == Endpoint.STOCK_HISTORY
    for start, end in windows(query, STOCK_WINDOW_DAYS if stock else ETF_WINDOW_DAYS):
        params: dict[str, str | int] = {
            "thscode": query.symbol,
            "interval": "1d",
            "start": epoch_ms(start),
            "end": epoch_ms(end, time.max),
        }
        if stock:
            params["adjust"] = "none"
        data = api.get(endpoint, params, capture)
        if data is None:
            continue
        if data.get("thscode") != query.symbol or data.get("interval") != "1d":
            raise SourceError("invalid", "Fuyao daily identity or interval differs from the request")
        if "adjust" not in data or data["adjust"] != ("none" if stock else None):
            raise SourceError("invalid", "Fuyao daily price basis differs from the product")
        for row in items(data):
            session = market_date(row.get("date_ms"))
            if not start <= session <= end:
                raise SourceError("invalid", "Fuyao returned a daily bar outside its requested page")
            yield Bar.parse(
                session,
                row.get("open_price"),
                row.get("high_price"),
                row.get("low_price"),
                row.get("close_price"),
                row.get("volume"),
                amount=row.get("turnover"),
            )


def read_etf_prices(api: FuyaoAPI, query: Query, capture: Capture) -> Iterator[Fact]:
    for bar in read_bars(api, Endpoint.ETF_HISTORY, query, capture):
        values = {field.name: getattr(bar, field.name) for field in ETF_FORWARD_DAILY.fields}
        yield Fact(
            (query.symbol, bar.session.isoformat()),
            bar.session,
            values,
            missing={name: "source_null" for name, value in values.items() if value is None},
        )
