"""Vendor product definitions used by discovery, diagnosis, configuration and replay."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from ..model import Asset, Basis, Query
from ..source import Provider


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


@dataclass(frozen=True)
class FieldSpec:
    """Native field name, normalized name, source unit and public unit."""

    native: str
    name: str
    source_unit: str
    unit: str
    dtype: str = "decimal"
    nullable: bool = False
    description: str = ""


@dataclass(frozen=True)
class Product:
    dataset: str
    endpoint: str
    fields: tuple[FieldSpec, ...]
    keys: tuple[str, ...]
    frequency: str
    assets: tuple[Asset, ...]
    disclosure: str = "observed_at"
    markets: tuple[str, ...] = ("SH", "SZ")
    timezone: str = "Asia/Shanghai"
    schema_version: str = "1"


@dataclass(frozen=True)
class ProviderDefinition:
    name: str
    origin: str
    create: Callable[..., Provider] = field(repr=False)
    capabilities: tuple[Capability, ...] = ()
    products: tuple[Product, ...] = ()
    parser_version: str = "1"
    protocol_version: int = 1
    catalog_package: str | None = None
    native_decoders: Mapping[str, Callable[[bytes], Iterable[object]]] = field(
        default_factory=dict, repr=False, compare=False
    )


def daily_products(capabilities: tuple[Capability, ...], native: Mapping[str, str]) -> tuple[Product, ...]:
    products = []
    for cap in capabilities:
        volume_unit = "shares" if cap.asset == "stock" else "ETF units"
        fields = [
            FieldSpec(native["session"], "session", "market date", "market date", "date"),
            *(
                FieldSpec(native[name], name, cap.currency, cap.currency)
                for name in ("open", "high", "low", "close")
            ),
            FieldSpec(native["volume"], "volume", cap.native_volume, volume_unit, "integer", True),
        ]
        if cap.native_amount and "amount" in native:
            fields.append(
                FieldSpec(native["amount"], "amount", cap.native_amount, cap.currency, nullable=True)
            )
        if cap.trading_state and "state" in native:
            fields.append(
                FieldSpec(native["state"], "state", "supplier code", "trading state", "enum", True)
            )
        products.append(
            Product(
                f"cn.{cap.asset}.daily",
                cap.product,
                tuple(fields),
                ("symbol", "session"),
                cap.frequency,
                (cap.asset,),
                markets=cap.markets,
            )
        )
    return tuple(products)
