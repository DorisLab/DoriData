import json
import struct
import tempfile
import unittest
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from http_fixture import mock_http_requests

from doridata import (
    QMT,
    AKShare,
    BaoStock,
    Capture,
    Client,
    Eastmoney,
    Query,
    Sina,
    SourceError,
    Tencent,
    TongdaXin,
    Yahoo,
)
from doridata.source import fetch_json, windows

DAY = date(2025, 6, 18)
ETF = Query.daily("510300.SH", DAY, DAY, asset="etf", expected_sessions=(DAY,))
STOCK = Query.daily("600519.SH", DAY, DAY, asset="stock", expected_sessions=(DAY,))


class WebTests(unittest.TestCase):
    @mock_http_requests
    def test_tencent_uses_unadjusted_series_and_board_volume(self, fetch):
        for code, asset, units in (("510300.SH", "etf", 400), ("688001.SH", "stock", 4)):
            query = Query.daily(code, DAY, DAY, asset=asset)
            fetch.return_value = httpx.Response(200, json={
                "code": 0,
                "data": {
                    query.prefixed: {
                        "day": [
                            ["2025-06-17", "3", "3.1", "3.2", "3", "1"],
                            [str(DAY), "3", "3.1", "3.2", "3", "4"],
                        ]
                    }
                },
            })
            o = Client([Tencent()]).observe(query, "tencent")
            self.assertEqual(
                (o.attempt.status, len(o.bars), o.bars[0].volume, o.bars[0].high),
                ("ok", 1, units, Decimal("3.2")),
            )
        fetch.return_value = httpx.Response(200, json={"code": 0, "data": {ETF.prefixed: {"qfqday": []}}})
        self.assertEqual(Client([Tencent()]).observe(ETF, "tencent").attempt.status, "invalid")

    @mock_http_requests
    def test_eastmoney_checks_code_market_and_amount(self, fetch):
        data = {"code": ETF.code, "market": 1, "klines": [f"{DAY},3,3.01,3.2,2.9,1.01,306.67"]}
        fetch.return_value = httpx.Response(200, json={"rc": 0, "data": data})
        o = Client([Eastmoney()]).observe(ETF, "eastmoney")
        self.assertEqual((o.bars[0].volume, o.bars[0].amount), (101, Decimal("306.67")))
        self.assertEqual(fetch.call_args.args[0].url.params["fqt"], "0")
        data["market"] = 0
        fetch.return_value = httpx.Response(200, json={"rc": 0, "data": data})
        self.assertEqual(Client([Eastmoney()]).observe(ETF, "eastmoney").attempt.status, "invalid")

    @mock_http_requests
    def test_sina_trailing_bound_and_missing_amount(self, fetch):
        row = {"day": str(DAY), "open": "3", "low": "3", "high": "3.1", "close": "3.1", "volume": "111"}
        fetch.return_value = httpx.Response(200, json=[row])
        o = Client([Sina()]).observe(ETF, "sina")
        self.assertEqual((o.bars[0].volume, o.bars[0].amount), (111, None))
        fetch.return_value = httpx.Response(200, json=[row] * 1023)
        earlier = Query.daily(ETF.symbol, "2024-01-01", DAY, asset="etf")
        self.assertEqual(Client([Sina()]).observe(earlier, "sina").attempt.status, "incomplete")

    @mock_http_requests
    def test_yahoo_basis_local_session_and_native_quote(self, fetch):
        stamp = int(datetime(2025, 6, 17, 18, tzinfo=UTC).timestamp())
        series = {
            "meta": {"symbol": "510300.SS", "currency": "CNY"},
            "timestamp": [stamp],
            "indicators": {
                "quote": [{"open": [3], "high": [4], "low": [3], "close": [4], "volume": [109]}],
                "adjclose": [{"adjclose": [2]}],
            },
        }
        fetch.return_value = httpx.Response(200, json={"chart": {"result": [series], "error": None}})
        client = Client([Yahoo()])
        self.assertEqual(client.observe(ETF, "yahoo").attempt.status, "unsupported")
        fetch.assert_not_called()
        native = Query.daily(ETF.symbol, DAY, DAY, asset="etf", basis="yahoo_native")
        o = client.observe(native, "yahoo")
        self.assertEqual((o.bars[0].session, o.bars[0].close, o.bars[0].volume), (DAY, 4, 109))
        series["meta"]["currency"] = "USD"
        fetch.return_value = httpx.Response(200, json={"chart": {"result": [series], "error": None}})
        self.assertEqual(client.observe(native, "yahoo").attempt.status, "invalid")

    def test_year_chunks_are_contiguous_across_leap_years(self):
        query = Query.daily(STOCK.symbol, "2024-01-01", "2025-01-01", asset="stock")
        self.assertEqual(
            list(windows(query)),
            [(date(2024, 1, 1), date(2024, 12, 31)), (date(2025, 1, 1), date(2025, 1, 1))],
        )


