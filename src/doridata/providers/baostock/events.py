"""Free corporate actions and vendor-specific factor events for stocks and ETFs."""

import json

from ...contracts.provider import FieldSpec, Product
from ...contracts.records import Fact
from ...model import SourceError, day, number
from ..sdk_frames import _encode, module


def _products(asset):
    key = ("symbol", "ex_date")
    common = (
        FieldSpec("code", "symbol", "BaoStock instrument", "qualified symbol", "string"),
        FieldSpec("dividOperateDate", "ex_date", "market date", "market date", "date"),
    )
    unit = "CNY/share" if asset == "stock" else "CNY/unit"
    fields = (
        FieldSpec("dividPlanDate", "ann_date", "market date", "market date", "date", True),
        FieldSpec("dividRegistDate", "record_date", "market date", "market date", "date", True),
        FieldSpec("dividPayDate", "pay_date", "market date", "market date", "date", True),
        FieldSpec("dividCashPsBeforeTax", "cash_before_tax", unit, unit, nullable=True),
        FieldSpec(
            "dividCashPsAfterTax",
            "after_tax_text",
            "supplier text",
            "supplier text",
            "string",
            True,
            "May contain alternative tax brackets. Preserve the original text.",
        ),
        FieldSpec("dividStocksPs", "stock_bonus", "units/unit", "units/unit", nullable=True),
        FieldSpec("dividReserveToStockPs", "reserve_transfer", "units/unit", "units/unit", nullable=True),
    )
    factors = tuple(
        FieldSpec(n, n, "BaoStock multiplier", "BaoStock multiplier")
        for n in ("foreAdjustFactor", "backAdjustFactor", "adjustFactor")
    )
    return (
        Product(
            f"cn.{asset}.dividends",
            "query_dividend_data",
            common + fields,
            key + ("ann_date", "record_date", "pay_date"),
            "event",
            (asset,),
            "announcement_date_only",
        ),
        Product(
            f"cn.{asset}.adjustment_events", "query_adjust_factor", common + factors, key, "event", (asset,)
        ),
    )


PRODUCTS = (*_products("stock"), *_products("etf"))


def _download(call):
    from .daily import _BAOSTOCK_SESSION

    api = module("baostock", "Install doridata[baostock]")
    with _BAOSTOCK_SESSION:
        if api.login().error_code != "0":
            raise SourceError("unavailable", "BaoStock login failed")
        try:
            r = call(api)
            rows = []
            while r.error_code == "0" and r.next():
                rows.append(r.get_row_data())
            if r.error_code != "0":
                raise SourceError("unavailable", "BaoStock rejected the corporate-action query")
            return _encode({"fields": r.fields, "rows": rows})
        finally:
            api.logout()


def read(provider, query, spec, capture):
    q = query.instrument
    symbol = q.market.lower() + "." + q.code
    if spec.endpoint == "query_dividend_data":
        calls = [
            lambda api, year=year: api.query_dividend_data(symbol, str(year), "operate")
            for year in range(q.start.year, q.end.year + 1)
        ]
    else:
        calls = [lambda api: api.query_adjust_factor(symbol, str(q.start), str(q.end))]
    for call in calls:
        data = json.loads(capture.payload("sdk-event-rows", lambda: _download(call)))
        for items in data["rows"]:
            row = dict(zip(data["fields"], items, strict=True))
            if row["code"] != symbol:
                raise SourceError("invalid", "BaoStock corporate-action identity mismatch")
            ex = row["dividOperateDate"]
            if not ex or not q.start <= day(ex) <= q.end:
                continue
            values = {}
            for field in spec.fields:
                raw = row[field.native]
                if field.name == "symbol":
                    values[field.name] = q.symbol
                elif raw in ("", None):
                    if not field.nullable:
                        raise SourceError("invalid", f"Missing native field {field.native}")
                    values[field.name] = None
                elif field.dtype == "decimal":
                    values[field.name] = number(raw)
                elif field.dtype == "date":
                    values[field.name] = day(raw)
                else:
                    values[field.name] = str(raw)
            yield Fact(
                tuple(str(values[k] or "") for k in spec.keys), day(ex), values, values.get("ann_date")
            )
