"""Listed Nasdaq products, field lineage and the single-source reader."""

from ...contracts.provider import Capability, FieldSpec, Product, ProviderDefinition
from ...contracts.records import Fact
from ...model import Bar, SourceError, number
from .history import HistoryProduct, HistoryQuery


def product(dataset, endpoint, asset, fields):
    return Product(
        dataset,
        endpoint,
        tuple(
            FieldSpec(native, name, unit, unit, nullable=name == "volume") for native, name, unit in fields
        ),
        ("symbol", "session"),
        "1d",
        (asset,),
        markets=("US",),
        timezone="America/New_York",
    )


def quote_fields(price_unit, volume_unit):
    return (
        ("date", "session", "date"),
        *((key, key, price_unit) for key in ("open", "high", "low", "close")),
        ("volume", "volume", volume_unit),
    )


PRODUCTS = (
    product("us.etf.quote_history", HistoryProduct.QUOTE_ETF, "etf", quote_fields("USD", "ETF units")),
    product(
        "us.index.quote_history",
        HistoryProduct.QUOTE_INDEX,
        "index",
        quote_fields("index points", "vendor-reported volume"),
    ),
    product(
        "us.index.giw_history",
        HistoryProduct.GIW,
        "index",
        (
            ("TimeStamp", "session", "date"),
            ("High", "high", "index points"),
            ("Low", "low", "index points"),
            ("Value", "close", "index points"),
        ),
    ),
)
ETF_QUOTES = Capability(
    "nasdaq",
    "nasdaq",
    HistoryProduct.QUOTE_ETF,
    "etf",
    ("US",),
    "ETF units",
    None,
    market_timezone="America/New_York",
    currency="USD",
)


class Nasdaq:
    name = origin = "nasdaq"
    basis = "unadjusted"

    @staticmethod
    def _history(instrument, endpoint, capture):
        query = HistoryQuery(HistoryProduct(endpoint), instrument.code, instrument.start, instrument.end)
        data = capture.http.fetch(query.request(), capture)
        try:
            return query.parse(data)
        except ValueError as exc:
            raise SourceError("invalid", str(exc)) from exc

    def read(self, query, capture):
        if not ETF_QUOTES.matches(query):
            raise SourceError("unsupported", "Choose a Nasdaq index product explicitly")
        for bar in self._history(query, HistoryProduct.QUOTE_ETF, capture):
            yield Bar.parse(bar.market_date, bar.open, bar.high, bar.low, bar.close, bar.volume)

    def read_facts(self, request, spec, capture):
        q = request.instrument
        for bar in self._history(q, spec.endpoint, capture):
            values = {"session": bar.market_date}
            for field in spec.fields:
                if field.name != "session":
                    value = getattr(bar, field.name)
                    values[field.name] = number(value) if value is not None else None
            yield Fact(
                (q.symbol, bar.market_date.isoformat()),
                bar.market_date,
                values,
                missing={name: "source_null" for name, value in values.items() if value is None},
            )


DEFINITION = ProviderDefinition("nasdaq", "nasdaq", Nasdaq, (ETF_QUOTES,), PRODUCTS)
