"""Machine-readable contracts for the built-in daily products."""

from __future__ import annotations

from dataclasses import dataclass

from .model import Asset, Basis, Query


@dataclass(frozen=True)
class Capability:
    channel: str
    upstream: str
    product: str
    asset: Asset
    markets: tuple[str, ...]
    native_volume: str
    native_amount: str | None
    basis: Basis = "unadjusted"
    frequency: str = "1d"
    market_timezone: str = "Asia/Shanghai"
    currency: str = "CNY"
    trading_state: bool = False
    trailing_bars: int | None = None
    access: str = "public"
    published_at: str | None = None

    def matches(self, query: Query) -> bool:
        return query.market in self.markets and self.asset == query.asset and self.basis == query.basis


def _products(asset: Asset) -> tuple[Capability, ...]:
    exchanges = ("SH", "SZ")
    domestic = exchanges if asset == "etf" else (*exchanges, "BJ")
    units = "ETF units" if asset == "etf" else "shares"
    return (
        Capability(
            "baostock",
            "baostock",
            "query_history_k_data_plus:3",
            asset,
            exchanges,
            units,
            "CNY",
            trading_state=True,
        ),
        Capability(
            "sina",
            "sina",
            "CN_MarketDataService.getKLineData",
            asset,
            exchanges,
            units,
            None,
            trailing_bars=1023,
        ),
        Capability(
            "tencent",
            "tencent",
            "fqkline:day",
            asset,
            exchanges,
            "lots (100)" if asset == "etf" else "lots (100); SH 688/689 in shares",
            None,
        ),
        Capability("eastmoney", "eastmoney", "kline:101:fqt=0", asset, exchanges, "lots (100)", "CNY"),
        Capability(
            "akshare",
            "sina",
            "fund_etf_hist_sina" if asset == "etf" else "stock_zh_a_hist_sina",
            asset,
            exchanges,
            units,
            "CNY",
        ),
        Capability(
            "tushare",
            "tushare",
            "fund_daily" if asset == "etf" else "daily",
            asset,
            domestic,
            "lots (100)",
            "1000 CNY",
            access="account",
        ),
        Capability("qmt", "qmt", "XtData:1d:none", asset, domestic, "lots (100)", "CNY", access="terminal"),
        Capability(
            "yahoo", "yahoo", "finance/chart:quote", asset, exchanges, units, None, basis="yahoo_native"
        ),
        Capability(
            "tdx",
            "tdx",
            "vipdoc:lday",
            asset,
            domestic,
            "user-confirmed file units" if asset == "etf" else "shares",
            "CNY",
            access="local_file",
        ),
    )


CAPABILITIES = (*_products("stock"), *_products("etf"))


def capabilities(query: Query | None = None) -> tuple[Capability, ...]:
    """List built-in products. A capability describes the interface, not an account entitlement."""
    return tuple(c for c in CAPABILITIES if query is None or c.matches(query))
