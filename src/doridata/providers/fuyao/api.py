"""Fixed-origin Fuyao requests, access results and source timestamps."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum
from zoneinfo import ZoneInfo

from ...model import SourceError
from ...quota import PROCESS_LIMITER, Budget, RateLimiter
from ...source import Capture
from ...transport.http import Request

API_KEY_ENV = "HITHINK_FINANCE_API_KEY"
ORIGIN = "https://fuyao.aicubes.cn"
MARKET_TIME = ZoneInfo("Asia/Shanghai")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class Endpoint(StrEnum):
    STOCK_HISTORY = "stock_historical"
    ETF_HISTORY = "etf_historical"
    ACTIONS = "corporate_actions"
    FUND_NAV = "fund_nav"
    FUND_DIVIDENDS = "fund_dividends"


PATHS = {
    Endpoint.STOCK_HISTORY: "/api/a-share/prices/historical",
    Endpoint.ETF_HISTORY: "/api/fund/market/historical",
    Endpoint.ACTIONS: "/api/a-share/corporate-actions/adjustment-factors",
    Endpoint.FUND_NAV: "/api/fund/performance/nav",
    Endpoint.FUND_DIVIDENDS: "/api/fund/corporate-actions/dividends",
}


def epoch_ms(session: date, boundary: time = time.min) -> int:
    delta = datetime.combine(session, boundary, MARKET_TIME) - EPOCH
    return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000


def market_date(value: object) -> date:
    if type(value) is not int or value < 0:
        raise SourceError("invalid", "Expected a Fuyao date in Unix milliseconds")
    try:
        return (EPOCH + timedelta(milliseconds=value)).astimezone(MARKET_TIME).date()
    except OverflowError:
        raise SourceError("invalid", "Fuyao date falls outside the supported range") from None


def _code(payload: object) -> int:
    if not isinstance(payload, dict) or type(payload.get("code")) is not int:
        raise SourceError("invalid", "Invalid Fuyao response envelope")
    return payload["code"]


def items(data: dict) -> list[dict]:
    rows = data.get("item")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise SourceError("invalid", "Invalid Fuyao item list")
    return rows


def _data(payload: dict) -> dict:
    data = payload.get("data")
    if not isinstance(data, dict):
        raise SourceError("invalid", "Missing Fuyao data object")
    return data


def native_rows(body: bytes) -> list[dict]:
    """Decode the original item records, using vendor names and units."""
    payload = json.loads(body, parse_float=Decimal)
    return items(_data(payload)) if _code(payload) == 0 else []


class FuyaoAPI:
    def __init__(
        self,
        api_key: str | None,
        *,
        account_budget: Budget | None = None,
        limiter: RateLimiter = PROCESS_LIMITER,
        max_wait: float = 0,
    ) -> None:
        self._key = (os.getenv(API_KEY_ENV, "") if api_key is None else api_key).strip()
        self._account_budget = account_budget
        self._limiter = limiter
        self._max_wait = max_wait
        self._account = "fuyao:" + hashlib.sha256(self._key.encode()).hexdigest()

    @property
    def has_key(self) -> bool:
        return bool(self._key)

    def get(self, endpoint: Endpoint, params: dict[str, str | int], capture: Capture) -> dict | None:
        url = ORIGIN + PATHS[endpoint]
        if capture.replaying:
            request = Request(url)
        else:
            if not self.has_key:
                raise SourceError("missing_credential", f"Set {API_KEY_ENV} to use Fuyao")
            budget = self._account_budget

            def acquire() -> None:
                wait = (
                    min(self._max_wait, capture.http.remaining())
                    if capture.http.deadline.get() is not None
                    else self._max_wait
                )
                self._limiter.acquire(self._account, {"account": budget}, wait)

            request = Request(
                url,
                params,
                secret=self._key,
                before_send=acquire if budget is not None else None,
                headers={"X-api-key": self._key},
            )
        try:
            payload = capture.http.fetch(request, capture)
        except SourceError as exc:
            if (
                not capture.replaying
                and self._account_budget is not None
                and exc.status == "rate_limited"
                and exc.retry_after is not None
            ):
                self._limiter.cooldown(self._account, "account", exc.retry_after)
            if exc.status == "unavailable" and str(exc) in {"HTTP 401", "HTTP 403"}:
                raise SourceError("not_entitled", f"Fuyao denied access ({exc})") from None
            raise
        code = _code(payload)
        if code == 0:
            return _data(payload)
        if code == 3002:
            return None
        if code in {2001, 2002, 2003, 2004}:
            raise SourceError("not_entitled", f"Fuyao denied access (code {code})")
        if code == 4001:
            raise SourceError("rate_limited", "Fuyao reported a request limit (code 4001)")
        if code in {3001, 3004}:
            raise SourceError("unsupported", f"Fuyao could not serve this instrument (code {code})")
        status = "invalid" if code in {1001, 1002, 1003, 1004} else "unavailable"
        raise SourceError(status, f"Fuyao {endpoint} returned code {code}")
