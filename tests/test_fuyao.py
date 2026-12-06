import hashlib
import json
import tempfile
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

import httpx

from doridata import ConfiguredClient, DataQuery, Profile, Query, RunArchive, provider_catalog
from doridata.config.profile import ConfigurationError
from doridata.direct import _read
from doridata.providers.fuyao.api import API_KEY_ENV, Endpoint
from doridata.providers.fuyao.catalog import INDEX_URL, REQUIRED, discover
from doridata.transport.http import HttpTransport, Request

DAY = date(2026, 12, 3)
DAY_MS = 1_796_227_200_000
ETF = "510300.SH"
STOCK = "600519.SH"
KEY = "test-only-fuyao-key"
BAR = {
    "date_ms": DAY_MS,
    "open_price": 4.125,
    "high_price": 4.22,
    "low_price": 4.12,
    "close_price": 4.2,
    "volume": 1200,
    "turnover": 4980.5,
}


def response(data=None, *, code=0, message="success"):
    return httpx.Response(200, json={"code": code, "message": message, "data": data})


def transport(handler):
    return HttpTransport(transport=httpx.MockTransport(handler))


def read(dataset, handler, *, symbol=ETF, **kwargs):
    settings = {"start": DAY, "end": DAY, "include_raw": True, "env": {API_KEY_ENV: KEY}} | kwargs
    return _read(dataset, source="fuyao", symbol=symbol, http=transport(handler), **settings)


