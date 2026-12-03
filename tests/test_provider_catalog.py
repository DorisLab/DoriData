import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import httpx

from doridata import ConfiguredClient, DataQuery, ObservationStore, Profile, Query, provider_catalog
from doridata.cli import main
from doridata.discovery import baseline, changes, refresh
from doridata.transport.http import HttpTransport
from doridata.upstream_pages import navigation


class ProviderCatalogTests(unittest.TestCase):
    def test_upstream_paths_and_every_installed_product(self):
        data = provider_catalog()["providers"]
        self.assertEqual(len(data), 10)
        for name, source in data.items():
            with self.subTest(source=name):
                linked = {
                    ds for r in source["upstream"]["entries"].values() for ds in r["installed_datasets"]
                }
                self.assertEqual(linked, set(source["installed"]))
                self.assertTrue(source["scope"]["origin"].startswith("https://"))
                self.assertTrue(all(p["fields"] and p["frequency"] for p in source["installed"].values()))
        minutes = provider_catalog(dataset="cn.stock.minute")["providers"]
        self.assertIn("access:历史分钟", minutes["tushare"]["upstream"]["entries"])
        self.assertIn("doc:370", minutes["tushare"]["upstream"]["entries"])
        self.assertFalse(minutes["tushare"]["installed"])
        self.assertEqual(minutes["qmt"]["local"]["products"]["cn.stock.minute"], {"status": "untested"})
        self.assertTrue(
            provider_catalog("baostock", search="profit")["providers"]["baostock"]["upstream"]["entries"]
        )

    def test_public_navigations_reject_truncation_and_unrelated_links(self):
        html = (
            '<a href="/outside">outside</a><div class="market"><a href="/one">目标</a>'
            '<a href="https://other.example/path">unrelated</a></div>'
        )

        def read(body):
            with httpx.Client(
                transport=httpx.MockTransport(lambda _: httpx.Response(200, text=body))
            ) as client:
                return navigation(
                    client, "https://quotes.example/nav", {"market": "grp"}, "quotes.example", marker="目标"
                )

        self.assertEqual(list(read(html)), ["nav:grp:quotes.example/one"])
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            read(html[:-6])
        with self.assertRaisesRegex(ValueError, "not recognized"):
            read(html.replace("目标", "other"))

    def test_monthly_report_preserves_dates_and_flags_manual_review(self):
        before = baseline()
        with patch("doridata.discovery.COLLECTORS", {}):
            after = refresh(before, None, checked_at="2027-01-01T03:15:00+00:00")
        for name in ("tencent", "yahoo", "nasdaq"):
            self.assertEqual(after["sources"][name]["state"], "review_due")
            self.assertEqual(
                after["sources"][name]["last_success"], before["sources"][name]["last_success"]
            )
        self.assertFalse(changes(before, after))
        old = {"sources": {"x": {"entries": {"a": {"name": "a", "reviewed_on": "2026-11-01"}, "b": {}}}}}
        new = {"sources": {"x": {"entries": {"a": {"name": "a", "reviewed_on": "2026-12-01"}, "c": {}}}}}
        self.assertEqual(
            [(r["id"], r["kind"]) for r in changes(old, new)], [("b", "removed"), ("c", "added")]
        )
        new["sources"]["x"]["entries"]["a"]["name"] = "renamed"
        self.assertEqual(changes(old, new)[0]["kind"], "changed")

    def test_local_sample_order_account_isolation_and_empty_database(self):
        request = DataQuery(
            Query.daily("510300.SH", "2025-06-16", "2025-06-20", asset="etf"), "cn.etf.daily"
        )
        response = {
            "code": 0,
            "data": {"sh510300": {"day": [["2025-06-17", "1.1", "1.2", "1.3", "1.0", "150"]]}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "private.db"
            store = ObservationStore(path, "terminal-a")
            self.assertEqual(store.latest(), {})
            self.assertFalse(path.exists())
            path.touch()
            self.assertEqual(store.latest(), {})
            http = HttpTransport(
                transport=httpx.MockTransport(lambda _: httpx.Response(200, json=response))
            )
            client = ConfiguredClient(Profile(), env={}, http=http, observations=store)
            receipt = client.doctor(request, "tencent")
            self.assertEqual(receipt["status"], "ok")
            client.collect(request, sources=("tencent",))
            endpoint = provider_catalog("tencent")["providers"]["tencent"]["installed"]["cn.etf.daily"][
                "endpoint"
            ]
            later = datetime.now(UTC) + timedelta(minutes=2)
            denied = {
                **receipt,
                "run_id": "another-account-outcome",
                "observed_at": later.isoformat(),
                "preflight": "not_entitled",
                "status": "not_entitled",
                "rows": 0,
                "attempts": (),
                "observed_from": None,
                "observed_to": None,
            }
            store.remember_probe(request, "tencent", endpoint, denied, client.profile.revision)
            store.remember_probe(request, "tencent", endpoint, receipt, client.profile.revision)
            result = provider_catalog("tencent", dataset="cn.etf.daily", observations=store)
            local = result["providers"]["tencent"]["local"]["products"]["cn.etf.daily"]
            self.assertEqual(local["latest"]["status"], "declared_restriction")
            self.assertEqual(local["last_success"]["observed_from"], "2025-06-17")
            self.assertEqual(local["last_success"]["observed_to"], "2025-06-17")
            self.assertEqual(local["last_success"]["requested_end"], "2025-06-20")
            self.assertNotIn("requests", local["latest"])
            self.assertEqual(ObservationStore(path, "terminal-b").latest(), {})

    def test_missing_credential_is_a_local_preflight_without_a_provider_call(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {}, clear=True):
            path = str(Path(tmp) / "mine.db")
            out = StringIO()
            with redirect_stdout(out):
                code = main(
                    [
                        "doctor",
                        "--source",
                        "tushare",
                        "--symbol",
                        "600519.SH",
                        "--asset",
                        "stock",
                        "--start",
                        "2025-06-17",
                        "--end",
                        "2025-06-17",
                        "--observations",
                        path,
                    ]
                )
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out.getvalue())["attempts"], [])
            r = provider_catalog("tushare", observations=ObservationStore(path, "local"))
            product = r["providers"]["tushare"]["local"]["products"]["cn.stock.daily"]
            self.assertEqual(
                (product["latest"]["phase"], product["status"]), ("preflight", "missing_credential")
            )
