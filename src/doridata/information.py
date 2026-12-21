"""Typed, point-in-time inputs for news and disclosure connectors.

Parsing a feed is offline. URLs in a feed are data, never instructions to fetch.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from hashlib import sha256
from html.parser import HTMLParser
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx

MAX_FEED_BYTES = 8 * 1024 * 1024
MAX_FEED_ITEMS = 5_000


@dataclass(frozen=True)
class NewsQuery:
    """Inclusive time range. A missing publication time cannot pass a time filter."""

    start: datetime
    end: datetime
    source: str | None = None

    def __post_init__(self) -> None:
        if self.start.utcoffset() is None or self.end.utcoffset() is None:
            raise ValueError("News times must include a UTC offset")
        if self.end < self.start:
            raise ValueError("News range ends before its start")


@dataclass(frozen=True)
class AnnouncementQuery:
    """Inclusive disclosure dates. An empty symbol tuple selects all issuers."""

    start: date
    end: date
    symbols: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.start, datetime) or isinstance(self.end, datetime) or self.end < self.start:
            raise ValueError("Expected an ordered range of disclosure dates")
        if len(set(self.symbols)) != len(self.symbols) or any(not s.strip() for s in self.symbols):
            raise ValueError("Symbols must be non-empty and distinct")


@dataclass(frozen=True, kw_only=True)
class Announcement:
    source: str
    announcement_id: str
    symbol: str
    issuer_id: str
    issuer_name: str
    title: str
    disclosed_on: date
    url: str
    published_at: datetime | None = None
    category: str = ""
    indicated_bytes: int | None = None

    def __post_init__(self) -> None:
        if not all(x.strip() for x in (self.source, self.announcement_id, self.symbol, self.issuer_id, self.title)):
            raise ValueError("Missing announcement identity")
        if self.published_at is not None and self.published_at.utcoffset() is None:
            raise ValueError("Publication time needs a UTC offset")
        if self.indicated_bytes is not None and self.indicated_bytes < 0:
            raise ValueError("Negative attachment size")


@dataclass(frozen=True, kw_only=True)
class Article:
    source: str
    source_key: str
    title: str
    content: str
    url: str | None = None
    author: str = ""
    published_at: datetime | None = None
    publication_hint: str = ""

    def __post_init__(self) -> None:
        if not self.source.strip() or not self.source_key.strip() or not self.title.strip():
            raise ValueError("Missing article identity")
        if self.published_at is not None and self.published_at.utcoffset() is None:
            raise ValueError("Publication time needs a UTC offset")


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self.skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self.skip:
            self.skip -= 1

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.lines.extend(re.sub(r"\s+", " ", line).strip() for line in data.splitlines() if line.strip())


def plain_text(description: str) -> str:
    """Strip markup. Applications must still render the result as plain text."""
    parser = _Text()
    parser.feed(description)
    parser.close()
    return "\n".join(parser.lines)


def _publication(value: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
    return dt.astimezone(UTC) if dt.utcoffset() is not None else None


def _item(item: ElementTree.Element, source: str, publisher: str) -> Article:
    def field(name: str) -> str:
        return (item.findtext(name) or "").strip()

    title = "\n".join(s.strip() for s in field("title").splitlines() if s.strip())
    link = field("link")
    hint = field("pubDate")
    body = plain_text(field("description") or field("{http://purl.org/rss/1.0/modules/content/}encoded"))
    fallback = sha256("\0".join((source, title, hint, body)).encode()).hexdigest()
    return Article(
        source=source, source_key=field("guid") or link or fallback, title=title,
        url=link or None, author=field("author") or publisher, content=body,
        publication_hint=hint, published_at=_publication(hint),
    )


def parse_rss(
    data: bytes | str, *, source: str | None = None, query: NewsQuery | None = None
) -> tuple[Article, ...]:
    """Read an RSS 2.0 feed without network I/O. Preserve undated items by default."""
    if len(data) > MAX_FEED_BYTES:
        raise ValueError("RSS feed is too large")
    xml = data.decode("utf-8-sig") if isinstance(data, bytes) else data
    if len(xml.encode()) > MAX_FEED_BYTES or "\0" in xml or re.search(r"<!\s*(DOCTYPE|ENTITY)", xml, re.I):
        raise ValueError("Unsafe or oversized RSS input")
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as exc:
        raise ValueError("Invalid RSS document") from exc
    channel = root.find("channel")
    if root.tag != "rss" or channel is None or len(root.findall("channel")) != 1:
        raise ValueError("Expected one RSS channel")
    publisher = (channel.findtext("title") or "").strip()
    name = source or publisher
    if not name or not name.strip():
        raise ValueError("Pass source for an unnamed RSS channel")
    items = channel.findall("item")
    if len(items) > MAX_FEED_ITEMS:
        raise ValueError("Too many RSS entries")
    records = tuple(_item(item, name, publisher) for item in items)
    if not query:
        return records
    return tuple(
        row for row in records
        if (query.source is None or row.source == query.source)
        and row.published_at is not None and query.start <= row.published_at <= query.end
    )


def read_rss(
    url: str, *, source: str | None = None, query: NewsQuery | None = None, client: httpx.Client | None = None
) -> tuple[Article, ...]:
    """Fetch one trusted HTTPS feed, with no redirects or follow-up article requests."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.password is not None:
        raise ValueError("Use a trusted HTTPS feed URL without credentials")
    if client is None:
        with httpx.Client(timeout=15) as owned:
            return read_rss(url, source=source, query=query, client=owned)
    data = bytearray()
    with client.stream("GET", url, follow_redirects=False) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes(chunk_size=64 * 1024):
            if len(data) + len(chunk) > MAX_FEED_BYTES:
                raise ValueError("RSS feed is too large")
            data.extend(chunk)
    return parse_rss(bytes(data), source=source, query=query)
