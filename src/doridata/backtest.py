"""Export DoriBT records from selected prices and separately supplied market rules."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from .client import Result
from .model import number


@dataclass(frozen=True)
class SessionFacts:
    symbol: str
    session: date
    upper_limit: Decimal | None
    lower_limit: Decimal | None
    status: Literal["trading", "suspended"] | None = None
    unrestricted: bool = False


def doribt_records(result: Result, facts: Iterable[SessionFacts]) -> list[dict[str, object]]:
    """Combine one verified raw-price window with explicitly keyed historical limits and trading status."""
    if not result.calendar_verified or result.query.basis != "unadjusted":
        raise ValueError("DoriBT requires accepted unadjusted bars and explicit sessions")
    rules = {}
    for fact in facts:
        if fact.symbol != result.query.symbol or fact.session in rules:
            raise ValueError("Mismatched symbol or duplicate trading facts")
        if fact.status not in (None, "trading", "suspended"):
            raise ValueError("Unknown trading state")
        if fact.upper_limit is None or fact.lower_limit is None:
            if not (fact.unrestricted and fact.upper_limit is None and fact.lower_limit is None):
                raise ValueError("Supply both price limits, or explicitly confirm an unrestricted session")
        elif fact.unrestricted or not 0 < number(fact.lower_limit) <= number(fact.upper_limit):
            raise ValueError("Invalid price limits")
        rules[fact.session] = fact
    if set(rules) != {b.session for b in result.bars}:
        raise ValueError("Historical trading facts must cover the same sessions as the selected prices")
    rows = []
    for bar in result.bars:
        fact = rules[bar.session]
        state = fact.status or bar.state
        if state == "unknown" or (bar.state != "unknown" and state != bar.state):
            raise ValueError(f"{bar.session}: missing or contradictory trading state")
        if bar.volume is None or (state == "suspended" and bar.volume != 0):
            raise ValueError(f"{bar.session}: missing volume or turnover during suspension")
        if fact.upper_limit is not None and not (
            number(fact.lower_limit) <= bar.low <= bar.high <= number(fact.upper_limit)
        ):
            raise ValueError(f"{bar.session}: prices exceed the supplied historical limits")
        rows.append(
            {
                "session": bar.session.isoformat(),
                "symbol": fact.symbol,
                "status": state,
                "open": bar.open,
                "high": bar.high,
                "low": bar.low,
                "close": bar.close,
                "volume": bar.volume,
                "upper_limit": fact.upper_limit,
                "lower_limit": fact.lower_limit,
            }
        )
    return rows
