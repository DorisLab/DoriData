"""HTTPX sessions and identical evidence rules for synchronous and asynchronous requests."""

from __future__ import annotations

import json
import time
import zlib
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Literal

import httpx
from tenacity import AsyncRetrying, Retrying, retry_if_exception_type, stop_after_attempt, wait_fixed

from ..model import SourceError

if TYPE_CHECKING:
    from ..source import Capture

BODY_LIMIT = 24 * 1024 * 1024
ERROR_LIMIT = 64 * 1024
CHUNK_SIZE = 64 * 1024
TRANSIENT_HTTP = frozenset((502, 503, 504))
HEADERS = {"User-Agent": "DoriData", "Accept": "application/json", "Accept-Encoding": "identity"}


class TemporaryFailure(SourceError):
    """An idempotent read can be tried again after this failure."""


@dataclass(frozen=True)
class Request:
    url: str
    params: dict[str, str | int] = field(default_factory=dict)
    post: bytes | None = field(default=None, repr=False)
    secret: str = field(default="", repr=False)
    before_send: Callable[[], None] | None = field(default=None, repr=False)
    idempotent: bool | None = None
    form: dict[str, str] | None = None
    headers: dict[str, str] = field(default_factory=dict, repr=False)

    @property
    def method(self) -> Literal["GET", "POST"]:
        return "POST" if self.post is not None or self.form is not None else "GET"

    def __post_init__(self):
        if self.post is not None and self.form is not None:
            raise ValueError("Specify either a JSON body or form fields")
        if self.idempotent is None:
            object.__setattr__(self, "idempotent", self.method == "GET")


