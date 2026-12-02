"""Discoverable daily products for Yahoo."""

from ...contracts.provider import Capability, ProviderDefinition, daily_products
from .daily import Yahoo

OHLC = {name: name for name in ("open", "high", "low", "close")}
NATIVE_FIELDS = {"session": "timestamp", **OHLC, "volume": "volume"}
CAPABILITIES = tuple(
    Capability(
        "yahoo",
        "yahoo",
        "finance/chart:quote",
        asset,
        ("SH", "SZ"),
        ("ETF units" if asset == "etf" else "shares"),
        None,
        basis="yahoo_native",
    )
    for asset in ("stock", "etf")
)
DEFINITION = ProviderDefinition(
    "yahoo", "yahoo", Yahoo, CAPABILITIES, daily_products(CAPABILITIES, NATIVE_FIELDS)
)
