"""Use the vendor's pro_bar algorithm with metered HTTPS subrequests."""

from __future__ import annotations

from decimal import Decimal
from functools import partial

from ...model import Query, SourceError
from ...source import Capture
from ..sdk_frames import module
from .api import ProAPI


class _FrameAPI:
    def __init__(self, api: ProAPI, capture: Capture):
        self.api = api
        self.capture = capture
        self.error: SourceError | None = None

    def __getattr__(self, name):
        if name not in {"daily", "daily_basic", "adj_factor"}:
            raise AttributeError(name)
        return partial(self.query, name)

    def query(self, name, **params):
        pandas = module("pandas", "Install doridata[tushare]")
        try:
            rows = self.api.query(name, (), params, self.capture)
        except SourceError as exc:
            self.error = exc
            raise
        return pandas.DataFrame(
            [{k: float(v) if isinstance(v, Decimal) else v for k, v in row.items()} for row in rows]
        )


def pro_bar(api: ProAPI, query: Query, capture: Capture, *, adjustment: str | None = None):
    """Vendor-derived stock prices. The output basis is separate from raw OHLC."""
    if query.asset != "stock" or adjustment not in (None, "qfq", "hfq"):
        raise SourceError("unsupported", "pro_bar supports stock daily raw, qfq or hfq in this adapter")
    sdk = module("tushare", "Install doridata[tushare]")
    frames = _FrameAPI(api, capture)
    try:
        data = sdk.pro_bar(
            ts_code=query.symbol,
            start_date=query.start.strftime("%Y%m%d"),
            end_date=query.end.strftime("%Y%m%d"),
            api=frames,
            freq="D",
            asset="E",
            adj=adjustment,
            retry_count=1,
        )
    except Exception as exc:  # noqa: BLE001 -- SDK may replace a classified error with a generic exception
        if frames.error:
            raise frames.error from None
        raise SourceError("unavailable", f"Tushare SDK calculation failed ({type(exc).__name__})") from None
    if frames.error:
        raise frames.error
    if data is None or data.empty:
        raise SourceError("incomplete", "pro_bar returned no rows")
    return data
