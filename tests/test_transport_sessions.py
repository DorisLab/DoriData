import gzip
import unittest
from decimal import Decimal

import anyio
import httpx

from doridata import Budget, Capture, SourceError, Tushare, TushareAccount
from doridata.transport.http import ERROR_LIMIT, HttpTransport, Request


class Stream(httpx.SyncByteStream, httpx.AsyncByteStream):
    def __init__(self, body):
        self.body = body

    def __iter__(self):
        yield self.body

    async def __aiter__(self):
        yield self.body


class TransportTests(unittest.TestCase):
    def test_compressed_original_and_parsed_bytes_identical_between_sync_async_and_replay(self):
        body = b'{"value":0.1000000000000000000001}'
        encoded = gzip.compress(body)

        def handler(req):
            return httpx.Response(200, headers={"content-encoding": "gzip"}, stream=Stream(encoded))

        mock = httpx.MockTransport(handler)
        t = HttpTransport(transport=mock, async_transport=mock)

        def capture():
            saved = []
            return Capture(
                "custom", "600519.SH", lambda receipt, raw: saved.append((receipt, raw)), http=t
            ), saved

        a, sa = capture()
        b, sb = capture()
        req = Request("https://fixture.example/quote")
        self.assertEqual(t.fetch(req, a), anyio.run(t.afetch, req, b))
        self.assertEqual([(r.kind, raw) for r, raw in sa], [(r.kind, raw) for r, raw in sb])
        self.assertEqual([raw for _, raw in sa], [encoded, body])
        offline = Capture("custom", "600519.SH", inputs=sa)
        self.assertEqual(t.fetch(req, offline)["value"], Decimal("0.1000000000000000000001"))
        offline.finish()

    def test_charge_each_physical_retry_and_redact_even_truncated_credentials(self):
        calls = []
        token = "synthetic-token-for-test"

        def handle(req):
            calls.append(req)
            return httpx.Response(503, content=b"!" * (ERROR_LIMIT - 10) + token.encode())

        t = HttpTransport(transport=httpx.MockTransport(handle))
        account = TushareAccount(token, points=2000, account_budget=Budget(1))
        from doridata import RateLimiter

        ts = Tushare(account, limiter=RateLimiter())
        saved = []
        cap = Capture("tushare", "600519.SH", lambda _, body: saved.append(body), http=t)
        with self.assertRaises(SourceError) as exc:
            ts.query("daily", ("close",), {}, cap)
        self.assertEqual(exc.exception.status, "rate_limited")
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(cap.requests), 1)
        self.assertNotIn(token[:10].encode(), saved[0])
        self.assertNotIn(token, repr(cap.requests))

    def test_post_without_explicit_idempotence_is_never_retried(self):
        received = []

        def handle(req):
            received.append(1)
            return httpx.Response(503, content=b"busy")

        t = HttpTransport(transport=httpx.MockTransport(handle))
        with self.assertRaises(SourceError):
            t.fetch(Request("https://fixture.example/write", post=b"data"), Capture("x", "s"))
        self.assertEqual(received, [1])
