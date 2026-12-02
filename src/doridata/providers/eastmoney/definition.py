"""Discoverable daily products for Eastmoney."""

from ...contracts.provider import Capability, ProviderDefinition, daily_products
from .daily import Eastmoney

NATIVE_FIELDS = {
    "session": "f51",
    "open": "f52",
    "close": "f53",
    "high": "f54",
    "low": "f55",
    "volume": "f56",
    "amount": "f57",
}
CAPABILITIES = tuple(
    Capability("eastmoney", "eastmoney", "kline:101:fqt=0", asset, ("SH", "SZ"), "lots (100)", "CNY")
    for asset in ("stock", "etf")
)
DEFINITION = ProviderDefinition(
    "eastmoney", "eastmoney", Eastmoney, CAPABILITIES, daily_products(CAPABILITIES, NATIVE_FIELDS)
)
