"""Declared Tushare entitlement and account/interface budgets."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from ...model import SourceError
from ...quota import CHINA, Budget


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
        floors = {
            "daily": 120,
            "fund_daily": 5000,
            "daily_basic": 2000,
            "adj_factor": 2000,
            "fina_indicator": 2000,
        }
        if self.endpoints is None and endpoint not in floors:
            raise SourceError("not_entitled", f"Declare the {endpoint} interface entitlement explicitly")
        minimum = floors.get(endpoint, 0)
        if self.endpoints is None and self.points < minimum:
            raise SourceError("not_entitled", f"{endpoint} requires {minimum} declared points")
        return self.budgets.get(endpoint, self.tier_budget)
