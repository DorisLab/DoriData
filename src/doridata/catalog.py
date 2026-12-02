"""Machine-readable contracts of the registered sources."""

from .contracts.provider import Capability
from .model import Query
from .providers.registry import ProviderRegistry

CAPABILITIES = ProviderRegistry.builtin().capabilities()


def capabilities(
    query: Query | None = None, *, registry: ProviderRegistry | None = None
) -> tuple[Capability, ...]:
    if registry is not None:
        return registry.capabilities(query)
    return tuple(c for c in CAPABILITIES if query is None or c.matches(query))
