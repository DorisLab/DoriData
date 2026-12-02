"""Normalized Tushare stock and ETF daily bars."""

from __future__ import annotations

from collections.abc import Mapping

from ...model import Bar, Basis, Query, SourceError
from ...source import Capture, windows
from .api import ProAPI

DAILY_FIELDS = ("ts_code", "trade_date", "open", "high", "low", "close", "vol", "amount")


def parse_tushare_daily(symbol: str, row: Mapping[str, object]) -> Bar:
    """Decode one original daily or fund_daily record, in shares/units and CNY."""
    if row["ts_code"] != symbol:
        raise SourceError("invalid", "Tushare instrument identity mismatch")
    return Bar.parse(
        row["trade_date"],
        row["open"],
        row["high"],
        row["low"],
        row["close"],
        row["vol"],
        volume_scale=100,
        amount=row["amount"],
        amount_scale=1000,
    )


class Tushare(ProAPI):
    def read_facts(self, query, product, capture):
        from .fundamentals import read

        return read(self, query, product, capture)

    name, origin = "tushare", "tushare"
    basis: Basis = "unadjusted"

    @staticmethod
    def pages(query: Query):
        endpoint = "fund_daily" if query.asset == "etf" else "daily"
        for start, end in windows(query):
            yield (
                endpoint,
                {
                    "ts_code": query.symbol,
                    "start_date": start.strftime("%Y%m%d"),
                    "end_date": end.strftime("%Y%m%d"),
                },
            )

    def read(self, query: Query, capture: Capture) -> list[Bar]:
        return [
            parse_tushare_daily(query.symbol, row)
            for endpoint, params in self.pages(query)
            for row in self.query(endpoint, DAILY_FIELDS, params, capture)
        ]

    async def aread(self, query: Query, capture: Capture) -> list[Bar]:
        bars = []
        for endpoint, params in self.pages(query):
            rows = await self.aquery(endpoint, DAILY_FIELDS, params, capture)
            bars.extend(parse_tushare_daily(query.symbol, row) for row in rows)
        return bars