def retry_after(value: str) -> float | None:
    try:
        seconds = (
            float(int(value))
            if value.isascii() and value.isdigit()
            else (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
        )
    except (ValueError, TypeError, OverflowError):
        return None
    return max(0.0, seconds)


def _json(body: bytes):
    try:
        return json.loads(body, parse_float=Decimal)
    except (ValueError, UnicodeError):
        raise SourceError("unavailable", "Source returned a non-JSON body") from None


def _redact(body: bytes, secret: str) -> bytes:
    if not secret:
        return body
    return body.replace(secret.encode(), b"[redacted]")


class ResponseBody:
    """Bound the downloaded representation and the decoded data before retaining either."""

    def __init__(self, response: httpx.Response, request: Request, capture: Capture):
        self.status = response.status_code
        self.headers = response.headers
        self.request = request
        self.capture = capture
        self.encoded = bytearray()
        self.body = bytearray()
        self.limit = ERROR_LIMIT if self.status >= 300 else BODY_LIMIT
        self.encoding = (
            "" if response.is_stream_consumed else response.headers.get("content-encoding", "").lower()
        )
        self.decoder = None
        if self.encoding in ("gzip", "deflate"):
            self.decoder = zlib.decompressobj(31 if self.encoding == "gzip" else zlib.MAX_WBITS)
        elif self.encoding not in ("", "identity"):
            raise SourceError("unavailable", "Unsupported response content encoding")

    def append(self, chunk: bytes) -> bool:
        if self.decoder is not None:
            if len(self.encoded) + len(chunk) > BODY_LIMIT:
                raise SourceError("unavailable", "Encoded response exceeded size limit")
            self.encoded.extend(chunk)
            try:
                chunk = self.decoder.decompress(chunk, self.limit - len(self.body) + 1)
            except zlib.error:
                raise SourceError("invalid", "Invalid response encoding") from None
        if len(self.body) + len(chunk) > self.limit:
            if self.status < 300:
                raise SourceError("unavailable", "Response exceeded size limit")
            self.body.extend(chunk[: self.limit - len(self.body)])
            return False
        self.body.extend(chunk)
        return self.status < 300 or len(self.body) < self.limit

    def finish(self):
        body = bytes(self.body)
        saved = _redact(body, self.request.secret)
        if self.status >= 300 and self.request.secret and len(body) == self.limit:
            token = self.request.secret.encode()
            for n in range(min(len(token) - 1, len(saved)), 0, -1):
                if saved.endswith(token[:n]):
                    saved = saved[:-n] + b"[redacted]"
                    break
        if self.status >= 300:
            if saved:
                self.capture.keep("http-error-prefix", saved)
            if self.status == 429:
                raise SourceError(
                    "rate_limited", "HTTP 429", retry_after=retry_after(self.headers.get("Retry-After", ""))
                )
            error = TemporaryFailure if self.status in TRANSIENT_HTTP else SourceError
            raise error("unavailable", f"HTTP {self.status}")
        if self.decoder is not None:
            if not self.decoder.eof or self.decoder.unused_data:
                raise SourceError("invalid", "Incomplete or extra compressed response")
            if not self.request.secret:
                self.capture.keep("http-encoded-" + self.encoding, bytes(self.encoded))
        self.capture.keep("http-response" if saved == body else "redacted-http-response", saved)
        return _json(body)


class HttpTransport:
    """Pool connections for one profile and one fetch, batch or explicit client context."""

    def __init__(self, *, timeout: float = 12, attempts: int = 2, transport=None, async_transport=None):
        if not 0 < timeout < float("inf") or type(attempts) is not int or not 1 <= attempts <= 5:
            raise ValueError("Expected a positive timeout and between one and five attempts")
        self.timeout = timeout
        self.attempts = attempts
        self.transport = transport
        self.async_transport = async_transport
        self._sync = ContextVar("doridata_http_session", default=None)
        self._async = ContextVar("doridata_async_http_session", default=None)
        self.deadline = ContextVar("doridata_request_deadline", default=None)

    @contextmanager
    def session(self):
        current = self._sync.get()
        if current is not None:
            yield current
            return
        with httpx.Client(headers=HEADERS, transport=self.transport, timeout=self.timeout) as client:
            token = self._sync.set(client)
            try:
                yield client
            finally:
                self._sync.reset(token)

    @asynccontextmanager
    async def asession(self):
        current = self._async.get()
        if current is not None:
            yield current
            return
        async with httpx.AsyncClient(
            headers=HEADERS, transport=self.async_transport, timeout=self.timeout
        ) as client:
            token = self._async.set(client)
            try:
                yield client
            finally:
                self._async.reset(token)

    def remaining(self) -> float:
        deadline = self.deadline.get()
        if deadline is None:
            return self.timeout
        left = min(self.timeout, deadline - time.monotonic())
        if left <= 0:
            raise SourceError("delayed", "Request deadline reached")
        return left

    def _options(self, request: Request) -> dict:
        self.remaining()
        if request.before_send is not None:
            request.before_send()
        return dict(
            method=request.method,
            url=request.url,
            params=request.params,
            headers=({"Content-Type": "application/json"} if request.post is not None else {})
            | request.headers,
            content=request.post,
            data=request.form,
            timeout=self.remaining(),
        )

    @contextmanager
    def _attempt(self, capture: Capture, request: Request):
        options = self._options(request)
        started = time.monotonic()
        record = {"method": options["method"], "status": "unavailable"}
        try:
            yield options, record
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise TemporaryFailure("unavailable", type(exc).__name__) from None
        except httpx.HTTPError as exc:
            raise SourceError("unavailable", type(exc).__name__) from None
        finally:
            record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
            capture.requests.append(record)

    def _retry(self, request: Request) -> dict:
        return dict(
            retry=retry_if_exception_type(TemporaryFailure),
            stop=stop_after_attempt(self.attempts if request.idempotent else 1),
            wait=wait_fixed(0.1),
            reraise=True,
        )

    def fetch(self, request: Request, capture: Capture):
        if capture.replaying:
            return _json(capture.http_body())
        with self.session() as client:
            for attempt in Retrying(**self._retry(request)):
                with (
                    attempt,
                    self._attempt(capture, request) as (options, record),
                    client.stream(**options) as response,
                ):
                    record["status"] = response.status_code
                    body = ResponseBody(response, request, capture)
                    chunks = (
                        (response.content,)
                        if response.is_stream_consumed
                        else response.iter_raw(CHUNK_SIZE)
                    )
                    for chunk in chunks:
                        self.remaining()
                        if not body.append(chunk):
                            break
                    return body.finish()

    async def afetch(self, request: Request, capture: Capture):
        if capture.replaying:
            return _json(capture.http_body())
        async with self.asession() as client:
            async for attempt in AsyncRetrying(**self._retry(request)):
                with attempt, self._attempt(capture, request) as (options, record):
                    async with client.stream(**options) as response:
                        record["status"] = response.status_code
                        body = ResponseBody(response, request, capture)
                        if response.is_stream_consumed:
                            body.append(response.content)
                        else:
                            async for chunk in response.aiter_raw(CHUNK_SIZE):
                                self.remaining()
                                if not body.append(chunk):
                                    break
                        return body.finish()
