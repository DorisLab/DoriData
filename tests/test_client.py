import hashlib
import unittest
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

from doridata import Bar, Client, EvidenceError, Policy, Query, SourceError

D1, D2 = date(2025, 6, 17), date(2025, 6, 18)
QUERY = Query.daily("510300.sh", D1, D2, asset="etf", expected_sessions=(D2, D1))


def bar(d, close="3.987", volume=101):
    return Bar.parse(d, "4.0", "4.12", "3.8", close, volume, amount="410")


class SampleSource:
    basis = "unadjusted"

    def __init__(self, name, rows=(), *, origin=None, error=None):
        self.name = name
        self.origin = origin or name
        self.rows = rows
        self.error = error
        self.calls = 0

    def read(self, query, capture):
        self.calls += 1
        capture.keep("sample", self.name.encode())
        if self.error:
            raise self.error
        return self.rows


class SelectionTests(unittest.TestCase):
    def test_fallback_returns_one_complete_window(self):
        short = SampleSource("short", (bar(D1, "4.01"),))
        complete = SampleSource("complete", (bar(D2), bar(D1)))
        result = Client([short, complete]).fetch(QUERY, Policy(("short", "complete")))
        self.assertEqual(
            (result.status, result.selected, result.calendar_verified), ("ok", "complete", True)
        )
        self.assertEqual(result.bars, (bar(D1), bar(D2)))
        self.assertEqual(result.attempts[0].missing, (D2,))

    def test_empty_and_partial_windows_cannot_be_spliced(self):
        client = Client([SampleSource("a", (bar(D1),)), SampleSource("b", (bar(D2),))])
        result = client.fetch(QUERY, Policy(("a", "b")))
        self.assertEqual((result.status, result.selected, result.bars), ("no_candidate", None, ()))
        self.assertEqual([a.status for a in result.attempts], ["incomplete", "incomplete"])

    def test_optional_calendar_and_explicit_closed_range(self):
        p = SampleSource("a", (bar(D2),))
        client = Client([p])
        no_calendar = client.fetch(replace(QUERY, expected_sessions=None), Policy(("a",)))
        self.assertFalse(no_calendar.calendar_verified)
        self.assertEqual(no_calendar.status, "ok")
        closed = client.fetch(replace(QUERY, expected_sessions=()), Policy(("a",)))
        self.assertEqual((closed.status, closed.attempts, p.calls), ("no_sessions", (), 1))

    def test_duplicate_and_outside_dates_stop_selection(self):
        for rows in ((bar(D1), bar(D1)), (bar(date(2025, 6, 5)),)):
            with self.subTest(rows=rows):
                spare = SampleSource("spare", (bar(D1), bar(D2)))
                result = Client([SampleSource("bad", rows), spare]).fetch(QUERY, Policy(("bad", "spare")))
                self.assertEqual((result.status, spare.calls), ("invalid", 0))
        extra = Client([SampleSource("a", (bar(D1), bar(D2)))]).observe(
            replace(QUERY, expected_sessions=(D2,)), "a"
        )
        self.assertEqual(extra.attempt.extra, (D1,))

    def test_independent_observation_and_volume_policy(self):
        a = SampleSource("a", (bar(D1), bar(D2)))
        b = SampleSource("b", (bar(D1, "3.9870002", 100), bar(D2)))
        client = Client([a, b])
        for threshold, expected in ((None, "ok"), (1, "ok"), (0, "conflict")):
            result = client.fetch(QUERY, Policy(("a",), ("b",), volume_tolerance=threshold))
            self.assertEqual(result.status, expected)
            self.assertEqual(
                [(d.field, d.blocking) for d in result.differences],
                [("close", False), ("volume", threshold == 0)],
            )

    def test_price_conflict_cannot_be_hidden_by_fallback(self):
        a = SampleSource("a", (bar(D1), bar(D2)))
        b = SampleSource("b", (bar(D1), bar(D2, "4.01")))
        spare = SampleSource("spare", b.rows)
        result = Client([a, b, spare]).fetch(QUERY, Policy(("a", "spare"), ("b",)))
        self.assertEqual((result.status, result.bars, spare.calls), ("conflict", (), 0))
        self.assertEqual(result.differences[0].session, D2)

    def test_same_upstream_does_not_confirm(self):
        a = SampleSource("sina", (bar(D1), bar(D2)))
        alias = SampleSource("akshare", a.rows, origin="sina")
        client = Client([a, alias])
        result = client.fetch(QUERY, Policy(("sina",), ("akshare",)))
        self.assertEqual(
            (result.status, result.attempts[-1].status, alias.calls), ("unconfirmed", "shared_origin", 0)
        )

    def test_backup_can_be_verified_by_a_previously_selected_source(self):
        a = SampleSource("a", (bar(D1), bar(D2)))
        b = SampleSource("b", a.rows)
        result = Client([a, b]).fetch(QUERY, Policy(("a", "b"), ("a",)))
        self.assertEqual((result.selected, a.calls, b.calls), ("b", 1, 1))
        self.assertTrue(result.attempts[-1].reused)

    def test_reference_windows_must_match_without_calendar(self):
        a = SampleSource("a", (bar(D1), bar(D2)))
        b = SampleSource("b", (bar(D2),))
        result = Client([a, b]).fetch(replace(QUERY, expected_sessions=None), Policy(("a",), ("b",)))
        self.assertEqual(
            (result.status, result.attempts[-1].status, result.attempts[-1].missing),
            ("unconfirmed", "window_mismatch", (D1,)),
        )

    def test_basis_and_unavailable_channel_are_observable(self):
        a = SampleSource("a", error=SourceError("rate_limited", "quota", retry_after=34))
        b = SampleSource("b", (bar(D1), bar(D2)))
        b.basis = "yahoo_native"
        result = Client([a, b]).fetch(QUERY, Policy(("a", "b")))
        self.assertEqual([a.status for a in result.attempts], ["rate_limited", "unsupported"])
        self.assertEqual(result.attempts[0].retry_after, 34)
        self.assertEqual(b.calls, 0)

    def test_missing_volume_and_sink_failure(self):
        a = SampleSource("a", (bar(D1, volume=None), bar(D2)))
        stored = []
        client = Client([a], evidence=lambda receipt, raw: stored.append((receipt, raw)))
        result = client.fetch(QUERY, Policy(("a",), require_volume=False))
        self.assertEqual(result.status, "ok")
        receipt, raw = stored[0]
        self.assertEqual((receipt.size, receipt.sha256), (len(raw), hashlib.sha256(raw).hexdigest()))
        self.assertIsNotNone(receipt.observed_at.tzinfo)
        self.assertEqual(client.observe(QUERY, "a").attempt.status, "incomplete")

        def fail(receipt, raw):
            raise OSError("disk full")

        with self.assertRaises(EvidenceError):
            Client([a], evidence=fail).fetch(QUERY, Policy(("a",)))

    def test_provider_exception_text_is_private(self):
        o = Client([SampleSource("a", error=RuntimeError("sensitive SDK URL"))]).observe(QUERY, "a")
        self.assertEqual(o.attempt.status, "unavailable")
        self.assertNotIn("sensitive", o.attempt.message)

    def test_unknown_or_duplicate_channels_rejected(self):
        with self.assertRaises(ValueError):
            Client([SampleSource("a"), SampleSource("a")])
        with self.assertRaises(ValueError):
            Client([]).fetch(QUERY, Policy(("unknown",)))
        with self.assertRaises(ValueError):
            Policy(("a", "a"))


