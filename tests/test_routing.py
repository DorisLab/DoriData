import json
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import anyio
import httpx

from doridata import ConfigurationError, ConfiguredClient, DataQuery, FactJournal, Profile, Query
from doridata.transport.http import HttpTransport

D1, D2 = "2025-06-17", "2025-06-18"
WINDOW = Query.daily("600519.SH", D1, D2, asset="stock", expected_sessions=(D1, D2))


def http_client(handler, profile=None, **options):
    mock = httpx.MockTransport(handler)
    return ConfiguredClient(
        profile or Profile(),
        http=HttpTransport(transport=mock, async_transport=mock),
        env={"MY_TOKEN": "example-fake"},
        **options,
    )


def settings(routes=None):
    return Profile.model_validate(
        {
            "providers": {"tushare": {"token_env": "MY_TOKEN", "points": 2000}},
            "datasets": {} if routes is None else {"cn.stock.daily": routes},
        }
    )


def response(request, day=D1, *, price="10", amount=None):
    if request.url.host == "api.tushare.pro":
        payload = json.loads(request.content)
        fields = payload["fields"].split(",")
        row = {
            "ts_code": WINDOW.symbol,
            "trade_date": day.replace("-", ""),
            "open": price,
            "close": price,
            "high": price,
            "low": price,
            "vol": "1",
            "amount": amount or "0.05",
            "pe_ttm": None,
            "pb": "2.2",
            "total_mv": "2",
            "turnover_rate": "1",
        }
        return httpx.Response(
            200, json={"code": 0, "data": {"fields": fields, "items": [[row[f] for f in fields]]}}
        )
    return httpx.Response(
        200,
        json=[{"day": day, "open": price, "close": price, "high": price, "low": price, "volume": "100"}],
    )


