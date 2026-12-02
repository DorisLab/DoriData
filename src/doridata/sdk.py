"""Optional vendor SDKs are accessed only while acquiring a new source artifact."""

from __future__ import annotations

import importlib
import json
import threading
from collections.abc import Iterator
from datetime import date, datetime

from .model import Bar, Basis, Query, SourceError, day
from .source import Capture
from .web import SHANGHAI

_BAOSTOCK_SESSION = threading.Lock()
_BAO_FIELDS = (
    "date",
    "code",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "adjustflag",
    "tradestatus",
)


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
    if " " in text or "T" in text:
        return datetime.fromisoformat(text).date()
    return day(text)


def _encode(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode()


def _rows(payload: bytes) -> Iterator[tuple[object, dict]]:
    table = json.loads(payload)
    for index, cells in zip(table["index"], table["data"], strict=True):
        yield index, dict(zip(table["columns"], cells, strict=True))


class BaoStock:
    name, origin = "baostock", "baostock"
    basis: Basis = "unadjusted"

    def _download(self, query: Query, symbol: str) -> bytes:
        bs = module("baostock", "Install doridata[baostock]")
        with _BAOSTOCK_SESSION:
            if bs.login().error_code != "0":
                raise SourceError("unavailable", "BaoStock login failed")
            try:
                response = bs.query_history_k_data_plus(
                    symbol,
                    ",".join(_BAO_FIELDS),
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
        return _encode({"fields": _BAO_FIELDS, "rows": records})

    def read(self, query: Query, capture: Capture) -> list[Bar]:
        if query.market == "BJ":
            raise SourceError("unsupported", "BaoStock Beijing coverage has not been verified")
        symbol = f"{query.market.lower()}.{query.code}"
        table = json.loads(capture.payload("sdk-rows", lambda: self._download(query, symbol)))
        if tuple(table["fields"]) != _BAO_FIELDS:
            raise SourceError("invalid", "Unexpected BaoStock columns")
        bars = []
        for session, code, opening, high, low, close, volume, amount, flag, state in table["rows"]:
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

    def _download(self, query: Query) -> bytes:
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
        return _encode(frame.to_dict(orient="split"))

    def read(self, query: Query, capture: Capture) -> list[Bar]:
        if query.market == "BJ":
            raise SourceError("unsupported", "AKShare Sina Beijing coverage has not been verified")
        payload = capture.payload("sdk-frame", lambda: self._download(query))
        bars = []
        for _, row in _rows(payload):
            d = session_date(row["date"])
            if query.start <= d <= query.end:
                bars.append(
                    Bar.parse(
                        d,
                        row["open"],
                        row["high"],
                        row["low"],
                        row["close"],
                        row["volume"],
                        amount=row["amount"],
                    )
                )
        return bars


class QMT:
    name, origin = "qmt", "qmt"
    basis: Basis = "unadjusted"

    def __init__(self, xtdata=None, *, download: bool = False):
        self.xtdata = xtdata
        self.download = download

    def _download(self, query: Query) -> bytes:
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
        table = (
            data[query.symbol].to_dict(orient="split")
            if query.symbol in data
            else {"index": [], "columns": [], "data": []}
        )
        return _encode(table)

    def read(self, query: Query, capture: Capture) -> list[Bar]:
        payload = capture.payload("sdk-frame", lambda: self._download(query))
        bars = []
        for index, row in _rows(payload):
            prices = [format(row[field], ".15g") for field in ("open", "high", "low", "close")]
            bars.append(
                Bar.parse(
                    session_date(index), *prices, row["volume"], volume_scale=100, amount=row["amount"]
                )
            )
        return bars
