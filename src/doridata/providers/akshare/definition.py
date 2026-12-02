"""Discoverable daily products for AKShare."""

from ...contracts.provider import Capability, ProviderDefinition, daily_products
from .daily import AKShare

OHLC = {name: name for name in ("open", "high", "low", "close")}
NATIVE_FIELDS = {"session": "date", **OHLC, "volume": "volume", "amount": "amount"}
CAPABILITIES = tuple(
    Capability(
        "akshare",
        "sina",
        "fund_etf_hist_sina" if asset == "etf" else "stock_zh_a_hist_sina",
        asset,
        ("SH", "SZ"),
        ("ETF units" if asset == "etf" else "shares"),
        "CNY",
    )
    for asset in ("stock", "etf")
)
DEFINITION = ProviderDefinition(
    "akshare", "sina", AKShare, CAPABILITIES, daily_products(CAPABILITIES, NATIVE_FIELDS)
)
