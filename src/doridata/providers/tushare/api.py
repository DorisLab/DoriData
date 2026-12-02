"""One credential-scoped HTTPS route for native Pro calls and optional SDK calculations."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from functools import partial
from urllib.parse import urlsplit

from ...model import SourceError
from ...quota import PROCESS_LIMITER, Budget, RateLimiter
from ...source import Capture
from ...transport.http import Request
from .account import TushareAccount

PRO_URL = "https://api.tushare.pro"
QUOTA_MESSAGES = ("频率", "每分钟", "每小时", "每天最多", "限流")
PERMISSION_MESSAGES = ("权限", "积分", "token", "授权")


def columns(response: dict, endpoint: str) -> list[dict]:
    if response.get("code") != 0:
        msg = str(response.get("msg", "")).lower()
        if any(s in msg for s in QUOTA_MESSAGES):
            raise SourceError("rate_limited", f"Tushare reported an interface quota for {endpoint}")
        if any(s in msg for s in PERMISSION_MESSAGES):
            raise SourceError("not_entitled", f"Tushare declined access to {endpoint}")
        raise SourceError("unavailable", f"Tushare returned an API error for {endpoint}")
    data = response["data"]
    fields = data["fields"]
    if len(fields) != len(set(fields)):
        raise SourceError("invalid", "Duplicate native column")
    return [dict(zip(fields, item, strict=True)) for item in data["items"]]


class ProAPI:
    def __init__(
        self,
        account: TushareAccount | None = None,
        *,
        limiter: RateLimiter = PROCESS_LIMITER,
        max_wait: float = 0,
        base_url: str = PRO_URL,
    ):
        address = urlsplit(base_url)
        if (
            address.scheme not in {"https", "http"}
            or not address.hostname
            or address.username
            or address.password
            or address.query
            or address.fragment
        ):
            raise ValueError("Expected a dedicated Pro API base URL")
        self.base_url = base_url
        self.account = account
        self.limiter = limiter
        self.max_wait = max_wait

    def _request(self, endpoint: str, fields: tuple[str, ...], params: Mapping, capture: Capture):
        if capture.replaying:
            return Request(self.base_url), None
        account = self.account
        if account is None:
            try:
                account = TushareAccount(
                    os.getenv("TUSHARE_TOKEN", ""), int(os.getenv("TUSHARE_POINTS", "120"))
                )
            except ValueError:
                raise SourceError("not_entitled", "Invalid TUSHARE_POINTS setting") from None
        budget = account.budget(endpoint)
        identity = hashlib.sha256(account.token.encode()).hexdigest()
        limits = {
            endpoint: budget,
            "account": account.account_budget or Budget(account.tier_budget.per_minute),
        }

        def acquire():
            wait = (
                min(self.max_wait, capture.http.remaining())
                if capture.http.deadline.get() is not None
                else self.max_wait
            )
            self.limiter.acquire(identity, limits, wait)

        payload = {
            "api_name": endpoint,
            "token": account.token,
            "fields": ",".join(fields),
            "params": {k: v for k, v in params.items() if v is not None},
        }
        return Request(
            self.base_url,
            post=json.dumps(payload).encode(),
            secret=account.token,
            before_send=acquire,
            idempotent=True,
        ), identity

    def _cool(self, exc: SourceError, identity: str | None, endpoint: str) -> None:
        if identity and exc.status == "rate_limited" and exc.retry_after is not None:
            self.limiter.cooldown(identity, endpoint, exc.retry_after)

    def query(
        self, endpoint: str, fields: tuple[str, ...], params: Mapping, capture: Capture
    ) -> list[dict]:
        req, identity = self._request(endpoint, fields, params, capture)
        try:
            return columns(capture.http.fetch(req, capture), endpoint)
        except SourceError as exc:
            self._cool(exc, identity, endpoint)
            raise

    async def aquery(
        self, endpoint: str, fields: tuple[str, ...], params: Mapping, capture: Capture
    ) -> list[dict]:
        import anyio

        req, identity = self._request(endpoint, fields, params, capture)
        # A positive quota wait uses the blocking account limiter off the event loop.
        if self.max_wait:
            return await anyio.to_thread.run_sync(partial(self.query, endpoint, fields, params, capture))
        try:
            return columns(await capture.http.afetch(req, capture), endpoint)
        except SourceError as exc:
            self._cool(exc, identity, endpoint)
            raise
