"""Discoverable daily products for TongdaXin."""

from ...contracts.provider import Capability, ProviderDefinition, daily_products
from .daily import TongdaXin

NATIVE_FIELDS = {
    "session": "record[0]",
    "open": "record[1]",
    "high": "record[2]",
    "low": "record[3]",
    "close": "record[4]",
    "amount": "record[5]",
    "volume": "record[6]",
}
CAPABILITIES = tuple(
    Capability(
        "tdx",
        "tdx",
        "vipdoc:lday",
        asset,
        ("SH", "SZ", "BJ") if asset == "stock" else ("SH", "SZ"),
        "user-confirmed file units" if asset == "etf" else "shares",
        "CNY",
        access="local_file",
    )
    for asset in ("stock", "etf")
)
DEFINITION = ProviderDefinition(
    "tdx", "tdx", TongdaXin, CAPABILITIES, daily_products(CAPABILITIES, NATIVE_FIELDS)
)
