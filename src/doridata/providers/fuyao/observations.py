"""Company actions, ETF NAV observations and dividend disclosures."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

from ...contracts.provider import FieldSpec, Product
from ...contracts.records import Fact, Scalar
from ...model import Query, SourceError, number
from ...source import Capture
from .api import Endpoint, FuyaoAPI, items, market_date
from .prices import ETF_MARKETS, STOCK_MARKETS

SYMBOL = FieldSpec("thscode", "symbol", "Fuyao instrument", "qualified symbol", "string")
EX_DATE = FieldSpec("ex_date_ms", "ex_date", "Unix ms", "market date", "date")
PER_TEN_UNITS = "CNY/10 ETF units"
PER_UNIT = "CNY/unit"
NAV_UNIT = "fund reporting currency/unit"
NAV_RANGE = "fyear"

ACTIONS = Product(
    "cn.stock.corporate_actions",
    Endpoint.ACTIONS,
    (
        SYMBOL,
        EX_DATE,
        FieldSpec("dividend_per_share", "cash_before_tax", "CNY/share", "CNY/share"),
        FieldSpec("per_share_bonus", "stock_bonus", "shares/share", "shares/share"),
    ),
    ("symbol", "ex_date"),
    "event",
    ("stock",),
    markets=STOCK_MARKETS,
)
NAV = Product(
    "cn.etf.nav",
    Endpoint.FUND_NAV,
    (
        SYMBOL,
        FieldSpec("nav_date", "nav_date", "Unix ms", "market date", "date"),
        FieldSpec("unit_nav", "unit_nav", NAV_UNIT, NAV_UNIT, nullable=True),
        FieldSpec("adj_nav", "adjusted_nav", NAV_UNIT, NAV_UNIT, nullable=True),
    ),
    ("symbol", "nav_date"),
    "1d",
    ("etf",),
)
DIVIDENDS = Product(
    "cn.etf.dividends",
    Endpoint.FUND_DIVIDENDS,
    (
        SYMBOL,
        FieldSpec("ex_dividend_date_ms", "ex_date", "Unix ms", "market date", "date"),
        FieldSpec("publish_date_ms", "ann_date", "Unix ms", "market date", "date", True),
        FieldSpec("registration_date_ms", "record_date", "Unix ms", "market date", "date", True),
        FieldSpec("payment_date_ms", "pay_date", "Unix ms", "market date", "date", True),
        FieldSpec("per_ten_cash_before_tax", "div_cash", PER_TEN_UNITS, PER_UNIT),
        FieldSpec("per_ten_cash_after_tax", "cash_after_tax", PER_TEN_UNITS, PER_UNIT, nullable=True),
        FieldSpec("progress", "div_proc", "Fuyao status", "Fuyao status", "string"),
    ),
    ("symbol", "ex_date", "record_date", "pay_date", "ann_date"),
    "event",
    ("etf",),
    "announcement_date_only",
    ETF_MARKETS,
)
PRODUCTS = (ACTIONS, NAV, DIVIDENDS)


def _value(field: FieldSpec, raw: object) -> Scalar:
    if raw is None:
        if not field.nullable:
            raise SourceError("invalid", f"Missing Fuyao field {field.native}")
        return None
    if field.dtype == "date":
        return market_date(raw)
    if field.dtype == "string":
        if not isinstance(raw, str) or not raw:
            raise SourceError("invalid", f"Invalid Fuyao field {field.native}")
        return raw
    value = number(raw)
    if value < 0 or field.name in {"unit_nav", "adjusted_nav"} and value == 0:
        raise SourceError("invalid", f"Out-of-range Fuyao field {field.native}")
    return value / Decimal(10) if field.source_unit == PER_TEN_UNITS else value


def read_observations(api: FuyaoAPI, spec: Product, query: Query, capture: Capture) -> Iterator[Fact]:
    endpoint = Endpoint(spec.endpoint)
    if endpoint == Endpoint.ACTIONS:
        params = {"from": query.start.isoformat(), "to": query.end.isoformat()}
        date_field = "ex_date_ms"
    elif endpoint == Endpoint.FUND_NAV:
        params = {"range": NAV_RANGE, "nav_type": "unit,adj"}
        date_field = "nav_date"
    else:
        params = {"fund_type": "exchange"}
        date_field = "ex_dividend_date_ms"
    data = api.get(endpoint, {"thscode": query.symbol, **params}, capture)
    if data is None:
        return
    if "thscode" in data and data["thscode"] != query.symbol:
        raise SourceError("invalid", "Fuyao observation identity differs from the request")
    if endpoint == Endpoint.ACTIONS and data.get("thscode") != query.symbol:
        raise SourceError("invalid", "Missing Fuyao corporate-action instrument")
    rows = items(data)
    if endpoint == Endpoint.FUND_DIVIDENDS and data.get("dividend_count") != len(rows):
        raise SourceError("invalid", "Fuyao dividend count differs from the item list")
    for row in rows:
        if endpoint == Endpoint.ACTIONS and row.get("ticker") != query.code:
            raise SourceError("invalid", "Fuyao corporate-action ticker differs from the request")
        if endpoint == Endpoint.FUND_DIVIDENDS and row.get(date_field) is None:
            # Undated disclosures remain accessible in the original response.
            continue
        session = market_date(row.get(date_field))
        if not query.start <= session <= query.end:
            continue
        values = {
            field.name: query.symbol if field.name == "symbol" else _value(field, row.get(field.native))
            for field in spec.fields
        }
        announced_on = values.get("ann_date")
        yield Fact(
            tuple("" if values[name] is None else str(values[name]) for name in spec.keys),
            session,
            values,
            announced_on if isinstance(announced_on, date) else None,
            missing={name: "source_null" for name, value in values.items() if value is None},
        )