class SdkTests(unittest.TestCase):
    @patch("doridata.providers.baostock.daily.module")
    def test_baostock_identity_units_and_session_cleanup(self, module):
        bs = module.return_value
        bs.login.return_value.error_code = "0"
        response = bs.query_history_k_data_plus.return_value
        response.error_code = "0"
        response.next.side_effect = (True, False)
        response.get_row_data.return_value = [
            str(DAY),
            "sh.510300",
            "3",
            "4",
            "3",
            "4",
            "101",
            "380",
            "3",
            "1",
        ]
        client = Client([BaoStock()])
        o = client.observe(ETF, "baostock")
        self.assertEqual(
            (o.bars[0].volume, o.bars[0].state, o.attempt.artifacts[0].kind), (101, "trading", "sdk-rows")
        )
        self.assertEqual(bs.query_history_k_data_plus.call_args.kwargs["adjustflag"], "3")
        response.error_code = "9"
        self.assertEqual(client.observe(ETF, "baostock").attempt.status, "unavailable")
        self.assertEqual(bs.logout.call_count, 2)

    @patch("doridata.providers.akshare.daily.module")
    def test_akshare_names_underlying_source_and_filters_etf_frame(self, module):
        ak = module.return_value
        frame = ak.fund_etf_hist_sina.return_value
        frame.to_dict.return_value = {
            "columns": ["date", "open", "high", "low", "close", "volume", "amount"],
            "index": [0, 1],
            "data": [[d, 3, 4, 3, 4, 101, 345] for d in (date(2024, 1, 1), DAY)],
        }
        client = Client([AKShare()])
        o = client.observe(ETF, "akshare")
        self.assertEqual(
            (len(o.bars), o.attempt.origin, o.attempt.artifacts[0].kind), (1, "sina", "sdk-frame")
        )
        ak.stock_zh_a_hist_sina.return_value = frame
        self.assertEqual(client.observe(STOCK, "akshare").attempt.status, "ok")
        self.assertEqual(ak.stock_zh_a_hist_sina.call_args.kwargs["adjust"], "")

    def test_qmt_reads_without_download_or_fill_and_preserves_etf_ticks(self):
        xt = Mock()
        frame = Mock()
        frame.to_dict.return_value = {
            "columns": ["open", "high", "low", "close", "volume", "amount"],
            "index": ["20250618"],
            "data": [[3.9890000000000003, 4.0, 3.9, 3.9890000000000003, 1.01, 404.0]],
        }
        xt.get_market_data_ex.return_value = {ETF.symbol: frame}
        o = Client([QMT(xt)]).observe(ETF, "qmt")
        self.assertEqual((o.bars[0].close, o.bars[0].volume), (Decimal("3.989"), 101))
        xt.download_history_data.assert_not_called()
        args = xt.get_market_data_ex.call_args.kwargs
        self.assertEqual((args["fill_data"], args["dividend_type"]), (False, "none"))


class TongdaXinTests(unittest.TestCase):
    @staticmethod
    def file(root, q, value):
        path = Path(root) / q.market.lower() / "lday" / (q.prefixed + ".day")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
        return path

    def test_stock_binary_and_truncation(self):
        with tempfile.TemporaryDirectory() as temp:
            raw = struct.pack("<IIIIIfII", 20250618, 300, 310, 290, 309, 400, 101, 0)
            path = self.file(temp, STOCK, raw)
            client = Client([TongdaXin(temp)])
            o = client.observe(STOCK, "tdx")
            self.assertEqual((o.bars[0].close, o.bars[0].volume), (Decimal("3.09"), 101))
            path.write_bytes(raw + b"!")
            self.assertEqual(client.observe(STOCK, "tdx").attempt.status, "invalid")

    def test_etf_file_requires_confirmed_local_units(self):
        with tempfile.TemporaryDirectory() as temp:
            self.file(temp, ETF, struct.pack("<IIIIIfII", 20250618, 3000, 3100, 2900, 3099, 400, 10, 0))
            self.assertEqual(Client([TongdaXin(temp)]).observe(ETF, "tdx").attempt.status, "unsupported")
            client = Client([TongdaXin(temp, etf_price_divisor=1000)])
            self.assertEqual(client.observe(ETF, "tdx").attempt.status, "incomplete")
            self.assertEqual(
                client.observe(ETF, "tdx", require_volume=False).bars[0].close, Decimal("3.099")
            )
            for unit, expected in (("lots", 1000), ("shares", 10)):
                client = Client([TongdaXin(temp, etf_price_divisor=1000, etf_volume_unit=unit)])
                self.assertEqual(client.observe(ETF, "tdx").bars[0].volume, expected)


class HttpTests(unittest.TestCase):
    @mock_http_requests
    def test_collects_response_body_and_redacts_token(self, opener):
        saved = []
        capture = Capture("sample", ETF.symbol, lambda receipt, body: saved.append(body))
        opener.return_value = httpx.Response(200, content=b'{"echo":"example-secret","v":1.03}')
        data = fetch_json("https://example.invalid", {}, capture, secret="example-secret")
        self.assertEqual(data["v"], Decimal("1.03"))
        self.assertEqual(json.loads(saved[0])["echo"], "[redacted]")

    @mock_http_requests
    def test_rate_limited_evidence_and_retry_time(self, opener):
        opener.return_value = httpx.Response(429, headers={"Retry-After": "7"}, content=b"quota")
        capture = Capture("sample", ETF.symbol)
        with self.assertRaises(SourceError) as ctx:
            fetch_json("https://example.invalid", {}, capture)
        self.assertEqual(
            (ctx.exception.status, ctx.exception.retry_after, capture.artifacts[0].size),
            ("rate_limited", 7, 5),
        )

    @mock_http_requests
    def test_non_json_still_has_a_receipt(self, opener):
        opener.return_value = httpx.Response(200, content=b"<html>service unavailable</html>")
        capture = Capture("sample", ETF.symbol)
        with self.assertRaises(SourceError) as ctx:
            fetch_json("https://example.invalid", {}, capture)
        self.assertEqual((ctx.exception.status, len(capture.artifacts)), ("unavailable", 1))
