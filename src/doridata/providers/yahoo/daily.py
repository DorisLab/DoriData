"""Yahoo-native chart prices and Shanghai market dates."""

from datetime import datetime, time, timedelta

from ...model import Bar, Basis, Query, SourceError
from ...quota import CHINA
from ...source import windows
from ...transport.http import Request
from ..http_daily import DailyEndpoint, Page
from .contract import MARKET_SUFFIX


class Yahoo(DailyEndpoint):
    name, origin = "yahoo", "yahoo"
    basis: Basis = "yahoo_native"

    def pages(self, query: Query):
        suffix = MARKET_SUFFIX.get(query.market)
        if suffix is None:
            raise SourceError("unsupported", "Yahoo Beijing symbol mapping has not been verified")
        for start, end in windows(query):
            bounds = [
                str(int(datetime.combine(d, time(), CHINA).timestamp()))
                for d in (start, end + timedelta(days=1))
            ]
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{query.code}.{suffix}"
            yield Page(
                start, end, Request(url, {"period1": bounds[0], "period2": bounds[1], "interval": "1d"})
            )

    def parse_page(self, query: Query, page: Page, data):
        chart = data["chart"]
        if chart.get("error") or not chart.get("result"):
            raise SourceError("unavailable", "Yahoo has no chart for this query")
        series = chart["result"][0]
        meta = series["meta"]
        if meta["symbol"] != f"{query.code}.{MARKET_SUFFIX[query.market]}" or meta["currency"] != "CNY":
            raise SourceError("invalid", "Yahoo instrument identity or currency mismatch")
        for i, stamp in enumerate(series.get("timestamp") or []):
            d = datetime.fromtimestamp(stamp, CHINA).date()
            quotes = series["indicators"]["quote"][0]
            values = [quotes[k][i] for k in ("open", "high", "low", "close")]
            if any(v is not None for v in values) and page.start <= d <= page.end:
                yield Bar.parse(d, *values, quotes["volume"][i])
