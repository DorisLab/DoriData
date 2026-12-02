"""Source protocol, evidence receipts and bounded public HTTP requests."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from .model import Bar, Basis, Query
from .transport.http import HttpTransport, Request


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
        http: HttpTransport | None = None,
    ):
        self.provider, self.symbol, self.sink = provider, symbol, sink
        self.artifacts: list[Artifact] = []
        self.http = http if http is not None else HttpTransport()
        self.requests: list[dict] = []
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

    def http_body(self) -> bytes:
        """Verify ancillary retry/encoded artifacts and return the original parser input."""
        while True:
            body = self.payload(
                "http-response",
                bytes,
                alternatives=(
                    "redacted-http-response",
                    "http-error-prefix",
                    "http-encoded-gzip",
                    "http-encoded-deflate",
                ),
            )
            if self.artifacts[-1].kind in ("http-response", "redacted-http-response"):
                return body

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
    timeout: float | None = None,
):
    """Compatibility entry point for adapters implemented against the original transport."""
    http = capture.http if timeout is None else HttpTransport(timeout=timeout)
    return http.fetch(Request(url, params, post, secret, idempotent=post is None), capture)


def windows(query: Query, days: int = 366):
    start = query.start
    while start <= query.end:
        end = min(start + timedelta(days=days - 1), query.end)
        yield start, end
        if end == query.end:
            break
        start = end + timedelta(days=1)
