"""Original Pro field names, units, disclosure keys and normalization."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from ...contracts.provider import FieldSpec, Product
from ...contracts.records import DataQuery, Fact
from ...model import SourceError, day, number
from ...source import Capture
from .api import ProAPI


def metric(name: str, unit: str, *, unit_out: str | None = None, note: str = "") -> FieldSpec:
    return FieldSpec(name, name, unit, unit_out or unit, "decimal", True, note)


def stamp(name: str, description: str = "") -> FieldSpec:
    return FieldSpec(name, name, "market date", "market date", "date", True, description)


IDENTITY = FieldSpec("ts_code", "symbol", "Tushare instrument", "qualified symbol", "string")
TRADE_DATE = stamp("trade_date")
REPORT_END = stamp("end_date", "Fiscal period end")
ANNOUNCEMENT = stamp("ann_date", "Disclosure date only. Time of day is unknown.")
FLAG = FieldSpec("update_flag", "update_flag", "supplier code", "supplier code", "string", True)
CHINA_STOCK = ("SH", "SZ", "BJ")
MULTIPLIERS = {"10000 CNY": Decimal(10000)}


def regular(dataset, endpoint, asset, *fields):
    return Product(
        f"cn.{asset}.{dataset}",
        endpoint,
        (IDENTITY, TRADE_DATE, *fields),
        ("symbol", "trade_date"),
        "1d",
        (asset,),
        markets=CHINA_STOCK if asset == "stock" else ("SH", "SZ"),
    )


PRODUCTS = (
    regular(
        "valuation_daily",
        "daily_basic",
        "stock",
        metric("pe_ttm", "ratio", note="Loss-making trailing earnings have no PE."),
        metric("pb", "ratio"),
        metric("turnover_rate", "percent"),
        metric("total_mv", "10000 CNY", unit_out="CNY"),
    ),
    regular("adjustment", "adj_factor", "stock", metric("adj_factor", "vendor multiplier")),
    regular("adjustment", "fund_adj", "etf", metric("adj_factor", "vendor multiplier")),
    regular("trading_limits", "stk_limit", "stock", metric("up_limit", "CNY"), metric("down_limit", "CNY")),
    Product(
        "cn.stock.financials",
        "fina_indicator",
        (
            IDENTITY,
            ANNOUNCEMENT,
            REPORT_END,
            metric("eps", "CNY/share"),
            metric("dt_eps", "CNY/share"),
            metric("roe", "percent"),
            FLAG,
        ),
        ("symbol", "end_date", "ann_date", "update_flag"),
        "quarterly",
        ("stock",),
        "announcement_date_only",
        CHINA_STOCK,
    ),
    Product(
        "cn.stock.dividends",
        "dividend",
        (
            IDENTITY,
            ANNOUNCEMENT,
            REPORT_END,
            stamp("ex_date"),
            stamp("record_date"),
            stamp("pay_date"),
            stamp("imp_ann_date", "Implementation notice date"),
            FieldSpec("div_proc", "div_proc", "supplier label", "supplier label", "string"),
            metric("cash_div_tax", "CNY/share", note="Pre-tax cash per share"),
            metric("stk_div", "shares/share"),
        ),
        ("symbol", "end_date", "ex_date", "record_date", "pay_date", "imp_ann_date"),
        "event",
        ("stock",),
        "announcement_date_only",
        CHINA_STOCK,
        schema_version="2",
    ),
    Product(
        "cn.etf.dividends",
        "fund_div",
        (
            IDENTITY,
            ANNOUNCEMENT,
            stamp("ex_date"),
            stamp("record_date"),
            stamp("pay_date"),
            stamp("net_ex_date"),
            stamp("imp_anndate", "Implementation notice date"),
            metric("div_cash", "CNY/unit"),
            metric("base_unit", "10000 ETF units"),
            FieldSpec("div_proc", "div_proc", "supplier label", "supplier label", "string"),
        ),
        ("symbol", "ex_date", "record_date", "pay_date", "imp_anndate"),
        "event",
        ("etf",),
        "announcement_date_only",
        schema_version="2",
    ),
)


def requests(q: DataQuery, spec: Product):
    instrument = q.instrument
    fields = tuple(f.native for f in spec.fields)
    if spec.endpoint in {"dividend", "fund_div"}:
        yield fields, {"ts_code": instrument.symbol}
        return
    # A single instrument cannot exceed the daily endpoint caps in a one-year page.
    start = instrument.start
    if spec.endpoint == "fina_indicator":
        # The vendor's range filters by announcement. Fetch by report period so later revisions are retained.
        for year in range(start.year, instrument.end.year + 1):
            for month, d in ((3, 31), (6, 30), (9, 30), (12, 31)):
                period = date(year, month, d)
                if start <= period <= instrument.end:
                    yield fields, {"ts_code": instrument.symbol, "period": period.strftime("%Y%m%d")}
        return
    while start <= instrument.end:
        end = min(start + timedelta(days=365), instrument.end)
        yield (
            fields,
            {
                "ts_code": instrument.symbol,
                "start_date": start.strftime("%Y%m%d"),
                "end_date": end.strftime("%Y%m%d"),
            },
        )
        start = end + timedelta(days=1)


def convert(q: DataQuery, spec: Product, row: dict) -> Fact | None:
    if row["ts_code"] != q.instrument.symbol:
        raise SourceError("invalid", "Tushare instrument identity mismatch")
    if spec.endpoint in {"dividend", "fund_div"} and row.get("div_proc") != "实施":
        return None
    values = {}
    for item in spec.fields:
        raw = row[item.native]
        if raw is None or raw == "":
            if not item.nullable:
                raise SourceError("invalid", f"Missing required native field {item.native}")
            values[item.name] = None
        elif item.dtype == "date":
            values[item.name] = day(raw)
        elif item.dtype == "decimal":
            values[item.name] = number(raw) * MULTIPLIERS.get(item.source_unit, 1)
        else:
            values[item.name] = str(raw)
    date_field = {"fina_indicator": "end_date", "dividend": "ex_date", "fund_div": "ex_date"}.get(
        spec.endpoint, "trade_date"
    )
    session = values[date_field]
    if session is None or not q.instrument.start <= session <= q.instrument.end:
        return None
    key = tuple(str(values[k]) if values[k] is not None else "" for k in spec.keys)
    disclosure = {"dividend": "imp_ann_date", "fund_div": "imp_anndate"}.get(spec.endpoint, "ann_date")
    return Fact(key, session, values, values.get(disclosure))


def read(api: ProAPI, q: DataQuery, spec: Product, capture: Capture):
    for fields, params in requests(q, spec):
        for row in api.query(spec.endpoint, fields, params, capture):
            fact = convert(q, spec, row)
            if fact is not None:
                yield fact
