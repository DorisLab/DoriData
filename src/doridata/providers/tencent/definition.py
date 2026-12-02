"""Discoverable daily products for Tencent."""

from ...contracts.provider import Capability, ProviderDefinition, daily_products
from .daily import Tencent

NATIVE_FIELDS = {
    "session": "day[0]",
    "open": "day[1]",
    "close": "day[2]",
    "high": "day[3]",
    "low": "day[4]",
    "volume": "day[5]",
}
CAPABILITIES = tuple(
    Capability(
        "tencent",
        "tencent",
        "fqkline:day",
        asset,
        ("SH", "SZ"),
        "lots (100)" if asset == "etf" else "lots (100); SH 688/689 in shares",
        None,
    )
    for asset in ("stock", "etf")
)
DEFINITION = ProviderDefinition(
    "tencent", "tencent", Tencent, CAPABILITIES, daily_products(CAPABILITIES, NATIVE_FIELDS)
)
