"""Discoverable daily products for Sina."""

from ...contracts.provider import Capability, ProviderDefinition, daily_products
from .contract import SINA_PRODUCT, TRAILING_BARS
from .daily import Sina

OHLC = {name: name for name in ("open", "high", "low", "close")}
NATIVE_FIELDS = {"session": "day", **OHLC, "volume": "volume"}
CAPABILITIES = tuple(
    Capability(
        "sina",
        "sina",
        SINA_PRODUCT,
        asset,
        ("SH", "SZ"),
        ("ETF units" if asset == "etf" else "shares"),
        None,
        trailing_bars=TRAILING_BARS,
    )
    for asset in ("stock", "etf")
)
DEFINITION = ProviderDefinition(
    "sina", "sina", Sina, CAPABILITIES, daily_products(CAPABILITIES, NATIVE_FIELDS)
)
