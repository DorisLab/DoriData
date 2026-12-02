"""Optional vendor SDKs are loaded only when their channel is selected."""

from __future__ import annotations

import importlib
import json
import threading
from datetime import date, datetime

from .model import Bar, Basis, Query, SourceError, day
from .source import Capture
from .web import SHANGHAI

_BAOSTOCK_SESSION = threading.Lock()


def module(name: str, hint: str):
    try:
        return importlib.import_module(name)
    except ImportError:
        raise SourceError("unsupported", hint) from None


def session_date(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value)
    if len(text) == 13 and text.isdigit():
        return datetime.fromtimestamp(int(text) / 1000, SHANGHAI).date()
    return day(text)


def save_frame(frame, capture: Capture) -> None:
    # Python's JSON encoder preserves round-trippable binary floats from the SDK.
    table = frame.to_dict(orient="split")
    capture.keep(
        "sdk-frame", json.dumps(table, ensure_ascii=False, separators=(",", ":"), default=str).encode()
    )


class BaoStock:
    name, origin = "baostock", "baostock"
    basis: Basis = "unadjusted"

    def read(self, query: Query, capture: Capture) -> list[Bar]:
        if query.market == "BJ":
            raise SourceError("unsupported", "BaoStock Beijing coverage has not been verified")
        bs = module("baostock", "Install doridata[baostock]")
        symbol = f"{query.market.lower()}.{query.code}"
        fields = "date,code,open,high,low,close,volume,amount,adjustflag,tradestatus"
        with _BAOSTOCK_SESSION:
            if bs.login().error_code != "0":
                raise SourceError("unavailable", "BaoStock login failed")
            try:
                response = bs.query_history_k_data_plus(
                    symbol,
                    fields,
                    start_date=str(query.start),
                    end_date=str(query.end),
                    frequency="d",
                    adjustflag="3",
                )
                records = []
                while response.error_code == "0" and response.next():
                    records.append(response.get_row_data())
                if response.error_code != "0":
                    raise SourceError("unavailable", f"BaoStock error {response.error_code}")
            finally:
                bs.logout()
        capture.keep(
            "sdk-rows",
            json.dumps(
                {"fields": fields.split(","), "rows": records}, ensure_ascii=False, separators=(",", ":")
            ).encode(),
        )
        bars = []
        for session, code, opening, high, low, close, volume, amount, flag, state in records:
            if code != symbol or flag != "3":
                raise SourceError("invalid", "BaoStock instrument identity or adjustment flag mismatch")
            bars.append(
                Bar.parse(
                    session,
                    opening,
                    high,
                    low,
                    close,
                    volume or None,
                    amount=amount or None,
                    state={"0": "suspended", "1": "trading"}.get(state, "unknown"),
                )
            )
        return bars


class AKShare:
    name, origin = "akshare", "sina"
    basis: Basis = "unadjusted"

    def read(self, query: Query, capture: Capture) -> list[Bar]:
        if query.market == "BJ":
            raise SourceError("unsupported", "AKShare Sina Beijing coverage has not been verified")
        ak = module("akshare", "Install doridata[akshare]")
        if query.asset == "etf":
            frame = ak.fund_etf_hist_sina(symbol=query.prefixed)
        else:
            frame = ak.stock_zh_a_hist_sina(
                symbol=query.prefixed,
                period="daily",
                start_date=query.start.strftime("%Y%m%d"),
                end_date=query.end.strftime("%Y%m%d"),
                adjust="",
            )
        save_frame(frame, capture)
        bars = []
        for row in frame.itertuples(index=False):
            d = session_date(row.date)
            if query.start <= d <= query.end:
                bars.append(
                    Bar.parse(d, row.open, row.high, row.low, row.close, row.volume, amount=row.amount)
                )
        return bars


class QMT:
    name, origin = "qmt", "qmt"
    basis: Basis = "unadjusted"

    def __init__(self, xtdata=None, *, download: bool = False):
        self.xtdata = xtdata
        self.download = download

    def read(self, query: Query, capture: Capture) -> list[Bar]:
        api = (
            self.xtdata
            if self.xtdata is not None
            else module("xtquant.xtdata", "QMT requires a configured XtData service")
        )
        start, end = query.start.strftime("%Y%m%d"), query.end.strftime("%Y%m%d")
        if self.download:
            api.download_history_data(query.symbol, "1d", start, end)
        data = api.get_market_data_ex(
            field_list=["open", "high", "low", "close", "volume", "amount"],
            stock_list=[query.symbol],
            period="1d",
            start_time=start,
            end_time=end,
            count=-1,
            dividend_type="none",
            fill_data=False,
        )
        if query.symbol not in data:
            return []
        frame = data[query.symbol]
        save_frame(frame, capture)
        bars = []
        for row in frame.itertuples():
            # XtData stores exchange ticks as binary floats (e.g. 3.9890000000000003).
            # The original SDK values are retained in the captured frame.
            prices = [format(value, ".15g") for value in (row.open, row.high, row.low, row.close)]
            bars.append(
                Bar.parse(session_date(row.Index), *prices, row.volume, volume_scale=100, amount=row.amount)
            )
        return bars
