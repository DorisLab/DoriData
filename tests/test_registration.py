import json
import unittest
from tempfile import TemporaryDirectory

from doridata import (
    Bar,
    Client,
    DataQuery,
    Policy,
    Profile,
    ProviderDefinition,
    ProviderRegistry,
    Query,
    RunArchive,
)
from doridata.contracts.provider import Capability, daily_products
from doridata.runtime import ConfiguredClient


class SampleAdapter:
    name = origin = "sample"
    basis = "unadjusted"

    def read(self, q, capture):
        data = json.loads(capture.payload("sample-feed", lambda: b'{"close":"10"}'))
        return [Bar.parse(q.start, data["close"], data["close"], data["close"], data["close"], 100)]


class RegistrationTests(unittest.TestCase):
    def test_explicit_plugin_discovery_live_selection_and_raw_replay_share_identity(self):
        cap = Capability("sample", "sample", "sample_daily", "stock", ("SH",), "shares", None)
        fields = {n: n for n in ("session", "open", "high", "low", "close", "volume")}
        definition = ProviderDefinition(
            "sample", "sample", SampleAdapter, (cap,), daily_products((cap,), fields), "v3"
        )
        registry = ProviderRegistry.builtin()
        registry.register(definition)
        profile = Profile.model_validate({"datasets": {"cn.stock.daily": {"route": {"primary": "sample"}}}})
        q = Query.daily("600519.SH", "2025-06-17", "2025-06-17", asset="stock")
        c = ConfiguredClient(profile, registry=registry)
        self.assertEqual(c.describe("sample")["providers"][0]["parser_version"], "v3")
        r = c.collect(DataQuery(q, "cn.stock.daily", ("close",)))
        self.assertEqual(r.rows[0].origins["close"].parser_version, "v3")
        with TemporaryDirectory() as temp:
            archive = RunArchive(temp, registry=registry)
            o, k = archive.record(Client(registry=registry), q, Policy(("sample",)))
            self.assertEqual(archive.replay(k, reparse=True).bars, o.bars)
        with self.assertRaises(ValueError):
            registry.register(definition)
