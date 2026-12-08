"""将独立交易事实和已核验的行情区间合并为回测输入。"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from itertools import groupby
from typing import Literal

from .backtest import SessionFacts, doribt_records
from .bse import bj_trading_symbol, canonical_bj_symbol
from .client import Client, Policy
from .model import Query, number


def _external_row(fact, symbol):
    inactive = fact.status in ("unlisted", "delisted")
    if not fact.source.strip():
        raise ValueError(f"{symbol} {fact.session}: explicit market facts require a source")
    if inactive:
        if (
            any(v is not None for v in (fact.valuation, fact.upper_limit, fact.lower_limit))
            or fact.unrestricted
        ):
            raise ValueError(f"{symbol} {fact.session}: inactive session cannot have prices or limits")
        price = None
    else:
        price = number(fact.valuation)
        if price <= 0:
            raise ValueError(f"{symbol} {fact.session}: suspended valuation must be positive")
        fact.check_limits(price, price)
    return dict(
        session=fact.session.isoformat(),
        symbol=symbol,
        status=fact.status,
        open=price,
        high=price,
        low=price,
        close=price,
        volume=0,
        upper_limit=fact.upper_limit,
        lower_limit=fact.lower_limit,
    )


def _quote_symbol(fact, code_mode):
    if fact.status in ("unlisted", "delisted") or (
        fact.status == "suspended" and fact.valuation is not None
    ):
        return None
    if fact.valuation is not None:
        raise ValueError(f"{fact.symbol} {fact.session}: explicit valuation requires suspended status")
    if code_mode == "canonical":
        return canonical_bj_symbol(fact.symbol)
    return bj_trading_symbol(fact.symbol, fact.session)


def load_daily_window(
    client: Client,
    query: Query,
    facts: Iterable[SessionFacts],
    policy: Policy | None = None,
    *,
    bj_code_mode: Literal["trading", "canonical"] = "trading",
) -> tuple[list[dict[str, object]], str]:
    """按交易时使用的代码取未复权行情。输出沿用请求标识；独立事实行保留来源。"""
    if bj_code_mode not in ("trading", "canonical"):
        raise ValueError("bj_code_mode must be trading or canonical")
    days = query.expected_sessions
    if not days or query.basis != "unadjusted":
        raise ValueError("An independent non-empty calendar and unadjusted prices are required")
    items = sorted(facts, key=lambda f: f.session)
    if tuple(f.session for f in items) != days or any(
        canonical_bj_symbol(f.symbol) != canonical_bj_symbol(query.symbol) for f in items
    ):
        raise ValueError(f"{query.symbol}: trading facts must match the requested security and calendar")
    rows, trace, sources = [], [], set()
    for code, group in groupby(items, key=lambda f: _quote_symbol(f, bj_code_mode)):
        segment = list(group)
        if code is None:
            rows.extend(_external_row(f, query.symbol) for f in segment)
            trace.extend(f.source for f in segment)
            continue
        sessions = tuple(f.session for f in segment)
        part = replace(query, symbol=code, start=sessions[0], end=sessions[-1], expected_sessions=sessions)
        result = client.fetch(part, policy)
        if result.query != part or not result.calendar_verified or not result.selected:
            evidence = [f"{a.source}={a.status} {a.message} missing={a.missing}" for a in result.attempts]
            evidence.extend(f"{d.session} {d.field}" for d in result.differences if d.blocking)
            available = ", ".join(cap.channel for cap in client.capabilities(part))
            raise ValueError(
                f"{code} {part.start}..{part.end}: {result.status}; {' | '.join(evidence)}; "
                f"applicable installed sources: {available}"
            )
        sources.add(result.selected)
        if len(sources) > 1:
            raise ValueError(f"{query.symbol}: select one source covering all dated code segments")
        verified = doribt_records(result, (replace(f, symbol=code) for f in segment))
        rows.extend(row | {"symbol": query.symbol} for row in verified)
        trace.append(f"{code}={result.selected} ({part.start}..{part.end})")
    if query.symbol.endswith(".BJ"):
        trace.append(f"bj_code_mode={bj_code_mode}")
    return rows, ", ".join(dict.fromkeys(trace))
