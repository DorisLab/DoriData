"""Collect and reparse AKShare daily evidence."""

from __future__ import annotations

from ...model import Bar, Basis, Query, SourceError
from ...source import Capture
from ..sdk_frames import _encode, _rows, module, session_date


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
