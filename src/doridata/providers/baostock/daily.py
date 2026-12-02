"""Collect and reparse BaoStock daily evidence."""

from __future__ import annotations

import json
import threading

from ...model import Bar, Basis, Query, SourceError
from ...source import Capture
from ..sdk_frames import _encode, module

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


class BaoStock:
    def read_facts(self, query, product, capture):
        from .events import read

        return read(self, query, product, capture)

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
