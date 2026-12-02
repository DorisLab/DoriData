"""Discoverable daily products for BaoStock."""

from ...contracts.provider import Capability, ProviderDefinition, daily_products
from .daily import BaoStock
from .events import PRODUCTS

OHLC = {name: name for name in ("open", "high", "low", "close")}
NATIVE_FIELDS = {"session": "date", **OHLC, "volume": "volume", "amount": "amount", "state": "tradestatus"}
CAPABILITIES = tuple(
    Capability(
        "baostock",
        "baostock",
        "query_history_k_data_plus:3",
        asset,
        ("SH", "SZ"),
        ("ETF units" if asset == "etf" else "shares"),
        "CNY",
        trading_state=True,
    )
    for asset in ("stock", "etf")
)
DEFINITION = ProviderDefinition(
    "baostock", "baostock", BaoStock, CAPABILITIES, daily_products(CAPABILITIES, NATIVE_FIELDS) + PRODUCTS
)
