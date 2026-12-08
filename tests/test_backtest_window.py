from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from doridata import Bar, Client, Policy, Query, SessionFacts, canonical_bj_symbol, load_daily_window

DAYS = tuple(date(2025, 9, d) for d in (29, 30)) + tuple(date(2025, 10, d) for d in (9, 10, 13))
SYMBOL = "920123.BJ"
Q = Query.daily(SYMBOL, DAYS[0], DAYS[-1], asset="stock", expected_sessions=DAYS)


class Sample:
    name = origin = "sample"
    basis = "unadjusted"

    def __init__(self):
        self.requests = []

    def read(self, query, capture):
        self.requests.append(query.symbol)
        return [Bar.parse(d, 10, 10, 10, 10, 1201) for d in query.expected_sessions]


def test_official_mapping_and_offline_suspension():
    provider = Sample()
    client = Client([provider])
    facts = [SessionFacts(SYMBOL, d, Decimal(13), Decimal(7), "trading") for d in DAYS]
    facts[0] = SessionFacts(SYMBOL, DAYS[0], None, None, "unlisted", source="demo listing")
    facts[2] = replace(facts[2], status="suspended", valuation=Decimal(10), source="demo notice")
    rows, trace = load_daily_window(client, Q, facts, Policy(sources=("sample",)))
    assert canonical_bj_symbol("837023.BJ") == SYMBOL
    assert provider.requests == ["837023.BJ", SYMBOL]
    assert [r["volume"] for r in rows] == [0, 1201, 0, 1201, 1201]
    assert {r["symbol"] for r in rows} == {SYMBOL}
    assert rows[0]["close"] is None and rows[2]["close"] == 10
    assert "demo notice" in trace and "837023.BJ=sample" in trace


def test_unknown_calendar_or_unsourced_valuation_cannot_fill_holes():
    client = Client([Sample()])
    facts = [SessionFacts(SYMBOL, d, None, None, "unlisted", source="listing") for d in DAYS]
    with pytest.raises(ValueError, match="calendar"):
        load_daily_window(client, Q, facts[:-1])
    facts[0] = replace(facts[0], source="")
    with pytest.raises(ValueError, match="source"):
        load_daily_window(client, Q, facts)


def test_canonical_archive_reads_one_verified_window_with_original_output_identity():
    provider = Sample()
    old = "837023.BJ"
    facts = [SessionFacts(SYMBOL, d, Decimal(13), Decimal(7), "trading") for d in DAYS]
    rows, trace = load_daily_window(
        Client([provider]), replace(Q, symbol=old), facts, Policy(sources=("sample",)), bj_code_mode="canonical"
    )
    assert provider.requests == [SYMBOL]
    assert [row["symbol"] for row in rows] == [old] * len(DAYS)
    assert "bj_code_mode=canonical" in trace and SYMBOL in trace
    with pytest.raises(ValueError, match="bj_code_mode"):
        load_daily_window(Client([provider]), Q, facts, bj_code_mode="unknown")
