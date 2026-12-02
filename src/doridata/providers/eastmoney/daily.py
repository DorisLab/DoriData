"""Eastmoney daily k-lines and turnover."""

from ...model import Bar, Basis, Query, SourceError
from ...source import windows
from ...transport.http import Request
from ..http_daily import DailyEndpoint, Page
from .contract import DAILY_PERIOD, LOT_SIZE, UNADJUSTED


class Eastmoney(DailyEndpoint):
    name, origin = "eastmoney", "eastmoney"
    basis: Basis = "unadjusted"
    url = "https://push2his.eastmoney.com/api/qt/stock/kline/get"

    def pages(self, query: Query):
        if query.market == "BJ":
            raise SourceError("unsupported", "Eastmoney Beijing coverage has not been verified")
        market = 1 if query.market == "SH" else 0
        for start, end in windows(query):
            yield Page(
                start,
                end,
                Request(
                    self.url,
                    {
                        "secid": f"{market}.{query.code}",
                        "klt": DAILY_PERIOD,
                        "fqt": UNADJUSTED,
                        "beg": start.strftime("%Y%m%d"),
                        "end": end.strftime("%Y%m%d"),
                        "fields1": "f1,f2,f3,f4,f5,f6",
                        "fields2": "f51,f52,f53,f54,f55,f56,f57",
                    },
                ),
            )

    def parse_page(self, query: Query, page: Page, data):
        if data.get("rc", 0) != 0:
            raise SourceError("unavailable", "Eastmoney returned an error")
        series = data.get("data")
        if series is None:
            return
        if (series["code"], series["market"]) != (query.code, 1 if query.market == "SH" else 0):
            raise SourceError("invalid", "Eastmoney instrument identity mismatch")
        for row in series["klines"]:
            session, opening, close, high, low, volume, amount = row.split(",")
            yield Bar.parse(
                session, opening, high, low, close, volume, volume_scale=LOT_SIZE, amount=amount
            )
