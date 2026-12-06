import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx
from http_fixture import mock_http_requests

from doridata import (
    Budget,
    Client,
    EvidenceError,
    FallbackState,
    Policy,
    Query,
    RateLimiter,
    RunArchive,
    SessionFacts,
    SourceError,
    Tushare,
    TushareAccount,
    capabilities,
    doribt_records,
)

DAY = date(2025, 6, 18)
Q = Query.daily("510300.SH", DAY, DAY, asset="etf", expected_sessions=(DAY,))


def reply(data):
    return httpx.Response(200, json=data)


def sina(close="3.904"):
    return [
        {"day": str(DAY), "open": "3.903", "high": "3.91", "low": "3.882", "close": close, "volume": "100"}
    ]


def tencent(close="3.904"):
    return {"code": 0, "data": {"sh510300": {"day": [[str(DAY), "3.903", close, "3.91", "3.882", "1"]]}}}


class ArchiveTests(unittest.TestCase):
    @mock_http_requests
    def test_shared_upstream_decision_replays_with_original_timestamps(self, http):
        http.return_value = reply(sina())
        result, run = self.store.record(Client(), Q, Policy(("sina",), ("akshare",)))
        self.assertEqual(result.status, "unconfirmed")
        self.assertEqual(result.attempts[-1].status, "shared_origin")
        self.assertEqual(self.store.replay(run, reparse=True), result)
        self.assertEqual(http.call_count, 1)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = RunArchive(self.root)

    @mock_http_requests
    def test_primary_gap_rate_limited_backup_next_selected_offline(self, http):
        body = {
            "fields": ["ts_code", "trade_date", "open", "high", "low", "close", "vol", "amount"],
            "items": [["510300.SH", "20250618", "3.903", "3.91", "3.882", "3.904", "1", "0.4"]],
        }
        error = httpx.Response(429, headers={"Retry-After": "90"}, content=b"slow down")
        http.side_effect = [reply([]), error, reply({"code": 0, "data": body})]
        client = Client()
        client.providers["tushare"] = Tushare(TushareAccount("private-secret", 5000), limiter=RateLimiter())
        policy = Policy(("sina", "tencent", "tushare"), unavailable_only=("tushare",))
        observed, run = self.store.record(client, Q, policy, policy_id="test/1")
        self.assertEqual(
            (observed.selected, [a.status for a in observed.attempts]),
            ("tushare", ["incomplete", "rate_limited", "ok"]),
        )
        self.assertIsNotNone(observed.attempts[1].next_attempt_at)
        self.assertEqual(observed.attempts[0].missing, (DAY,))
        http.side_effect = AssertionError("network in replay")
        replay = self.store.replay(run, reparse=True)
        self.assertEqual(replay, observed)
        self.assertEqual(http.call_count, 3)
        self.assertTrue(
            all(b"private-secret" not in f.read_bytes() for f in self.root.rglob("*") if f.is_file())
        )

    @mock_http_requests
    def test_conflict_revision_and_corruption(self, http):
        policy = Policy(("sina",), ("tencent",))
        http.side_effect = [reply(sina("3.900")), reply(tencent()), reply(sina()), reply(tencent())]
        first, a = self.store.record(Client(), Q, policy)
        second, b = self.store.record(Client(), Q, policy)
        self.assertNotEqual(a, b)
        self.assertEqual([r.status for r in (first, second)], ["conflict", "ok"])
        self.assertEqual(
            [(d.field, d.candidate_value, d.reference_value) for d in first.differences],
            [("close", Decimal("3.900"), Decimal("3.904"))],
        )
        self.assertEqual(self.store.replay(a, reparse=True).differences, first.differences)
        self.assertEqual(self.store.replay(b, reparse=True).bars, second.bars)
        self.assertEqual(len(list((self.root / "objects").glob("*/*"))), 3)
        receipt = second.attempts[0].artifacts[0]
        (self.root / "objects" / receipt.sha256[:2] / receipt.sha256).write_bytes(b"corrupt")
        with self.assertRaises(EvidenceError):
            self.store.replay(b)

    @mock_http_requests
    def test_doribt_price_and_rule_boundaries(self, http):
        http.return_value = reply(sina())
        result, _ = self.store.record(Client(), Q, Policy(("sina",)))
        fact = SessionFacts(Q.symbol, DAY, Decimal("4.291"), Decimal("3.511"), "trading")
        self.assertEqual(doribt_records(result, [fact])[0]["volume"], 100)
        for invalid in (
            [],
            [fact, fact],
            [SessionFacts("159915.SZ", DAY, None, None, unrestricted=True)],
            [SessionFacts(Q.symbol, DAY, None, None, "trading")],
            [SessionFacts(Q.symbol, DAY, Decimal("3.91"), Decimal("3.89"), "trading")],
            [SessionFacts(Q.symbol, DAY, None, None, unrestricted=True)],
        ):
            with self.subTest(facts=invalid), self.assertRaises(ValueError):
                doribt_records(result, invalid)

    def test_capabilities_entitlements_and_cooldown(self):
        self.assertEqual(len([c for c in capabilities() if "US" not in c.markets]), 19)
        self.assertEqual(
            [(c.asset, c.basis) for c in capabilities() if c.channel == "fuyao"],
            [("stock", "unadjusted")],
        )
        self.assertEqual(
            [(c.channel, c.asset) for c in capabilities() if "US" in c.markets], [("nasdaq", "etf")]
        )
        channels = {c.channel: c for c in capabilities(Q)}
        self.assertEqual(channels["sina"].upstream, channels["akshare"].upstream)
        self.assertNotIn("yahoo", channels)
        account = TushareAccount("test", 0, endpoints=frozenset({"daily"}), budgets={"daily": Budget(1)})
        self.assertEqual(account.budget("daily"), Budget(1))
        with self.assertRaises(SourceError):
            account.budget("fund_daily")
        with self.assertRaises(SourceError):
            TushareAccount("test", 5000, expires_on=date(2000, 1, 1)).budget("daily")
        limiter = RateLimiter()
        with patch("doridata.quota.time.monotonic", return_value=12.0):
            limiter.cooldown("a", "daily", 85)
            with self.assertRaises(SourceError) as blocked:
                limiter.acquire("a", {"daily": Budget(100)})
            self.assertEqual(blocked.exception.retry_after, 85)
            limiter.acquire("b", {"daily": Budget(100)})
            limiter.acquire("a", {"fund_daily": Budget(100)})
        with patch("doridata.quota.time.monotonic", return_value=98.0):
            limiter.acquire("a", {"daily": Budget(100)})

    def test_restricted_fallback_needs_primary_failure_and_no_conflict(self):
        state = FallbackState()
        self.assertFalse(state.permits_backup)
        state.observe("incomplete", primary=True)
        self.assertTrue(state.permits_backup)
        state.observe("conflict", primary=False)
        self.assertFalse(state.permits_backup)
        state.observe("unavailable", primary=True)
        self.assertFalse(state.permits_backup)
        self.assertFalse(FallbackState(primary_quarantined=True, primary_unavailable=True).permits_backup)