class ContractTests(unittest.TestCase):
    def test_domestic_indices_keep_their_registered_market(self):
        for symbol in (
            "000001.SH",
            "399006.SZ",
            "899050.BJ",
            "000985.CSI",
            "970070.SZ",
            "980017.SZ",
            "H11059.CSI",
        ):
            query = Query.daily(symbol, D1, D2, asset="index")
            self.assertEqual(
                (query.region, query.market, query.code), ("cn", symbol.split(".")[1], symbol.split(".")[0])
            )
        for symbol, asset in (
            ("000985.CSI", "stock"),
            ("399006.SZ", "etf"),
            ("000985.CN", "index"),
            ("DJI.SH", "index"),
            ("600519.SH", "index"),
        ):
            with self.assertRaises(ValueError):
                Query.daily(symbol, D1, D2, asset=asset)

    def test_instrument_and_session_identity(self):
        self.assertEqual(
            (QUERY.symbol, QUERY.prefixed, QUERY.expected_sessions), ("510300.SH", "sh510300", (D1, D2))
        )
        for symbol, asset in (
            ("600519", "stock"),
            ("000001.SH", "stock"),
            ("510300.SH", "stock"),
            ("688001.SH", "etf"),
        ):
            with self.subTest(symbol=symbol), self.assertRaises(ValueError):
                Query.daily(symbol, D1, D2, asset=asset)
        for sessions in ((D1, D1), (datetime(2025, 6, 18),), ("2025-06-30",)):
            with self.subTest(sessions=sessions), self.assertRaises(ValueError):
                Query.daily("600519.SH", D1, D2, asset="stock", expected_sessions=sessions)

    def test_provider_cannot_construct_invalid_bars_directly(self):
        for change in (
            {"close": "9"},
            {"open": "NaN"},
            {"low": "0"},
            {"volume": "0.01"},
            {"amount": "-1"},
            {"session": "20250617"},
            {"state": "unknown-state"},
        ):
            with self.subTest(change=change), self.assertRaises(SourceError):
                replace(bar(D1), **change)
        self.assertEqual(Bar.parse("20250617", 1, 2, 1, 2, "2.01", volume_scale=100).volume, 201)
        self.assertIsInstance(bar(D1).close, Decimal)
