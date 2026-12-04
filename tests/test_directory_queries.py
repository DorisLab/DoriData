import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import date
from unittest.mock import patch

import pytest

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
from doridata.config.profile import Scope

DAY = date(2026, 1, 5)
DIRECTORY = Product(
    "cn.directory.members",
    "members",
    (FieldSpec("id", "member", "identifier", "identifier", "string"),),
    ("region", "member", "observation"),
    "snapshot",
    ("directory",),
    markets=("CN",),
)
INDEX = Product(
    "cn.index.levels",
    "levels",
    DIRECTORY.fields,
    ("instrument", "session"),
    "1d",
    ("index",),
    markets=("CSI",),
)


class Example:
    name = origin = "example"
    basis = "unadjusted"

    def read_facts(self, request, spec, capture):
        data = capture.payload("table", lambda: b'["A","B"]')
        if request.instrument.asset in ("index", "future"):
            yield Fact((request.instrument.symbol, str(DAY)), DAY, {"member": "A"})
            return
        for member in json.loads(data):
            yield Fact((request.instrument.symbol, member, str(DAY)), DAY, {"member": member})


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        self.registry = ProviderRegistry(
            (
                ProviderDefinition(
                    Example.name,
                    Example.origin,
                    Example,
                    products=(DIRECTORY, INDEX),
                    native_decoders={"table": json.loads},
                ),
            )
        )

    def test_region_direct_and_archive_without_an_instrument(self):
        result = read(
            DIRECTORY.dataset,
            source="example",
            start=DAY,
            end=DAY,
            include_raw=True,
            registry=self.registry,
        )
        self.assertEqual((result.status, result.raw_records), ("ok", ("A", "B")))
        first, second = result.rows
        self.assertEqual(first.key, ("CN", "A", str(DAY)))
        self.assertEqual(second.values, {"member": "B"})
        self.assertIsNot(first.origins, second.origins)
        with tempfile.TemporaryDirectory() as tmp:
            archive = RunArchive(tmp, registry=self.registry)
            q = DataQuery(Query.directory("cn", DAY), DIRECTORY.dataset)
            client = ConfiguredClient(Profile(), registry=self.registry, evidence=archive.keep)
            saved = client.collect(q)
            self.assertEqual(saved.status, "ok")
            self.assertEqual(archive.reparse_product(saved), saved.rows)
        with (
            patch.object(ProviderRegistry, "builtin", return_value=self.registry),
            redirect_stdout(io.StringIO()) as out,
        ):
            code = main(
                [
                    "read",
                    "--source",
                    "example",
                    "--dataset",
                    DIRECTORY.dataset,
                    "--asset",
                    "directory",
                    "--start",
                    str(DAY),
                    "--end",
                    str(DAY),
                ]
            )
        self.assertEqual((code, json.loads(out.getvalue())["status"]), (0, "ok"))

    def test_domestic_index_direct_and_region_boundaries(self):
        result = read(
            INDEX.dataset, source="example", symbol="000985.CSI", start=DAY, end=DAY, registry=self.registry
        )
        self.assertEqual(result.status, "ok")
        for dataset, market in ((DIRECTORY.dataset, "CN"), (INDEX.dataset, "CSI")):
            Scope(dataset=dataset, market=market, rule={"primary": "example"})
        with self.assertRaises(ValueError):
            Scope(dataset="cn.stock.daily", market="CSI", rule={"primary": "example"})
        with self.assertRaises(ValueError):
            DataQuery(Query.directory("GB", DAY), DIRECTORY.dataset)
        with self.assertRaises(ValueError):
            Query.directory("600519.SH", DAY)
        with self.assertRaises(ValueError):
            read(INDEX.dataset, source="example", start=DAY, end=DAY, registry=self.registry)

    def test_asian_index_direct_queries_and_scopes(self):
        for symbol, region in (
            ("HSCEI.HK", "hk"),
            ("N225.JP", "jp"),
            ("KOSPI.KR", "kr"),
            ("TWII.TW", "tw"),
        ):
            with self.subTest(symbol=symbol):
                dataset = f"{region}.index.levels"
                market = region.upper()
                registry = ProviderRegistry(
                    (
                        ProviderDefinition(
                            Example.name,
                            Example.origin,
                            Example,
                            products=(replace(INDEX, dataset=dataset, markets=(market,)),),
                            native_decoders={"table": json.loads},
                        ),
                    )
                )
                result = read(
                    dataset, source="example", symbol=symbol, start=DAY, end=DAY, registry=registry
                )
                self.assertEqual(result.status, "ok")
                self.assertEqual(result.rows[0].key, (symbol, str(DAY)))
                Scope(dataset=dataset, market=market, rule={"primary": "example"})
        with self.assertRaises(ValueError):
            Scope(dataset="jp.index.levels", market="HK", rule={"primary": "example"})
        with self.assertRaises(ValueError):
            Query.daily("000001.HK", DAY, DAY, asset="stock")
        with self.assertRaises(ValueError):
            DataQuery(Query.daily("KOSPI.KR", DAY, DAY, asset="index"), "jp.index.levels")

    def test_registered_future_queries_use_contract_market(self):
        dataset = "us.future.levels"
        future = replace(INDEX, dataset=dataset, assets=("future",), markets=("US",))

        class ExampleFuture(Example):
            basis = "yahoo_native"

        registry = ProviderRegistry(
            (
                ProviderDefinition(
                    Example.name,
                    Example.origin,
                    ExampleFuture,
                    products=(future,),
                    native_decoders={"table": json.loads},
                ),
            )
        )
        q = Query.daily("gc.us", DAY, DAY, asset="future", basis="yahoo_native")
        self.assertEqual((q.symbol, q.market, q.region), ("GC.US", "US", "us"))
        result = read(
            dataset, source="example", symbol=q.symbol, start=DAY, end=DAY, registry=registry, basis=q.basis
        )
        self.assertEqual((result.status, result.rows[0].key), ("ok", (q.symbol, str(DAY))))
        Scope(dataset=dataset, market="US", rule={"primary": "example"})
        with self.assertRaises(ValueError):
            Scope(dataset=dataset, market="HK", rule={"primary": "example"})
        with self.assertRaises(ValueError):
            Query.daily("GC", DAY, DAY, asset="future")


def test_shenwan_symbols_apply_to_the_domestic_index_product():
    query = Query.daily("801010.SI", DAY, DAY, asset="index")
    assert query.market == "SI" and query.region == "cn"
    Scope(dataset="cn.index.levels", market="SI", rule={"primary": "shenwan"})
    with pytest.raises(ValueError):
        Scope(dataset="cn.stock.daily", market="SI", rule={"primary": "shenwan"})
    with pytest.raises(ValueError):
        Query.daily("801010.SI", DAY, DAY, asset="stock")
