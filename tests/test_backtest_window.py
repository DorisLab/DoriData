from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from doridata import (
    Bar,
    Client,
    Policy,
    Query,
    SessionFacts,
    bj_trading_symbol,
    canonical_bj_symbol,
    load_daily_window,
)

DAYS = tuple(date(2025, 9, d) for d in (29, 30)) + tuple(date(2025, 10, d) for d in (9, 10, 13))
SYMBOL = "920123.BJ"
Q = Query.daily(SYMBOL, DAYS[0], DAYS[-1], asset="stock", expected_sessions=DAYS)


class Sample:
    name = origin = "sample"
    basis = "unadjusted"

    def __init__(self):
        self.requests = []
        self.sessions = []

    def read(self, query, capture):
        self.requests.append(query.symbol)
        self.sessions.append(query.expected_sessions)
        return [Bar.parse(d, 10, 10, 10, 10, 1201) for d in query.expected_sessions]


@pytest.mark.parametrize(
    "old,new",
    [
        ("833819.BJ", "920819.BJ"),
        ("830799.BJ", "920799.BJ"),
        ("831445.BJ", "920445.BJ"),
        ("430489.BJ", "920489.BJ"),
        ("839167.BJ", "920167.BJ"),
        ("834682.BJ", "920682.BJ"),
    ],
)
def test_pilot_switch_uses_may_for_both_input_codes(old, new):
    for symbol in (old, new):
        assert canonical_bj_symbol(symbol) == new
        assert bj_trading_symbol(symbol, date(2025, 4, 30)) == old
        assert bj_trading_symbol(symbol, date(2025, 5, 5)) == old
        assert bj_trading_symbol(symbol, date(2025, 5, 6)) == new
        assert bj_trading_symbol(symbol, date(2025, 9, 30)) == new
        assert bj_trading_symbol(symbol, date(2025, 10, 9)) == new


@pytest.mark.parametrize(
    "old,new,split",
    [("830799.BJ", "920799.BJ", 1), ("837023.BJ", "920123.BJ", 3)],
)
def test_daily_window_splits_once_on_the_security_switch_date(old, new, split):
    days = (date(2025, 4, 30), date(2025, 5, 6), date(2025, 9, 30), date(2025, 10, 9))
    query = Query.daily(new, days[0], days[-1], asset="stock", expected_sessions=days)
    facts = [SessionFacts(old, d, Decimal(13), Decimal(7), "trading") for d in days]
    provider = Sample()
    client = Client([provider])
    policy = Policy(sources=("sample",))
    rows, trace = load_daily_window(client, query, facts, policy)
    assert provider.requests == [old, new]
    assert provider.sessions == [days[:split], days[split:]]
    assert [row["symbol"] for row in rows] == [new] * len(days)
    assert f"{new}=sample ({days[split]}..{days[-1]})" in trace

    provider = Sample()
    rows, _ = load_daily_window(Client([provider]), query, facts, policy, bj_code_mode="canonical")
    assert provider.requests == [new]
    assert provider.sessions == [days]
    assert [row["symbol"] for row in rows] == [new] * len(days)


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
