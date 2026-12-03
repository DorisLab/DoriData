import importlib
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from doridata import ConfiguredClient, Profile, ProviderRegistry, provider_catalog
from doridata.cli import main
from doridata.discovery import source_declarations


class PluginCatalogTests(unittest.TestCase):
    def test_only_explicit_registries_include_extension_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / "fixture_catalog"
            package.mkdir()
            (package / "__init__.py").touch()
            (package / "upstream.toml").write_text(
                'origin="https://example.org/data"\nmaintenance="manual"\nreviewed_on="2026-01-01"\n'
                '[[products]]\nid="test-product"\nname="Example observations"\n'
                '[[products]]\nid="future-product"\nname="Upstream only"\n',
                encoding="utf-8",
            )
            old = ProviderRegistry.builtin().get("tencent")
            product = replace(old.products[0], endpoint="test-product")

            class Example:
                name = origin = "example"

            plugin = replace(
                old,
                name="example",
                origin="example",
                create=Example,
                products=(product,),
                capabilities=(),
                catalog_package="fixture_catalog",
            )
            with patch.object(sys, "path", [tmp, *sys.path]):
                importlib.invalidate_caches()
                registry = ProviderRegistry((plugin,))
                try:
                    report = ConfiguredClient(Profile(), registry=registry).catalog()
                    item = report["providers"]["example"]
                    self.assertEqual(set(report["providers"]), {"example"})
                    self.assertEqual(
                        item["upstream"]["entries"]["test-product"]["installed_datasets"], [product.dataset]
                    )
                    self.assertEqual(
                        item["upstream"]["entries"]["future-product"]["adapter_status"], "upstream_only"
                    )
                    self.assertNotIn("example", provider_catalog()["providers"])
                    self.assertNotIn("example", source_declarations())
                    with (
                        patch("doridata.providers.registry.entry_points") as find,
                        redirect_stdout(StringIO()) as out,
                    ):
                        find.return_value = [type("Entry", (), {"load": lambda self: plugin})()]
                        self.assertEqual(main(["catalog", "--source", "example", "--plugin", "example"]), 0)
                        self.assertIn(
                            "test-product",
                            json.loads(out.getvalue())["providers"]["example"]["upstream"]["entries"],
                        )
                finally:
                    sys.modules.pop("fixture_catalog", None)

    def test_old_style_extension_still_lists_its_installed_products(self):
        old = ProviderRegistry.builtin().get("sina")
        registry = ProviderRegistry((replace(old, name="example", origin="custom"),))
        item = provider_catalog(registry=registry)["providers"]["example"]
        self.assertEqual(item["upstream"], {"state": "registered_only", "entries": {}})
        self.assertTrue(item["installed"])
