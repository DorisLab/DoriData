import json
import unittest
from datetime import date
from unittest.mock import Mock, patch

import httpx

from doridata import Tushare, TushareAccount, read
from doridata.direct import _read
from doridata.discovery import changes, implemented, refresh
from doridata.providers.tushare.exact import DailyFeed, DailyPage, collect_daily_keys
from doridata.transport.http import HttpTransport

SYMBOL = "600519.SH"
DAY = date(2025, 6, 17)
NEXT = date(2025, 6, 19)
ROW = {
    "ts_code": SYMBOL,
    "trade_date": "20250617",
    "open": 1.11,
    "high": 1.12,
    "low": 1.01,
    "close": 1.11,
    "vol": 1,
    "amount": 0.111,
    "pre_close": 1.02,
}


class SingleSourceTests(unittest.TestCase):
    def test_free_partial_window_and_malformed_ohlc_keep_original_once(self):
        row = ["2025-06-17", "1.1", "1.2", "1.3", "1.0", "150"]
        vendor = {"code": 0, "data": {"sh510300": {"day": [row]}}}
        for high, expected, raw in (("1.3", "ok", False), ("1.3", "ok", True), ("0.9", "invalid", True)):
            row[3] = high
            handler = Mock(return_value=httpx.Response(200, json=vendor))
            result = _read(
                "cn.etf.daily",
                source="tencent",
                symbol="510300.SH",
                start=DAY,
                end=NEXT,
                include_raw=raw,
                env={},
                http=HttpTransport(transport=httpx.MockTransport(handler)),
            )
            self.assertEqual(result.status, expected)
            self.assertEqual(len(result.rows), int(expected == "ok"))
            self.assertEqual(result.raw_records, (row,) if raw else ())
            self.assertEqual(handler.call_count, 1)

    def test_quarter_uses_report_period_and_native_factor_comes_from_same_page(self):
        for dataset, endpoint, field, params in (
            ("cn.stock.financials", "fina_indicator", "eps", {"report_period": "2025-03-31"}),
            ("cn.stock.adjustment", "adj_factor", "adj_factor", {"start": DAY, "end": NEXT}),
        ):

            def response(req):
                payload = json.loads(req.content)
                self.assertEqual(payload["api_name"], endpoint)
                if endpoint == "fina_indicator":
                    self.assertEqual(payload["params"].get("period"), "20250331")
                names = payload["fields"].split(",")
                values = {
                    "ts_code": SYMBOL,
                    "trade_date": "20250617",
                    "end_date": "20250331",
                    "ann_date": "20250419",
                    "update_flag": "1",
                    field: "1.2300",
                }
                return httpx.Response(
                    200,
                    json={"code": 0, "data": {"fields": names, "items": [[values.get(n) for n in names]]}},
                )

            handler = Mock(side_effect=response)
            result = _read(
                dataset,
                source="tushare",
                symbol=SYMBOL,
                fields=(field,),
                include_raw=True,
                env={"TUSHARE_TOKEN": "sample", "TUSHARE_ENDPOINTS": endpoint},
                http=HttpTransport(transport=httpx.MockTransport(handler)),
                **params,
            )
            self.assertEqual((result.status, handler.call_count), ("ok", 1))
            self.assertEqual(result.raw_records[0][field], "1.2300")
            self.assertEqual(result.rows[0].origins[field].endpoint, endpoint)

    def test_minute_market_time_and_private_credentials(self):
        with patch.dict(
            "os.environ", {"TUSHARE_TOKEN": "", "TUSHARE_POINTS": "120", "TUSHARE_ENDPOINTS": ""}
        ):
            result = read("cn.stock.adjustment", source="tushare", symbol=SYMBOL, start=DAY, end=DAY)
        self.assertIn(result.status, ("not_entitled", "unavailable"))
        with self.assertRaisesRegex(ValueError, "ordered"):
            read(
                "cn.stock.minute",
                source="qmt",
                symbol=SYMBOL,
                start="2025-06-17T10:30",
                end="2025-06-17T10:00",
            )
        frame = Mock()
        frame.to_dict.return_value = {
            "columns": ["open", "high", "low", "close", "volume", "amount"],
            "index": ["20250617093000", "20250617093100"],
            "data": [[1, 1, 1, 1, 10, 1000], [1, 1, 1, 1, 20, 2000]],
        }
        sdk = Mock()
        sdk.get_market_data_ex.return_value = {SYMBOL: frame}
        with patch("doridata.routing.plan.find_spec", return_value=True):
            result = _read(
                "cn.stock.minute",
                source="qmt",
                symbol=SYMBOL,
                start="2025-06-17T01:31+00:00",
                end="2025-06-17T09:31",
                include_raw=True,
                env={},
                provider_options={"qmt": {"xtdata": sdk}},
            )
        self.assertEqual((result.status, len(result.rows), len(result.raw_records)), ("ok", 1, 2))
        self.assertEqual(sdk.get_market_data_ex.call_count, 1)

    def test_exact_request_returns_each_key_partial_outcomes_and_original(self):
        capture = []
        fields = list(ROW)
        handler = Mock(
            return_value=httpx.Response(
                200, json={"code": 0, "data": {"fields": fields, "items": [list(ROW.values())]}}
            )
        )
        page_reader = DailyFeed(
            Tushare(TushareAccount("sample")), http=HttpTransport(transport=httpx.MockTransport(handler))
        )
        rows = collect_daily_keys([(SYMBOL, DAY), (SYMBOL, NEXT)], page_reader, on_page=capture.append)
        self.assertEqual([r.status for r in rows], ["ok", "missing"])
        self.assertEqual((handler.call_count, len(capture[0].requests)), (1, 1))
        self.assertEqual(
            {k: str(v) for k, v in rows[0].native.items()}, {k: str(v) for k, v in ROW.items()}
        )
        self.assertEqual(rows[0].bar.volume, 100)
        for page, status in (
            ([ROW, ROW], "invalid"),
            ([dict(ROW, ts_code="000001.SZ")], "invalid"),
            ([ROW] * 6000, "truncated"),
        ):
            (row,) = collect_daily_keys([(SYMBOL, DAY)], lambda s, a, b: DailyPage(s, a, b, page))
            self.assertEqual(row.status, status)
        (row,) = collect_daily_keys(
            [(SYMBOL, DAY)], lambda s, a, b: DailyPage(s, a, b, [], status="rate_limited", retry_after=42)
        )
        self.assertEqual((row.status, row.retry_after), ("rate_limited", 42))

    def test_catalog_repeated_failure_and_new_upstream_do_not_change_installed_routes(self):
        def fresh(_):
            return {"native-id": {"conditions": ["separate entitlement"]}}, "https://example.org"

        old = {"schema": "doridata.upstream-catalog.v1", "sources": {}}
        new = refresh(old, None, collectors={"tushare": fresh}, checked_at="first")
        later = refresh(new, None, collectors={"tushare": fresh}, checked_at="later")
        self.assertEqual(len(changes(old, new)), 1)
        self.assertEqual(changes(new, later), [])
        self.assertNotIn("native-id", implemented()["tushare"])
        broken = refresh(later, None, collectors={"tushare": lambda _: ({}, "")}, checked_at="failed")
        self.assertEqual(changes(new, broken), [])
        self.assertEqual(broken["sources"]["tushare"]["last_success"], "later")
        self.assertEqual(broken["sources"]["tushare"]["state"], "stale")