class FuyaoTests(unittest.TestCase):
    def test_stock_window_header_units_and_original_records(self):
        def handle(request):
            self.assertEqual(request.url.host, "fuyao.aicubes.cn")
            self.assertEqual(request.url.path, "/api/a-share/prices/historical")
            self.assertEqual(request.headers["X-api-key"], KEY)
            self.assertNotIn(KEY, str(request.url))
            self.assertEqual(
                dict(request.url.params),
                {
                    "thscode": STOCK,
                    "interval": "1d",
                    "adjust": "none",
                    "start": str(DAY_MS),
                    "end": str(DAY_MS + 86_399_999),
                },
            )
            return response({"thscode": STOCK, "interval": "1d", "adjust": "none", "item": [BAR]})

        handler = Mock(side_effect=handle)
        result = read(
            "cn.stock.daily",
            handler,
            symbol=STOCK,
            fields=("close", "volume", "amount"),
            expected_sessions=(DAY,),
        )
        self.assertEqual((result.status, handler.call_count), ("ok", 1))
        row = result.rows[0]
        self.assertEqual(row.values, {"close": Decimal("4.2"), "volume": 1200, "amount": Decimal("4980.5")})
        self.assertEqual(row.origins["volume"].unit, "shares")
        self.assertEqual(row.origins["volume"].endpoint, Endpoint.STOCK_HISTORY)
        self.assertEqual(result.raw_records[0]["open_price"], Decimal("4.125"))
        self.assertNotIn(KEY.encode(), result.raw_pages[0].body)

    def test_etf_forward_price_has_a_separate_product(self):
        handler = Mock(
            side_effect=lambda _: response(
                {"thscode": ETF, "interval": "1d", "adjust": None, "item": [BAR]}
            )
        )
        with self.assertRaisesRegex(ValueError, "No registered"):
            read("cn.etf.daily", handler)
        handler.assert_not_called()
        result = read("cn.etf.forward_adjusted_daily", handler)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.rows[0].values["open"], Decimal("4.125"))
        call = handler.call_args.args[0]
        self.assertEqual(call.url.path, "/api/fund/market/historical")
        self.assertNotIn("adjust", call.url.params)
        self.assertIn(
            "forward-adjusted", product_field("cn.etf.forward_adjusted_daily", "open")["description"]
        )

    def test_stock_rejects_wrong_basis_identity_or_session(self):
        data = {"thscode": STOCK, "interval": "1d", "adjust": "none", "item": [BAR]}
        for change in ({"adjust": "forward"}, {"thscode": "600000.SH"}, {"item": [BAR | {"date_ms": 0}]}):
            with self.subTest(change=change):
                result = read("cn.stock.daily", lambda _: response(data | change), symbol=STOCK)
                self.assertEqual(result.status, "invalid")
                self.assertFalse(result.rows)
                self.assertEqual(len(result.raw_pages), 1)

    def test_actions_and_nav_preserve_event_and_nav_semantics(self):
        action = {
            "ticker": STOCK.split(".")[0],
            "ex_date_ms": DAY_MS,
            "dividend_per_share": 0.12,
            "per_share_bonus": 0.1,
        }
        case = Mock(side_effect=lambda _: response({"thscode": STOCK, "item": [action]}))
        events = read("cn.stock.corporate_actions", case, symbol=STOCK)
        self.assertEqual(events.status, "ok")
        self.assertEqual(events.rows[0].values["stock_bonus"], Decimal("0.1"))
        self.assertIsNone(events.rows[0].announced_on)
        self.assertEqual(case.call_args.args[0].url.params["from"], str(DAY))

        nav = {"nav_date": DAY_MS, "unit_nav": 2.123, "adj_nav": 4.246}
        prior = nav | {"nav_date": DAY_MS - 86_400_000}
        case = Mock(side_effect=lambda _: response({"item": [prior, nav]}))
        result = read("cn.etf.nav", case)
        self.assertEqual((result.status, len(result.rows), len(result.raw_records)), ("ok", 1, 2))
        self.assertEqual(result.rows[0].values["adjusted_nav"], Decimal("4.246"))
        self.assertEqual(case.call_args.args[0].url.params["nav_type"], "unit,adj")
        self.assertEqual(case.call_args.args[0].url.params["range"], "fyear")

    def test_dividends_per_unit_and_replay_without_key(self):
        row = {
            "ex_dividend_date_ms": DAY_MS,
            "publish_date_ms": DAY_MS - 86_400_000,
            "registration_date_ms": DAY_MS - 86_400_000,
            "payment_date_ms": DAY_MS + 86_400_000,
            "per_ten_cash_before_tax": 1.23,
            "per_ten_cash_after_tax": 1.11,
            "progress": "2",
        }
        handle = Mock(side_effect=lambda _: response({"dividend_count": 1, "item": [row]}))
        profile = Profile.model_validate(
            {
                "providers": {"fuyao": {"enabled": True, "api_key_env": "MY_FUYAO"}},
                "datasets": {"cn.etf.dividends": {"route": {"primary": "fuyao"}}},
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            archive = RunArchive(Path(directory))
            client = ConfiguredClient(
                profile, env={"MY_FUYAO": KEY}, http=transport(handle), evidence=archive.keep
            )
            request = DataQuery(Query.daily(ETF, DAY, DAY, asset="etf"), "cn.etf.dividends")
            result = client.collect(request)
            self.assertEqual((result.status, handle.call_count), ("ok", 1))
            self.assertEqual(handle.call_args.args[0].url.params["fund_type"], "exchange")
            fact = result.rows[0]
            self.assertEqual(fact.announced_on, DAY - timedelta(days=1))
            self.assertEqual(fact.values["div_cash"], Decimal("0.123"))
            self.assertEqual(fact.values["cash_after_tax"], Decimal("0.111"))
            self.assertEqual(fact.values["div_proc"], "2")
            self.assertEqual(fact.origins["div_cash"].native_unit, "CNY/10 ETF units")
            with patch.dict("os.environ", {API_KEY_ENV: ""}):
                self.assertEqual(archive.reparse_product(result), result.rows)

    def test_missing_key_and_default_profile_do_not_send_requests(self):
        handler = Mock()
        result = read("cn.etf.nav", handler, env={})
        self.assertEqual(result.status, "missing_credential")
        handler.assert_not_called()
        client = ConfiguredClient(Profile(), env={API_KEY_ENV: KEY}, http=transport(handler))
        self.assertNotIn("fuyao", client.providers)
        enabled = Profile.model_validate({"providers": {"fuyao": {"enabled": True}}})
        with self.assertRaises(ConfigurationError):
            ConfiguredClient(enabled, env={})

    def test_default_fuyao_settings_keep_preexisting_profile_revision(self):
        profile = Profile()
        values = profile.model_dump(mode="json")
        del values["providers"]["nasdaq"]
        del values["providers"]["fuyao"]
        old_revision = hashlib.sha256(
            json.dumps(values, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        self.assertEqual(Profile.model_validate(values).revision, old_revision)
        self.assertNotEqual(
            Profile.model_validate({"providers": {"fuyao": {"enabled": True}}}).revision,
            old_revision,
        )

    def test_business_denial_and_rate_limit_keep_redacted_receipts(self):
        for code, expected in ((2003, "not_entitled"), (4001, "rate_limited"), (3002, "observed_empty")):
            with self.subTest(code=code):
                handler = Mock(side_effect=lambda _: response(code=code, message=f"server echo {KEY}"))
                result = read("cn.etf.nav", handler)
                self.assertEqual((result.status, handler.call_count), (expected, 1))
                self.assertFalse(result.raw_records)
                self.assertEqual(result.raw_pages[0].artifact.kind, "redacted-http-response")
                self.assertNotIn(KEY, repr(result.attempts) + result.raw_pages[0].body.decode())
        self.assertNotIn(KEY, repr(Request("https://example.com", secret=KEY, headers={"X-api-key": KEY})))

    def test_http_retry_after_is_honored_by_the_account_budget(self):
        handler = Mock(side_effect=lambda _: httpx.Response(429, headers={"Retry-After": "25"}))
        profile = Profile.model_validate(
            {"providers": {"fuyao": {"enabled": True, "account_budget": {"per_minute": 120}}}}
        )
        client = ConfiguredClient(profile, env={API_KEY_ENV: KEY}, http=transport(handler))
        q = DataQuery(Query.daily(ETF, DAY, DAY, asset="etf"), "cn.etf.nav")
        self.assertEqual(client.collect(q).attempts[0].retry_after, 25)
        self.assertEqual(client.collect(q).attempts[0].status, "rate_limited")
        self.assertEqual(handler.call_count, 1)

    def test_catalog_lists_documented_and_installed_products_separately(self):
        catalog = provider_catalog("fuyao")["providers"]["fuyao"]
        self.assertEqual(len(catalog["installed"]), 5)
        self.assertEqual(
            catalog["upstream"]["entries"]["doc:high-frequency"]["adapter_status"], "upstream_only"
        )
        self.assertNotIn("cn.etf.minute", catalog["installed"])
        index = "\n".join(
            f"- [{page}](https://fuyao.aicubes.cn/docs/api-reference/{page}/): documentation"
            for page in REQUIRED
        )
        adapter = httpx.MockTransport(lambda _: httpx.Response(200, text=index))
        with httpx.Client(transport=adapter) as client:
            entries, url = discover(client)
        self.assertEqual(url, INDEX_URL)
        self.assertEqual(set(entries), {f"doc:{page}" for page in REQUIRED})
        truncated = httpx.MockTransport(lambda _: httpx.Response(200, text=index.splitlines()[0]))
        with httpx.Client(transport=truncated) as client, self.assertRaises(ValueError):
            discover(client)


def product_field(dataset, name):
    product = provider_catalog("fuyao")["providers"]["fuyao"]["installed"][dataset]
    return next(field for field in product["fields"] if field["name"] == name)
