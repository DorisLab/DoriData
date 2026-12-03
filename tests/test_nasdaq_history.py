import json
import unittest
from datetime import date
from unittest.mock import Mock
from urllib.parse import parse_qs

import httpx

from doridata import ConfiguredClient, Profile, ProviderRegistry, Query
from doridata.direct import _read
from doridata.discovery import implemented
from doridata.providers.nasdaq import HistoryProduct, HistoryQuery
from doridata.transport.http import HttpTransport

DAY = date(2025, 1, 3)
STAMP = "2025-01-03T00:00:00"


def quote(symbol="KWEB", total=1, **values):
    row = {
        "date": "01/03/2025",
        "open": "$100",
        "high": "102",
        "low": "99",
        "close": "101",
        "volume": "1,234",
        **values,
    }
    return {"data": {"symbol": symbol, "totalRecords": total, "tradesTable": {"rows": [row]}}}


def giw():
    return {
        "iTotalRecords": 1,
        "aaData": [
            {"TimeStamp": STAMP, "TradeDate": STAMP, "High": 102.125, "Low": 99.25, "Value": 101.375}
        ],
    }


def run_read(dataset, symbol, status, data, **options):
    handler = Mock(return_value=httpx.Response(status, json=data))
    result = _read(
        dataset,
        source="nasdaq",
        symbol=symbol,
        start=DAY,
        end=DAY,
        env={},
        http=HttpTransport(transport=httpx.MockTransport(handler)),
        **options,
    )
    return result, handler


class NasdaqHistoryTests(unittest.TestCase):
    def test_product_dates_fields_and_same_call_original(self):
        for asset, symbol, end in (("etf", "KWEB", "2025-01-03"), ("index", "NDX", "2025-01-04")):
            with self.subTest(asset=asset):
                result, sent = run_read(
                    f"us.{asset}.quote_history", symbol + ".US", 200, quote(symbol), include_raw=True
                )
                self.assertEqual(result.status, "ok")
                (request,) = sent.call_args.args
                self.assertEqual(request.method, "GET")
                self.assertEqual(
                    dict(request.url.params),
                    {"assetclass": asset, "fromdate": DAY.isoformat(), "todate": end, "limit": "5000"},
                )
                self.assertEqual(result.rows[0].values["volume"], 1234)
                self.assertEqual(result.raw_records[0]["volume"], "1,234")
                self.assertEqual(
                    result.rows[0].origins["close"].evidence, (result.raw_pages[0].artifact.sha256,)
                )
                sent.assert_called_once()

    def test_giw_form_hlc_replay_and_missing_fields(self):
        result, sent = run_read("us.index.giw_history", "SOX.US", 200, giw(), include_raw=True)
        self.assertEqual(result.status, "ok")
        (request,) = sent.call_args.args
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.headers["Referer"], "https://indexes.nasdaq.com/Index/History/SOX")
        self.assertEqual(
            parse_qs(request.content.decode()),
            {
                "id": ["SOX"],
                "startDate": [DAY.isoformat()],
                "endDate": [DAY.isoformat()],
                "timeOfDay": ["EOD"],
            },
        )
        self.assertEqual(set(result.rows[0].values), {"session", "high", "low", "close"})
        query = HistoryQuery(HistoryProduct.GIW, "SOX", DAY, DAY)
        (bar,) = query.parse(result.raw_pages[0].body)
        self.assertEqual(result.raw_records, tuple(giw()["aaData"]))
        self.assertEqual(
            (bar.market_date, bar.high, bar.low, bar.close, bar.open, bar.volume),
            (DAY, 102.125, 99.25, 101.375, None, None),
        )

    def test_scope_identity_prices_paging_and_denial(self):
        for data in (quote("PGJ"), quote(total=2), quote(close="98"), quote(date="01/04/2025")):
            result, sent = run_read("us.etf.quote_history", "KWEB.US", 200, data, include_raw=True)
            self.assertEqual((result.status, result.rows), ("invalid", ()))
            self.assertEqual(json.loads(result.raw_pages[0].body), data)
            sent.assert_called_once()
        result, sent = run_read("us.etf.quote_history", "KWEB.US", 403, {})
        self.assertEqual(result.rows, ())
        self.assertIn("403", result.attempts[0].message)
        sent.assert_called_once()
        query = HistoryQuery(HistoryProduct.GIW, "SOX", DAY, DAY)
        bad = giw()
        bad["aaData"][0]["TradeDate"] = "2025-01-02T00:00:00"
        with self.assertRaises(ValueError):
            query.parse(bad)

    def test_existing_configuration_revision_and_new_override(self):
        old_revision = "bbd7e156733f014106f04ef29b430c3be497bf9ea64e987d28b4abeb70bc3eea"
        self.assertEqual(Profile().revision, old_revision)
        configured = Profile.model_validate({"providers": {"nasdaq": {"enabled": False}}})
        self.assertNotEqual(configured.revision, old_revision)

    def test_catalog_and_china_scope(self):
        self.assertEqual(
            set(implemented()["nasdaq"]),
            {"us.etf.quote_history", "us.index.quote_history", "us.index.giw_history"},
        )
        self.assertEqual(len(ProviderRegistry.builtin().get("nasdaq").products), 3)
        with self.assertRaises(ValueError):
            Query.daily("NDX.US", DAY, DAY, asset="stock")
        handler = Mock(side_effect=AssertionError("China endpoint must not be called"))
        client = ConfiguredClient(Profile(), http=HttpTransport(transport=httpx.MockTransport(handler)))
        q = Query.daily("NDX.US", DAY, DAY, asset="index")
        result = client.observe(q, "tencent")
        self.assertEqual(result.attempt.status, "unsupported")
        handler.assert_not_called()
