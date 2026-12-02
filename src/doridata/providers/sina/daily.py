"""Sina's trailing, unadjusted daily window."""

from ...model import Bar, Basis, Query, SourceError, day
from ...transport.http import Request
from ..http_daily import DailyEndpoint, Page
from .contract import DAILY_SCALE, SINA_PRODUCT, TRAILING_BARS


class Sina(DailyEndpoint):
    name, origin = "sina", "sina"
    basis: Basis = "unadjusted"
    url = "https://quotes.sina.cn/cn/api/json_v2.php/" + SINA_PRODUCT

    def pages(self, query: Query):
        if query.market == "BJ":
            raise SourceError("unsupported", "Sina Beijing coverage has not been verified")
        yield Page(
            query.start,
            query.end,
            Request(
                self.url,
                {"symbol": query.prefixed, "scale": DAILY_SCALE, "ma": "no", "datalen": str(TRAILING_BARS)},
            ),
        )

    def parse_page(self, query: Query, page: Page, data):
        if not isinstance(data, list):
            raise SourceError("unavailable", "Sina daily endpoint did not return a series")
        if len(data) >= TRAILING_BARS:
            earliest = min(day(r["day"]) for r in data)
            wanted = query.expected_sessions[0] if query.expected_sessions else page.start
            if earliest > wanted:
                raise SourceError("incomplete", f"Sina trailing daily window starts on {earliest}")
        return [
            Bar.parse(r["day"], r["open"], r["high"], r["low"], r["close"], r["volume"])
            for r in data
            if page.start <= day(r["day"]) <= page.end
        ]