class RoutingTests(unittest.TestCase):
    def test_native_async_http_preserves_decimal_and_order(self):
        def handle(req):
            return response(req, price="10.000000001")

        c = http_client(handle)
        requests = [
            DataQuery(Query.daily(code, D1, D1, asset="stock"), "cn.stock.daily", ("close",))
            for code in ("600519.SH", "000001.SZ")
        ]

        async def run():
            return [await c.acollect(r, sources=("sina",)) for r in requests]

        results = anyio.run(run)
        self.assertEqual([x.rows[0].values["close"] for x in results], [Decimal("10.000000001")] * 2)
        self.assertEqual([r.query.instrument.symbol for r in results], ["600519.SH", "000001.SZ"])

    def test_partial_windows_keep_each_price_group_and_read_each_once(self):
        calls = []

        def handle(req):
            calls.append(str(req.url.host))
            return response(req, day=D2 if req.method == "POST" else D1)

        routes = {
            "groups": {
                "ohlc": {"primary": "sina", "fallback": ["tushare.daily"], "selection": "per_session"}
            }
        }
        r = http_client(handle, settings(routes)).collect(
            DataQuery(WINDOW, "cn.stock.daily", ("open", "close"))
        )
        self.assertEqual(r.status, "ok")
        self.assertEqual([row.origins["open"].source for row in r.rows], ["sina", "tushare"])
        self.assertEqual(len(calls), 2)
        self.assertTrue(
            all(
                row.origins["close"] == row.origins["open"]
                or row.origins["close"].source == row.origins["open"].source
                for row in r.rows
            )
        )

    def test_field_lineage_requires_comparability_and_does_not_upgrade_turnover_comparison(self):
        q = Query.daily(WINDOW.symbol, D1, D1, asset="stock")

        def profile(evidence):
            field = {"sources": ["tushare.daily"]}
            if evidence:
                field["comparability"] = "sample-verified turnover scope"
            return settings(
                {
                    "groups": {"ohlc": {"primary": "sina", "compare": ["tushare"]}},
                    "fields": {"amount": field},
                }
            )

        req = DataQuery(q, "cn.stock.daily", ("close", "amount"))
        denied = http_client(response, profile(False)).collect(req)
        self.assertEqual(denied.rows[0].missing, {"amount": "unverified_cross_source_scope"})
        allowed = http_client(response, profile(True)).collect(req)
        self.assertEqual(allowed.status, "ok")
        row = allowed.rows[0]
        self.assertEqual(row.values["amount"], Decimal("50"))
        self.assertEqual(
            (row.origins["amount"].native, row.origins["amount"].comparison), ("amount", "single_source")
        )
        self.assertEqual(row.origins["close"].comparison, "independent")
        self.assertEqual(len({a.source for a in allowed.attempts}), 2)

    def test_supplement_with_conflicting_price_does_not_fill_field(self):
        def handle(req):
            return response(req, price="11" if req.method == "POST" else "10")

        q = Query.daily(WINDOW.symbol, D1, D1, asset="stock")
        rules = {
            "route": {"primary": "sina"},
            "fields": {"amount": {"sources": ["tushare.daily"], "comparability": "documented scope"}},
        }
        r = http_client(handle, settings(rules)).collect(
            DataQuery(q, "cn.stock.daily", ("close", "amount"))
        )
        self.assertEqual((r.status, r.rows), ("conflict", ()))
        self.assertTrue(r.differences)

    def test_restricted_source_cannot_be_promoted_by_single_source_filter(self):
        q = DataQuery(WINDOW, "cn.stock.daily")
        c = http_client(
            response,
            settings(
                {"route": {"primary": "sina", "fallback": ["tushare"], "unavailable_only": ["tushare"]}}
            ),
        )
        with self.assertRaises(ValueError):
            c.plan(q, sources=("tushare",))

    def test_conflict_keeps_both_sources_and_returns_no_price(self):
        def handle(req):
            return response(req, price="11" if req.method == "POST" else "10")

        q = Query.daily(WINDOW.symbol, D1, D1, asset="stock")
        c = http_client(handle, settings({"groups": {"ohlc": {"primary": "sina", "compare": ["tushare"]}}}))
        r = c.collect(DataQuery(q, "cn.stock.daily", ("close",)))
        self.assertEqual((r.status, r.rows), ("conflict", ()))
        self.assertTrue(any(d.field == "close" and d.blocking for d in r.differences))
        self.assertEqual(len([a for a in r.attempts if a.artifacts]), 2)

    def test_illegal_native_route_and_split_ohlc_rejected_offline(self):
        for rules in (
            {"fields": {"open": {"sources": ["sina"]}}},
            {"groups": {"ohlc": {"primary": "tushare.daily_basic"}}},
            {"fields": {"not_a_field": {"sources": ["tushare"]}}},
        ):
            with self.assertRaises(ConfigurationError):
                http_client(lambda req: self.fail("offline validation sent HTTP"), settings(rules))

    def test_shared_origin_does_not_count_as_independent_evidence(self):
        c = http_client(
            response, settings({"groups": {"ohlc": {"primary": "sina", "compare": ["akshare"]}}})
        )
        q = Query.daily(WINDOW.symbol, D1, D1, asset="stock")
        r = c.collect(DataQuery(q, "cn.stock.daily", ("close",)))
        self.assertEqual(r.status, "unconfirmed")
        self.assertIn("shared_origin", [a.status for a in r.attempts])

    def test_quarterly_and_semantic_null_receipt(self):
        c = http_client(response, settings())
        r = c.collect(
            DataQuery(
                Query.daily(WINDOW.symbol, D1, D1, asset="stock"),
                "cn.stock.valuation_daily",
                ("pe_ttm", "total_mv"),
            )
        )
        self.assertEqual(r.status, "ok")
        self.assertEqual(r.rows[0].values, {"pe_ttm": None, "total_mv": Decimal("20000")})
        self.assertEqual(r.rows[0].missing, {})
        self.assertEqual(r.rows[0].origins["pe_ttm"].endpoint, "daily_basic")

    def test_journal_remembers_observed_price_without_synthesizing_an_earlier_version(self):
        from dataclasses import replace

        price = ["10"]

        def handle(request):
            return response(request, price=price[0])

        q = DataQuery(Query.daily(WINDOW.symbol, D1, D1, asset="stock"), "cn.stock.daily", ("close",))
        with TemporaryDirectory() as tmp:
            c = http_client(handle, journal=FactJournal(Path(tmp) / "versions.sqlite"))
            before = datetime.now(UTC) - timedelta(days=2)
            old = c.collect(q, sources=("sina",))
            price[0] = "11"
            new = c.collect(q, sources=("sina",))
            historical = c.collect(replace(q, as_of=old.observed_at), sources=("sina",))
            self.assertEqual(historical.rows, old.rows)
            self.assertEqual(historical.run_id, old.run_id)
            self.assertNotEqual(old.rows, new.rows)
            self.assertEqual(
                c.collect(replace(q, as_of=before), sources=("sina",)).status, "not_observed_as_of"
            )
            self.assertEqual(
                c.collect(replace(q, as_of=new.observed_at), sources=("tencent",)).status,
                "not_observed_as_of",
            )

    def test_resume_uses_only_successful_shards_of_same_request_list(self):
        calls = []

        def handle(req):
            calls.append(req.method)
            if len(calls) == 2:
                return httpx.Response(404)
            return response(req)

        p = settings({"route": {"primary": "sina"}})
        requests = [
            DataQuery(Query.daily(s, D1, D1, asset="stock"), "cn.stock.daily", ("close",))
            for s in ("600519.SH", "000001.SZ")
        ]
        with TemporaryDirectory() as tmp:
            c = http_client(handle, p, journal=FactJournal(Path(tmp) / "batch.db"))

            async def run():
                first = await c.collect_many(requests, batch_id="example")
                second = await c.collect_many(requests, batch_id="example")
                return first, second

            first, second = anyio.run(run)
            self.assertEqual(sorted(x.status for x in first), ["no_candidate", "ok"])
            self.assertEqual([x.status for x in second], ["ok", "ok"])
            self.assertEqual(len(calls), 3)
            with self.assertRaises(ValueError):
                anyio.run(lambda: c.collect_many(requests[:1], batch_id="example"))
