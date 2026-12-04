import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from doridata import (
    ConfiguredClient,
    DataQuery,
    Fact,
    FieldSpec,
    Product,
    Profile,
    ProviderDefinition,
    ProviderRegistry,
    Query,
    RunArchive,
    read,
)
from doridata.cli import main

PRODUCT = Product(
    "gb.rate.daily",
    "observations",
    (FieldSpec("O", "overnight", "percent", "percent", nullable=True),),
    ("symbol", "session"),
    "1d",
    ("rate",),
    markets=("GB",),
    timezone="Europe/London",
)
WIRE = b'[["2024-01-02", "-0.25"], ["2024-01-03", "0"], ["2024-01-04", null]]'


class ExampleRates:
    name = origin = "example_rates"
    basis = "unadjusted"

    def read_facts(self, request, spec, capture):
        for stamp, native in json.loads(capture.payload("observations", lambda: WIRE)):
            observed = date.fromisoformat(stamp)
            if request.instrument.start <= observed <= request.instrument.end:
                yield Fact(
                    (request.instrument.symbol, stamp),
                    observed,
                    {"overnight": None if native is None else Decimal(native)},
                    missing={"overnight": "not_reported"} if native is None else {},
                )


class RateTests(unittest.TestCase):
    def setUp(self):
        plugin = ProviderDefinition(
            "example_rates",
            "example_rates",
            ExampleRates,
            products=(PRODUCT,),
            native_decoders={"observations": json.loads},
        )
        self.registry = ProviderRegistry((plugin,))
        self.q = Query.rate("curve.gb", "2024-01-02", "2024-01-04")
        self.request = DataQuery(self.q, PRODUCT.dataset)

    def test_query_direct_raw_and_unit(self):
        result = read(
            PRODUCT.dataset,
            source="example_rates",
            symbol=self.q.symbol,
            start=self.q.start,
            end=self.q.end,
            registry=self.registry,
            include_raw=True,
        )
        self.assertEqual(result.status, "partial")
        self.assertEqual([r.values["overnight"] for r in result.rows], [Decimal("-0.25"), Decimal(0), None])
        self.assertEqual(result.rows[0].origins["overnight"].unit, "percent")
        self.assertEqual(result.rows[-1].missing, {"overnight": "not_reported"})
        self.assertEqual(result.raw_pages[0].body, WIRE)
        self.assertEqual(list(result.raw_records), json.loads(WIRE))

    def test_collect_archive_and_reparse(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = RunArchive(directory, registry=self.registry)
            client = ConfiguredClient(Profile(), registry=self.registry, evidence=archive.keep)
            self.assertEqual(client.plan(self.request)["candidates"][0]["eligibility"], "eligible")
            result = client.collect(self.request)
            self.assertEqual(result.source, "example_rates")
            self.assertEqual(archive.reparse_product(result), result.rows)
            self.assertEqual(client.doctor(self.request, "example_rates")["status"], "partial")

    def test_cli_default_dataset_and_values(self):
        with (
            patch.object(ProviderRegistry, "builtin", return_value=self.registry),
            redirect_stdout(io.StringIO()) as output,
        ):
            code = main(
                [
                    "read",
                    "--asset",
                    "rate",
                    "--source",
                    "example_rates",
                    "--symbol",
                    "CURVE.GB",
                    "--start",
                    "2024-01-02",
                    "--end",
                    "2024-01-03",
                ]
            )
        payload = json.loads(output.getvalue())
        self.assertEqual((code, payload["dataset"], payload["status"]), (0, PRODUCT.dataset, "ok"))
        self.assertEqual([r["values"]["overnight"] for r in payload["rows"]], ["-0.25", "0"])

    def test_market_and_asset_boundaries(self):
        self.assertEqual(Query.rate("2Y.US", self.q.start, self.q.end).asset, "rate")
        with self.assertRaises(ValueError):
            DataQuery(self.q, "us.rate.daily")
        for symbol, asset, basis in (
            ("CURVE.GB", "index", "unadjusted"),
            ("CURVE", "rate", "unadjusted"),
            ("CURVE.GB", "rate", "yahoo_native"),
            ("BAD.US", "stock", "unadjusted"),
        ):
            with self.subTest(symbol=symbol, asset=asset), self.assertRaises(ValueError):
                Query.daily(symbol, self.q.start, self.q.end, asset=asset, basis=basis)
