"""One registration supplies discovery, construction and offline parser identity."""

from __future__ import annotations

from collections.abc import Iterable
from importlib.metadata import entry_points

from ..contracts.provider import ProviderDefinition
from .akshare.definition import DEFINITION as AKSHARE_DEFINITION
from .baostock.definition import DEFINITION as BAOSTOCK_DEFINITION
from .eastmoney.definition import DEFINITION as EASTMONEY_DEFINITION
from .fuyao.definition import DEFINITION as FUYAO_DEFINITION
from .nasdaq.definition import DEFINITION as NASDAQ_DEFINITION
from .qmt.definition import DEFINITION as QMT_DEFINITION
from .sina.definition import DEFINITION as SINA_DEFINITION
from .tdx.definition import DEFINITION as TDX_DEFINITION
from .tencent.definition import DEFINITION as TENCENT_DEFINITION
from .tushare.definition import DEFINITION as TUSHARE_DEFINITION
from .yahoo.definition import DEFINITION as YAHOO_DEFINITION


class ProviderRegistry:
    def __init__(self, definitions: Iterable[ProviderDefinition] = ()):
        self._definitions: dict[str, ProviderDefinition] = {}
        for definition in definitions:
            self.register(definition)

    def register(self, definition: ProviderDefinition) -> None:
        if not isinstance(definition, ProviderDefinition) or definition.protocol_version != 1:
            raise ValueError("Unsupported provider registration protocol")
        if not definition.name or definition.name in self._definitions:
            raise ValueError(f"Duplicate or empty provider name: {definition.name}")
        self._definitions[definition.name] = definition

    @classmethod
    def builtin(cls) -> ProviderRegistry:
        return cls(
            (
                SINA_DEFINITION,
                TENCENT_DEFINITION,
                EASTMONEY_DEFINITION,
                YAHOO_DEFINITION,
                BAOSTOCK_DEFINITION,
                AKSHARE_DEFINITION,
                QMT_DEFINITION,
                TUSHARE_DEFINITION,
                TDX_DEFINITION,
                NASDAQ_DEFINITION,
                FUYAO_DEFINITION,
            )
        )

    def enable_plugin(self, name: str) -> None:
        matches = tuple(entry_points(group="doridata.providers", name=name))
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one installed entry point for {name}")
        definition = matches[0].load()
        if not isinstance(definition, ProviderDefinition) or definition.name != name:
            raise ValueError(f"Plugin identity differs from {name}")
        self.register(definition)

    @property
    def definitions(self) -> tuple[ProviderDefinition, ...]:
        return tuple(self._definitions.values())

    def get(self, name: str) -> ProviderDefinition:
        return self._definitions[name]

    def create(self, name: str, **options):
        definition = self.get(name)
        provider = definition.create(**options)
        if (provider.name, provider.origin) != (definition.name, definition.origin):
            raise ValueError(f"Registered identity differs from adapter {name}")
        return provider

    def capabilities(self, query=None):
        return tuple(
            cap
            for item in self.definitions
            for cap in item.capabilities
            if query is None or cap.matches(query)
        )
