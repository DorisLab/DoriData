import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

import httpx
from http_fixture import mock_http_requests

from doridata import Budget, Client, Query, RateLimiter, SourceError, Tushare, TushareAccount

STOCK = Query.daily("600519.SH", "2025-06-18", "2025-06-18", asset="stock")
ETF = Query.daily("510300.SH", "2025-06-18", "2025-06-18", asset="etf")


def api_response(http_request):
    request = json.loads(http_request.content)
    fields = request["fields"].split(",")
    return httpx.Response(200, json={
        "code": 0,
        "data": {
            "fields": fields,
            "items": [[request["params"]["ts_code"], "20250618", 3, 4, 3, 4, "2.01", "0.81234"]],
        },
    })


class TushareTests(unittest.TestCase):
    def test_points_and_custom_quota(self):
        for points, rpm, daily in ((120, 50, 8000), (2000, 200, 100000), (5000, 500, None)):
            self.assertEqual(TushareAccount("unit-test", points).budget("daily"), Budget(rpm, daily))
        higher = TushareAccount("unit-test", 8000, {"fund_daily": Budget(650)}, Budget(700))
        self.assertEqual(higher.budget("fund_daily"), Budget(650))
        self.assertNotIn("unit-test", repr(higher))

    @mock_http_requests
    def test_routes_stock_and_etf_converts_units(self, fetch):
        fetch.side_effect = api_response
        client = Client([Tushare(TushareAccount("unit-test", 5000), limiter=RateLimiter())])
        for q, endpoint in ((STOCK, "daily"), (ETF, "fund_daily")):
            obs = client.observe(q, "tushare")
            self.assertEqual(obs.attempt.status, "ok")
            self.assertEqual((obs.bars[0].volume, obs.bars[0].amount), (201, Decimal("812.34")))
            self.assertEqual(json.loads(fetch.call_args.args[0].content)["api_name"], endpoint)

    @mock_http_requests
    def test_insufficient_points_never_send_token(self, fetch):
        for account, q in ((TushareAccount("", 5000), STOCK), (TushareAccount("unit-test", 2000), ETF)):
            obs = Client([Tushare(account)]).observe(q, "tushare")
            self.assertEqual(obs.attempt.status, "not_entitled")
        fetch.assert_not_called()

    @mock_http_requests
    def test_server_declines_remain_visible(self, fetch):
        client = Client([Tushare(TushareAccount("sentinel", 5000), limiter=RateLimiter())])
        for message, status in (
            ("每分钟最多1次", "rate_limited"),
            ("token 没有权限 sentinel", "not_entitled"),
            ("系统维护", "unavailable"),
        ):
            fetch.return_value = httpx.Response(200, json={"code": -1, "msg": message})
            attempt = client.observe(ETF, "tushare").attempt
            self.assertEqual(attempt.status, status)
            self.assertNotIn("sentinel", attempt.message)

    @mock_http_requests
    def test_one_account_budget_is_shared_across_endpoints_and_clients(self, fetch):
        fetch.side_effect = api_response
        limiter = RateLimiter()
        account = TushareAccount("unit-test", 5000, account_budget=Budget(1))
        a, b = (Client([Tushare(account, limiter=limiter)]) for _ in range(2))
        self.assertEqual(a.observe(STOCK, "tushare").attempt.status, "ok")
        obs = b.observe(ETF, "tushare")
        self.assertEqual((obs.attempt.status, fetch.call_count), ("rate_limited", 1))
        self.assertGreater(obs.attempt.retry_after, 0)


class LimiterTests(unittest.TestCase):
    def test_simultaneous_requests_do_not_double_spend(self):
        limiter = RateLimiter()
        gate = threading.Barrier(8)

        def request(_):
            gate.wait(timeout=2)
            try:
                limiter.acquire("account", {"daily": Budget(3)})
                return "ok"
            except SourceError as exc:
                return exc.status

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(request, range(8)))
        self.assertEqual((outcomes.count("ok"), outcomes.count("rate_limited")), (3, 5))
        limiter.acquire("other-account", {"daily": Budget(3)})

    @patch("doridata.quota.time.monotonic")
    def test_minute_budget_rolls_at_sixty_seconds(self, clock):
        clock.return_value = 100
        limiter = RateLimiter()
        limiter.acquire("a", {"daily": Budget(1)})
        clock.return_value = 159.5
        with self.assertRaises(SourceError) as ctx:
            limiter.acquire("a", {"daily": Budget(1)})
        self.assertEqual(ctx.exception.retry_after, 0.5)
        clock.return_value = 160
        limiter.acquire("a", {"daily": Budget(1)})

    @patch("doridata.quota.datetime", wraps=datetime)
    def test_per_day_budget_uses_china_midnight(self, clock):
        zone = timezone(timedelta(hours=8))
        clock.min = datetime.min
        clock.now.return_value = datetime(2025, 6, 17, 23, 59, 50, tzinfo=zone)
        limiter = RateLimiter()
        limiter.acquire("a", {"daily": Budget(10, 1)})
        with self.assertRaises(SourceError) as ctx:
            limiter.acquire("a", {"daily": Budget(10, 1)})
        self.assertEqual(ctx.exception.retry_after, 10)
        clock.now.return_value = datetime(2025, 6, 18, 0, 0, 1, tzinfo=zone)
        limiter.acquire("a", {"daily": Budget(10, 1)})

    def test_limits_must_be_positive_and_wait_bounded(self):
        for value in (0, -1, 1.5):
            with self.assertRaises(ValueError):
                Budget(value)
        with self.assertRaises(ValueError):
            RateLimiter().acquire("a", {"daily": Budget(1)}, float("inf"))
