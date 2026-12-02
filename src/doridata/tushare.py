"""Tushare stock and ETF daily endpoints with account-specific admission and quotas."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime

from .model import Bar, Basis, Query, SourceError
from .quota import CHINA, PROCESS_LIMITER, Budget, RateLimiter
from .source import Capture, fetch_json, windows


@dataclass(frozen=True)
class TushareAccount:
    token: str = field(repr=False)
    points: int = 120
    budgets: dict[str, Budget] = field(default_factory=dict)
    account_budget: Budget | None = None
    endpoints: frozenset[str] | None = None
    expires_on: date | None = None

    def __post_init__(self) -> None:
        if type(self.points) is not int or self.points < 0:
            raise ValueError("Tushare points must be a nonnegative integer")

    @property
    def tier_budget(self) -> Budget:
        if self.points >= 5000:
            return Budget(500)
        if self.points >= 2000:
            return Budget(200, 100000)
        return Budget(50, 8000)

    def budget(self, endpoint: str) -> Budget:
        if not self.token:
            raise SourceError("not_entitled", "Configure your own Tushare token")
        if self.expires_on is not None and datetime.now(CHINA).date() > self.expires_on:
            raise SourceError("not_entitled", "Configured Tushare entitlement has expired")
        if self.endpoints is not None and endpoint not in self.endpoints:
            raise SourceError("not_entitled", f"{endpoint} is outside the configured entitlement")
        minimum = 5000 if endpoint == "fund_daily" else 120
        if self.endpoints is None and self.points < minimum:
            raise SourceError("not_entitled", f"{endpoint} requires {minimum} declared points")
        return self.budgets.get(endpoint, self.tier_budget)


def parse_tushare_daily(symbol: str, row: Mapping[str, object]) -> Bar:
    """Decode one original daily or fund_daily record, in shares/units and CNY."""
    if row["ts_code"] != symbol:
        raise SourceError("invalid", "Tushare instrument identity mismatch")
    return Bar.parse(
        row["trade_date"],
        row["open"],
        row["high"],
        row["low"],
        row["close"],
        row["vol"],
        volume_scale=100,
        amount=row["amount"],
        amount_scale=1000,
    )


class Tushare:
    name, origin = "tushare", "tushare"
    basis: Basis = "unadjusted"

    def __init__(
        self,
        account: TushareAccount | None = None,
        *,
        limiter: RateLimiter = PROCESS_LIMITER,
        max_wait: float = 0,
    ):
        self.account = account
        self.limiter = limiter
        self.max_wait = max_wait

    def read(self, query: Query, capture: Capture) -> list[Bar]:
        account = self.account
        if account is None and not capture.replaying:
            try:
                account = TushareAccount(
                    os.environ.get("TUSHARE_TOKEN", ""), int(os.environ.get("TUSHARE_POINTS", "120"))
                )
            except ValueError:
                raise SourceError("not_entitled", "Invalid TUSHARE_POINTS setting") from None
        endpoint = "fund_daily" if query.asset == "etf" else "daily"
        limits = (
            {}
            if capture.replaying
            else {
                endpoint: account.budget(endpoint),
                "account": account.account_budget or Budget(account.tier_budget.per_minute),
            }
        )
        token = "" if capture.replaying else account.token
        identity = hashlib.sha256(token.encode()).hexdigest()
        fields = ("ts_code", "trade_date", "open", "high", "low", "close", "vol", "amount")
        bars: list[Bar] = []
        for start, end in windows(query):
            if not capture.replaying:
                self.limiter.acquire(identity, limits, self.max_wait)
            payload = {
                "api_name": endpoint,
                "token": token,
                "fields": ",".join(fields),
                "params": {
                    "ts_code": query.symbol,
                    "start_date": start.strftime("%Y%m%d"),
                    "end_date": end.strftime("%Y%m%d"),
                },
            }
            try:
                response = fetch_json(
                    "https://api.tushare.pro", {}, capture, post=json.dumps(payload).encode(), secret=token
                )
            except SourceError as exc:
                if exc.status == "rate_limited" and exc.retry_after is not None and not capture.replaying:
                    self.limiter.cooldown(identity, endpoint, exc.retry_after)
                raise
            if response.get("code") != 0:
                msg = str(response.get("msg", ""))
                if any(s in msg for s in ("频率", "每分钟", "每小时", "每天最多", "限流")):
                    raise SourceError("rate_limited", "Tushare reported an interface quota")
                if any(s in msg for s in ("权限", "积分", "token", "授权")):
                    raise SourceError("not_entitled", f"Tushare declined access to {endpoint}")
                raise SourceError("unavailable", "Tushare returned an API error")
            data = response["data"]
            for values in data["items"]:
                row = dict(zip(data["fields"], values, strict=True))
                bars.append(parse_tushare_daily(query.symbol, row))
        return bars
