"""Source protocol, evidence receipts and bounded public HTTP requests."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .model import Bar, Basis, Query, SourceError


@dataclass(frozen=True)
class Artifact:
    provider: str
    symbol: str
    kind: str
    sha256: str
    size: int
    observed_at: datetime


Sink = Callable[[Artifact, bytes], None]


class EvidenceError(RuntimeError):
    """The host could not retain an artifact."""


class Capture:
    def __init__(
        self,
        provider: str,
        symbol: str,
        sink: Sink | None = None,
        *,
        inputs: Iterable[tuple[Artifact, bytes]] | None = None,
    ):
        self.provider, self.symbol, self.sink = provider, symbol, sink
        self.artifacts: list[Artifact] = []
        self._inputs = None if inputs is None else iter(inputs)

    @property
    def replaying(self) -> bool:
        return self._inputs is not None

    def payload(self, kind: str, read: Callable[[], bytes], *, alternatives: tuple[str, ...] = ()) -> bytes:
        if self._inputs is not None:
            item = next(self._inputs, None)
            if item is None or item[0].kind not in (kind, *alternatives):
                raise EvidenceError(f"Missing recorded {kind} input")
            receipt, data = item
            if (
                receipt.provider != self.provider
                or receipt.symbol != self.symbol
                or receipt.size != len(data)
                or hashlib.sha256(data).hexdigest() != receipt.sha256
            ):
                raise EvidenceError("Recorded input does not match its receipt")
            self.artifacts.append(receipt)
            return data
        data = read()
        self.keep(kind, data)
        return data

    def finish(self) -> None:
        if self._inputs is not None and next(self._inputs, None) is not None:
            raise EvidenceError("Unused recorded provider input")

    def keep(self, kind: str, body: bytes) -> None:
        receipt = Artifact(
            self.provider, self.symbol, kind, hashlib.sha256(body).hexdigest(), len(body), datetime.now(UTC)
        )
        if self.sink:
            try:
                self.sink(receipt, body)
            except Exception as exc:
                raise EvidenceError("Could not persist source evidence") from exc
        self.artifacts.append(receipt)


class Provider(Protocol):
    name: str
    origin: str
    basis: Basis

    def read(self, query: Query, capture: Capture) -> Iterable[Bar]: ...


def fetch_json(
    url: str,
    params: dict[str, str],
    capture: Capture,
    *,
    post: bytes | None = None,
    secret: str = "",
    timeout: float = 12,
):
    if capture.replaying:
        return json.loads(
            capture.payload("http-response", bytes, alternatives=("redacted-http-response",)),
            parse_float=Decimal,
        )
    if params:
        url += "?" + urlencode(params)
    req = Request(
        url,
        data=post,
        headers={
            "User-Agent": "DoriData/0.1",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urlopen(req, timeout=timeout) as response:
            body = response.read(24 * 1024 * 1024 + 1)
    except HTTPError as exc:
        retry = exc.headers.get("Retry-After", "")
        with exc:
            error_body = exc.read(64 * 1024)
        if error_body:
            saved = error_body.replace(secret.encode(), b"[redacted]") if secret else error_body
            capture.keep("http-error-prefix", saved)
        if exc.code == 429:
            try:
                delay = (
                    float(int(retry))
                    if retry.isascii() and retry.isdigit()
                    else (parsedate_to_datetime(retry) - datetime.now(UTC)).total_seconds()
                )
            except (ValueError, TypeError, OverflowError):
                delay = None
            raise SourceError(
                "rate_limited", "HTTP 429", retry_after=None if delay is None else max(0.0, delay)
            ) from None
        raise SourceError("unavailable", f"HTTP {exc.code}") from None
    except (URLError, OSError) as exc:
        raise SourceError("unavailable", type(exc).__name__) from None
    if len(body) > 24 * 1024 * 1024:
        raise SourceError("unavailable", "Response exceeded the per-request size limit")
    saved = body.replace(secret.encode(), b"[redacted]") if secret else body
    capture.keep("http-response" if saved == body else "redacted-http-response", saved)
    try:
        return json.loads(body, parse_float=Decimal)
    except (UnicodeError, ValueError):
        raise SourceError("unavailable", "Source returned a non-JSON body") from None


def windows(query: Query, days: int = 366):
    start = query.start
    while start <= query.end:
        end = min(start + timedelta(days=days - 1), query.end)
        yield start, end
        if end == query.end:
            break
        start = end + timedelta(days=1)
