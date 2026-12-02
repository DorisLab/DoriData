"""Unadjusted Tencent k-lines with market-specific volume units."""

from ...model import Bar, Basis, Query, SourceError, day
from ...source import windows
from ...transport.http import Request
from ..http_daily import DailyEndpoint, Page
from .contract import LOT_SIZE, PAGE_BARS, SHARE_VOLUME_PREFIXES


class Tencent(DailyEndpoint):
    name, origin = "tencent", "tencent"
    basis: Basis = "unadjusted"
    url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"

    def pages(self, query: Query):
        if query.market == "BJ":
            raise SourceError("unsupported", "Tencent Beijing symbol mapping has not been verified")
        for start, end in windows(query):
            param = f"{query.prefixed},day,{start},{end},{PAGE_BARS},"
            yield Page(start, end, Request(self.url, {"param": param}))

    def parse_page(self, query: Query, page: Page, data):
        if data.get("code") != 0:
            raise SourceError("unavailable", "Tencent rejected the history request")
        series = (data.get("data") or {}).get(query.prefixed) or {}
        if "day" not in series and ("qfqday" in series or "hfqday" in series):
            raise SourceError("invalid", "Tencent supplied an adjusted series for an unadjusted request")
        scale = 1 if query.market == "SH" and query.code.startswith(SHARE_VOLUME_PREFIXES) else LOT_SIZE
        for session, opening, close, high, low, volume, *_ in series.get("day", ()):
            if page.start <= day(session) <= page.end:
                yield Bar.parse(session, opening, high, low, close, volume, volume_scale=scale)
