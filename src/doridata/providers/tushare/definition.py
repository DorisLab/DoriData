"""Discoverable daily products for Tushare."""

from ...contracts.provider import Capability, ProviderDefinition, daily_products
from .daily import Tushare
from .fundamentals import PRODUCTS

OHLC = {name: name for name in ("open", "high", "low", "close")}
NATIVE_FIELDS = {"session": "trade_date", **OHLC, "volume": "vol", "amount": "amount"}
CAPABILITIES = tuple(
    Capability(
        "tushare",
        "tushare",
        "fund_daily" if asset == "etf" else "daily",
        asset,
        ("SH", "SZ", "BJ") if asset == "stock" else ("SH", "SZ"),
        "lots (100)",
        "1000 CNY",
        access="account",
    )
    for asset in ("stock", "etf")
)
DEFINITION = ProviderDefinition(
    "tushare", "tushare", Tushare, CAPABILITIES, daily_products(CAPABILITIES, NATIVE_FIELDS) + PRODUCTS
)
