"""Free, reproducible 510300 ex-dividend sample. Install doridata[baostock] and doribt==0.6.2."""

import argparse
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from doribt import CorporateAction, Instrument, MarketData, china_rules

from doridata import Client, Policy, Query, RunArchive, SessionFacts, doribt_records

SYMBOL = "510300.SH"
SESSIONS = tuple(date(2025, 6, d) for d in (17, 18, 19, 20))
ANNOUNCEMENT = (
    "https://www.sse.com.cn/disclosure/fund/announcement/c/new/2025-06-11/510300_20250611_ZAU4.pdf"
)


def main(directory: Path) -> None:
    archive = RunArchive(directory)
    policy = Policy(sources=("baostock",), references=("tencent",))
    query = Query.daily(SYMBOL, SESSIONS[0], SESSIONS[-1], asset="etf", expected_sessions=SESSIONS)
    prices, run_id = archive.record(Client(), query, policy, policy_id="example/free-etf-v1")
    prior = date(2025, 6, 16)
    previous, prior_id = archive.record(
        Client(),
        Query.daily(SYMBOL, prior, prior, asset="etf", expected_sessions=(prior,)),
        policy,
        policy_id="example/free-etf-v1",
    )
    if not prices.calendar_verified or not previous.calendar_verified:
        raise RuntimeError(
            [(a.source, a.status, a.missing) for r in (prices, previous) for a in r.attempts]
        )
    prices = archive.replay(run_id, reparse=True)
    previous_close = archive.replay(prior_id, reparse=True).bars[0].close
    payout = Decimal("0.088")
    ex_date = date(2025, 6, 18)
    facts = []
    for bar in prices.bars:
        # Historical rules for this ETF and these four dates. Use the ex-dividend reference on June 18.
        base = previous_close - (payout if bar.session == ex_date else 0)
        limits = [
            (base * Decimal(multiplier)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
            for multiplier in ("1.10", "0.90")
        ]
        facts.append(SessionFacts(SYMBOL, bar.session, *limits))
        previous_close = bar.close
    action = CorporateAction(
        action_id="510300-20250618",
        symbol=SYMBOL,
        kind="distribution",
        announced="2025-06-11",
        record_date="2025-06-17",
        ex_date=ex_date,
        pay_date="2025-06-27",
        cash_per_share=payout,
        source=ANNOUNCEMENT,
    )
    market = MarketData.from_records(
        doribt_records(prices, facts),
        calendar=SESSIONS,
        instruments=[Instrument(symbol=SYMBOL, kind="etf")],
        rules=china_rules({SYMBOL: "sse_equity_etf"}, start=SESSIONS[0], end=SESSIONS[-1]),
        source=f"{prices.selected}/{run_id}",
        actions=[action],
    )
    print("source", prices.selected, "run", run_id, "previous", prior_id)
    print("raw close (CNY)", market.prices("close").ravel().tolist())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path, help="Directory for your local source evidence")
    main(parser.parse_args().archive)
