"""Discoverable daily products for QMT."""

from ...contracts.provider import Capability, ProviderDefinition, daily_products
from .daily import QMT
from .minute import PRODUCTS

OHLC = {name: name for name in ("open", "high", "low", "close")}
NATIVE_FIELDS = {"session": "index", **OHLC, "volume": "volume", "amount": "amount"}
CAPABILITIES = tuple(
    Capability(
        "qmt",
        "qmt",
        "XtData:1d:none",
        asset,
        ("SH", "SZ", "BJ") if asset == "stock" else ("SH", "SZ"),
        "lots (100)",
        "CNY",
        access="terminal",
    )
    for asset in ("stock", "etf")
)
DEFINITION = ProviderDefinition(
    "qmt", "qmt", QMT, CAPABILITIES, daily_products(CAPABILITIES, NATIVE_FIELDS) + PRODUCTS
)
