"""Fuyao registration, explicit daily capability and typed products."""

from __future__ import annotations

from collections.abc import Iterator

from ...contracts.provider import Product, ProviderDefinition
from ...contracts.records import DataQuery, Fact
from ...model import Bar, Query, SourceError
from ...quota import PROCESS_LIMITER, Budget, RateLimiter
from ...source import Capture
from . import observations, prices
from .api import Endpoint, FuyaoAPI, native_rows


class Fuyao:
    name = origin = "fuyao"
    basis = "unadjusted"

    def __init__(
        self,
        api_key: str | None = None,
        *,
        account_budget: Budget | None = None,
        limiter: RateLimiter = PROCESS_LIMITER,
        max_wait: float = 0,
    ) -> None:
        self._api = FuyaoAPI(api_key, account_budget=account_budget, limiter=limiter, max_wait=max_wait)

    @property
    def has_credentials(self) -> bool:
        return self._api.has_key

    def read(self, query: Query, capture: Capture) -> Iterator[Bar]:
        if not prices.STOCK_DAILY.matches(query):
            raise SourceError(
                "unsupported", "Fuyao standard daily bars require an unadjusted A-share stock"
            )
        yield from prices.read_bars(self._api, Endpoint.STOCK_HISTORY, query, capture)

    def read_facts(self, request: DataQuery, spec: Product, capture: Capture) -> Iterator[Fact]:
        query = request.instrument
        if (
            spec.dataset != request.dataset
            or query.asset not in spec.assets
            or query.market not in spec.markets
        ):
            raise SourceError("unsupported", "Fuyao product does not match the requested instrument")
        if spec == prices.ETF_FORWARD_DAILY:
            yield from prices.read_etf_prices(self._api, query, capture)
        elif spec in observations.PRODUCTS:
            yield from observations.read_observations(self._api, spec, query, capture)
        else:
            raise SourceError("unsupported", "Unknown Fuyao observation product")


DEFINITION = ProviderDefinition(
    "fuyao",
    "fuyao",
    Fuyao,
    (prices.STOCK_DAILY,),
    prices.PRODUCTS + observations.PRODUCTS,
    native_decoders={"http-response": native_rows, "redacted-http-response": native_rows},
)
