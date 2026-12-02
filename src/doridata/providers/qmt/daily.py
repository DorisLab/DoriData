"""Collect and reparse QMT daily evidence."""

from __future__ import annotations

import threading

from ...model import Bar, Basis, Query
from ...source import Capture
from ..sdk_frames import _encode, _rows, module, session_date

_QMT_SESSION = threading.RLock()


class QMT:
    def read_facts(self, query, product, capture):
        from .minute import read

        return read(self, query, product, capture)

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
        with _QMT_SESSION:
            return self._frame(api, query, start, end)

    def _frame(self, api, query: Query, start: str, end: str) -> bytes:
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
