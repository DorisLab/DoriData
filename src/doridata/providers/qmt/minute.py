"""Unadjusted one-minute terminal bars, with exchange-local timestamps."""

from datetime import datetime

from ...contracts.provider import FieldSpec, Product
from ...contracts.records import DataQuery, Fact
from ...model import Bar, SourceError
from ...quota import CHINA
from ..sdk_frames import _encode, _rows, module


def product(asset):
    unit = "shares" if asset == "stock" else "ETF units"
    fields = (
        FieldSpec("instrument", "symbol", "QMT instrument", "qualified symbol", "string"),
        FieldSpec("index", "timestamp", "terminal bar timestamp", "Asia/Shanghai", "datetime"),
        *(FieldSpec(n, n, "CNY", "CNY") for n in ("open", "high", "low", "close")),
        FieldSpec("volume", "volume", "lots (100)", unit, "integer"),
        FieldSpec("amount", "amount", "CNY", "CNY"),
    )
    return Product(
        f"cn.{asset}.minute",
        "XtData:1m:none",
        fields,
        ("symbol", "timestamp"),
        "1m",
        (asset,),
        markets=("SH", "SZ", "BJ") if asset == "stock" else ("SH", "SZ"),
    )


PRODUCTS = tuple(product(asset) for asset in ("stock", "etf"))


def timestamp(value):
    text = str(value)
    if text.isdigit() and len(text) == 13:
        return datetime.fromtimestamp(int(text) / 1000, CHINA)
    parsed = (
        datetime.strptime(text, "%Y%m%d%H%M%S")
        if text.isdigit() and len(text) == 14
        else datetime.fromisoformat(text)
    )
    return parsed.replace(tzinfo=CHINA) if parsed.tzinfo is None else parsed.astimezone(CHINA)


def read(provider, query: DataQuery, spec: Product, capture):
    from .daily import _QMT_SESSION

    q = query.instrument

    def download():
        api = (
            provider.xtdata
            if provider.xtdata is not None
            else module("xtquant.xtdata", "Install doridata[qmt] and connect a terminal")
        )
        start, end = q.start.strftime("%Y%m%d") + "000000", q.end.strftime("%Y%m%d") + "235959"
        with _QMT_SESSION:
            if provider.download:
                api.download_history_data(q.symbol, "1m", start, end)
            frames = api.get_market_data_ex(
                field_list=["open", "high", "low", "close", "volume", "amount"],
                stock_list=[q.symbol],
                period="1m",
                start_time=start,
                end_time=end,
                count=-1,
                dividend_type="none",
                fill_data=False,
            )
            return _encode(
                frames[q.symbol].to_dict(orient="split")
                if q.symbol in frames
                else {"index": [], "columns": [], "data": []}
            )

    for index, row in _rows(capture.payload("sdk-minute-frame", download)):
        dt = timestamp(index)
        if not q.start <= dt.date() <= q.end:
            raise SourceError("invalid", "Minute outside the requested range")
        bar = Bar.parse(
            dt.date(),
            *(format(row[n], ".15g") for n in ("open", "high", "low", "close")),
            row["volume"],
            volume_scale=100,
            amount=row["amount"],
        )
        yield Fact(
            (q.symbol, dt.isoformat()),
            dt.date(),
            {
                "timestamp": dt,
                "symbol": q.symbol,
                **{k: getattr(bar, k) for k in ("open", "high", "low", "close", "volume", "amount")},
            },
        )
