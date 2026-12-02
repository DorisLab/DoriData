"""Public web daily-bar adapters. Each adapter declares its own price and volume basis."""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from .model import Bar, Basis, Query, SourceError, day
from .source import Capture, fetch_json, windows

SHANGHAI = timezone(timedelta(hours=8))


class Sina:
    name, origin = "sina", "sina"
    basis: Basis = "unadjusted"
    url = "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"

    def read(self, query: Query, capture: Capture) -> list[Bar]:
        if query.market == "BJ":
            raise SourceError("unsupported", "Sina Beijing coverage has not been verified")
        data = fetch_json(
            self.url, {"symbol": query.prefixed, "scale": "240", "ma": "no", "datalen": "1023"}, capture
        )
        if not isinstance(data, list):
            raise SourceError("unavailable", "Sina daily endpoint did not return a series")
        if len(data) >= 1023:
            earliest = min(day(r["day"]) for r in data)
            requested = query.expected_sessions[0] if query.expected_sessions else query.start
            if earliest > requested:
                raise SourceError("incomplete", f"Sina trailing daily window starts on {earliest}")
        return [
            Bar.parse(r["day"], r["open"], r["high"], r["low"], r["close"], r["volume"])
            for r in data
            if query.start <= day(r["day"]) <= query.end
        ]


class Tencent:
    name, origin = "tencent", "tencent"
    basis: Basis = "unadjusted"
    url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"

    def read(self, query: Query, capture: Capture) -> list[Bar]:
        if query.market == "BJ":
            raise SourceError("unsupported", "Tencent Beijing symbol mapping has not been verified")
        scale = 1 if query.market == "SH" and query.code.startswith(("688", "689")) else 100
        bars: list[Bar] = []
        for start, end in windows(query):
            param = f"{query.prefixed},day,{start},{end},640,"
            result = fetch_json(self.url, {"param": param}, capture)
            if result.get("code") != 0:
                raise SourceError("unavailable", "Tencent rejected the history request")
            series = (result.get("data") or {}).get(query.prefixed)
            if not series:
                continue
            if "day" not in series:
                if "qfqday" in series or "hfqday" in series:
                    raise SourceError(
                        "invalid", "Tencent supplied an adjusted series for an unadjusted request"
                    )
                continue
            for session, opening, close, high, low, volume, *_ in series["day"]:
                # Some responses include a lookback row before the requested page.
                if start <= day(session) <= end:
                    bars.append(Bar.parse(session, opening, high, low, close, volume, volume_scale=scale))
        return bars


class Eastmoney:
    name, origin = "eastmoney", "eastmoney"
    basis: Basis = "unadjusted"
    url = "https://push2his.eastmoney.com/api/qt/stock/kline/get"

    def read(self, query: Query, capture: Capture) -> list[Bar]:
        if query.market == "BJ":
            raise SourceError("unsupported", "Eastmoney Beijing coverage has not been verified")
        market = 1 if query.market == "SH" else 0
        bars: list[Bar] = []
        for start, end in windows(query):
            result = fetch_json(
                self.url,
                {
                    "secid": f"{market}.{query.code}",
                    "klt": "101",
                    "fqt": "0",
                    "beg": start.strftime("%Y%m%d"),
                    "end": end.strftime("%Y%m%d"),
                    "fields1": "f1,f2,f3,f4,f5,f6",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57",
                },
                capture,
            )
            if result.get("rc", 0) != 0:
                raise SourceError("unavailable", "Eastmoney returned an error")
            data = result.get("data")
            if data is None:
                continue
            if (data["code"], data["market"]) != (query.code, market):
                raise SourceError("invalid", "Eastmoney instrument identity mismatch")
            for row in data["klines"]:
                session, opening, close, high, low, volume, amount = row.split(",")
                bars.append(
                    Bar.parse(session, opening, high, low, close, volume, volume_scale=100, amount=amount)
                )
        return bars


class Yahoo:
    name, origin = "yahoo", "yahoo"
    basis: Basis = "yahoo_native"

    def read(self, query: Query, capture: Capture) -> list[Bar]:
        suffix = {"SH": "SS", "SZ": "SZ"}.get(query.market)
        if not suffix:
            raise SourceError("unsupported", "Yahoo Beijing symbol mapping has not been verified")
        symbol = f"{query.code}.{suffix}"
        bars: list[Bar] = []
        for start, end in windows(query):
            bounds = [
                int(datetime.combine(d, time(), SHANGHAI).timestamp())
                for d in (start, end + timedelta(days=1))
            ]
            chart = fetch_json(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
                {"period1": str(bounds[0]), "period2": str(bounds[1]), "interval": "1d"},
                capture,
            )["chart"]
            if chart.get("error") or not chart.get("result"):
                raise SourceError("unavailable", "Yahoo has no chart for this query")
            series = chart["result"][0]
            meta = series["meta"]
            if meta["symbol"] != symbol or meta["currency"] != "CNY":
                raise SourceError("invalid", "Yahoo instrument identity or currency mismatch")
            stamps = series.get("timestamp") or []
            if not stamps:
                continue
            quotes = series["indicators"]["quote"][0]
            for i, stamp in enumerate(stamps):
                d = datetime.fromtimestamp(stamp, SHANGHAI).date()
                values = [quotes[k][i] for k in ("open", "high", "low", "close")]
                if all(v is None for v in values):
                    continue
                if start <= d <= end:
                    bars.append(Bar.parse(d, *values, quotes["volume"][i]))
        return bars
