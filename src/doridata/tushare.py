"""Tushare stock and ETF daily endpoints with account-specific admission and quotas."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field

from .model import Bar, Basis, Query, SourceError
from .quota import PROCESS_LIMITER, Budget, RateLimiter
from .source import Capture, fetch_json, windows


@dataclass(frozen=True)
class TushareAccount:
    token: str = field(repr=False)
    points: int = 120
    budgets: dict[str, Budget] = field(default_factory=dict)
    account_budget: Budget | None = None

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
        minimum = 5000 if endpoint == "fund_daily" else 120
        if self.points < minimum:
            raise SourceError("not_entitled", f"{endpoint} requires {minimum} declared points")
        return self.budgets.get(endpoint, self.tier_budget)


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
        if account is None:
            try:
                account = TushareAccount(
                    os.environ.get("TUSHARE_TOKEN", ""), int(os.environ.get("TUSHARE_POINTS", "120"))
                )
            except ValueError:
                raise SourceError("not_entitled", "Invalid TUSHARE_POINTS setting") from None
        endpoint = "fund_daily" if query.asset == "etf" else "daily"
        limits = {
            endpoint: account.budget(endpoint),
            "account": account.account_budget or Budget(account.tier_budget.per_minute),
        }
        identity = hashlib.sha256(account.token.encode()).hexdigest()
        fields = ("ts_code", "trade_date", "open", "high", "low", "close", "vol", "amount")
        bars: list[Bar] = []
        for start, end in windows(query):
            self.limiter.acquire(identity, limits, self.max_wait)
            payload = {
                "api_name": endpoint,
                "token": account.token,
                "fields": ",".join(fields),
                "params": {
                    "ts_code": query.symbol,
                    "start_date": start.strftime("%Y%m%d"),
                    "end_date": end.strftime("%Y%m%d"),
                },
            }
            response = fetch_json(
                "https://api.tushare.pro",
                {},
                capture,
                post=json.dumps(payload).encode(),
                secret=account.token,
            )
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
                if row["ts_code"] != query.symbol:
                    raise SourceError("invalid", "Tushare instrument identity mismatch")
                bars.append(
                    Bar.parse(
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
                )
        return bars
